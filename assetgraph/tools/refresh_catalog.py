#!/usr/bin/env python3
"""Refresh data/blendkit-free-catalog.csv from the public Blendkit search API.

One request per asset_base_id, because Blendkit has no batch lookup and its detail
endpoint is keyed by version id, not by base id:

    GET /api/v1/search/?query=asset_base_id:<id>&page_size=1&dict_parameters=1

Every response is kept as a snapshot with its sha256, so a field the parser ignores
is still recoverable. A published faceCount of 0 is stored as unmeasured: the
source returns 0 for Geometry-Nodes models and a zero would pass every budget.

Usage:
  python3 tools/refresh_catalog.py                    # refresh the ids already in the CSV
  python3 tools/refresh_catalog.py --ids-file new.txt  # resolve a new list (one id per line)
  python3 tools/refresh_catalog.py --dry-run           # fetch, report, write nothing
"""
import argparse
import csv
import hashlib
import re
import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)

from assetgraph.taxonomy import family_of, use_cases_for  # noqa: E402

CSV_PATH = os.path.join(ROOT, "data", "blendkit-free-catalog.csv")
RAW_DIR = os.path.join(ROOT, "data", "raw")
SEARCH = "https://www.blendkit.com/api/v1/search/"
UA = ("Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) "
      "Chrome/126 Safari/537.36")
ID_RE = re.compile(r"^[0-9A-Za-z_-]{1,64}$")
MAX_RESPONSE_BYTES = 4 << 20
FIELDS = ["asset_base_id", "asset_id", "name", "type", "family", "family_basis", "use_cases",
          "license", "access", "is_free", "face_count", "object_count", "dim_x", "dim_y", "dim_z",
          "tex_max", "has_gltf", "has_gltf_godot", "has_blend", "author", "version",
          "thumb_url", "page_url", "requested_type", "snapshot_sha256", "verified_at"]


def base_ids_from_csv(path):
    with open(path, encoding="utf-8") as fh:
        return [(r["asset_base_id"], r.get("requested_type") or r["type"]) for r in csv.DictReader(fh)]


def base_ids_from_file(path):
    out = []
    with open(path, encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            if " " in line:
                bid, kind = line.split()[:2]
            else:
                bid, kind = line, "model"
            out.append((bid, kind))
    return out


def fetch(url, attempts=3):
    last = None
    for attempt in range(attempts):
        request = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "application/json"})
        try:
            with urllib.request.urlopen(request, timeout=25) as response:
                raw = response.read(MAX_RESPONSE_BYTES)
            payload = json.loads(raw.decode("utf-8"))
            if not isinstance(payload, dict):
                raise RuntimeError("unexpected payload type: %s" % type(payload).__name__)
            return payload
        except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as exc:
            last = exc
            time.sleep(1.5 + attempt)
    raise RuntimeError("fetch failed after %d attempts: %s" % (attempts, last))


def row_from_record(base_id, requested_type, record):
    dp = record.get("dictParameters") or {}
    if isinstance(dp, list):
        dp = {}
    face = dp.get("faceCount")
    face = face if isinstance(face, int) and face > 0 else None
    dims = [dp.get("dimensionX"), dp.get("dimensionY"), dp.get("dimensionZ")]
    files = record.get("files") or []
    file_types = {f.get("fileType") for f in files}
    family, basis = family_of(record.get("name"), record.get("assetType"), record.get("category"))
    return {
        "asset_base_id": base_id,
        "asset_id": record.get("id"),
        "name": record.get("name"),
        "type": record.get("assetType"),
        "family": family,
        "family_basis": basis,
        "use_cases": "|".join(use_cases_for(family)),
        "license": record.get("license"),
        "access": record.get("access"),
        "is_free": record.get("isFree"),
        "face_count": face if face is not None else "",
        "object_count": dp.get("objectCount") or "",
        "dim_x": round(dims[0], 3) if isinstance(dims[0], (int, float)) else "",
        "dim_y": round(dims[1], 3) if isinstance(dims[1], (int, float)) else "",
        "dim_z": round(dims[2], 3) if isinstance(dims[2], (int, float)) else "",
        "tex_max": dp.get("textureResolutionMax") or "",
        "has_gltf": "gltf" in file_types,
        "has_gltf_godot": "gltf_godot" in file_types,
        "has_blend": "blend" in file_types,
        "author": (record.get("author") or {}).get("fullName") or "",
        "version": record.get("versionNumber") or "",
        "thumb_url": record.get("thumbnailMiddleUrl") or "",
        "page_url": "https://www.blendkit.com/asset-gallery-detail/%s/" % base_id,
        "requested_type": requested_type,
        "snapshot_sha256": hashlib.sha256(json.dumps(record, sort_keys=True).encode()).hexdigest(),
        "verified_at": time.strftime("%Y-%m-%d", time.gmtime()),
    }


def main(argv=None):
    ap = argparse.ArgumentParser(description="Refresh the free-asset catalogue from Blendkit.")
    ap.add_argument("--csv", default=CSV_PATH)
    ap.add_argument("--ids-file", default="", help="one asset_base_id per line, optional ' <type>'")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--sleep", type=float, default=0.4)
    args = ap.parse_args(argv)

    ids = base_ids_from_file(args.ids_file) if args.ids_file else base_ids_from_csv(args.csv)
    if not ids:
        raise SystemExit("no ids to refresh")
    os.makedirs(RAW_DIR, exist_ok=True)

    previous = {}
    if os.path.exists(args.csv):
        with open(args.csv, newline="", encoding="utf-8") as fh:
            previous = {r["asset_base_id"]: r for r in csv.DictReader(fh)}

    rows, errors, kept = [], [], []
    for index, (base_id, requested_type) in enumerate(ids, start=1):
        if not ID_RE.match(base_id or ""):
            errors.append({"asset_base_id": str(base_id)[:40], "error": "not a valid asset id"})
            continue
        url = SEARCH + "?" + urllib.parse.urlencode(
            {"query": "asset_base_id:" + base_id, "page_size": 1, "dict_parameters": 1})
        try:
            payload = fetch(url)
        except (RuntimeError, UnicodeDecodeError) as exc:
            errors.append({"asset_base_id": base_id, "error": str(exc)})
            if base_id in previous:
                rows.append(previous[base_id])
                kept.append(base_id)
            continue
        results = payload.get("results")
        if not isinstance(results, list) or not results:
            errors.append({"asset_base_id": base_id,
                           "error": "no_result count=%s" % payload.get("count")})
            if base_id in previous:
                rows.append(previous[base_id])
                kept.append(base_id)
            continue
        record = results[0]
        blob = json.dumps(record, sort_keys=True).encode()
        if not args.dry_run:
            with open(os.path.join(RAW_DIR, base_id + ".json"), "wb") as fh:
                fh.write(blob)
        row = row_from_record(base_id, requested_type, record)
        if row["access"] != "free":
            errors.append({"asset_base_id": base_id, "error": "not free (access=%s)" % row["access"],
                           "name": row["name"]})
            continue
        rows.append(row)
        if index % 20 == 0:
            print("  %d/%d" % (index, len(ids)), file=sys.stderr)
        time.sleep(args.sleep)

    report = {
        "requested": len(ids), "resolved": len(rows), "errors": errors,
        "measured_tris": sum(1 for r in rows if r["face_count"] != ""),
        "cc0": sum(1 for r in rows if r["license"] == "cc_zero"),
        "gltf_godot": sum(1 for r in rows if r["has_gltf_godot"]),
        "dry_run": args.dry_run,
    }
    report["kept_previous"] = kept
    if not args.dry_run and rows and not errors:
        rows.sort(key=lambda r: (r["family"], (r["name"] or "").lower()))
        tmp = args.csv + ".tmp"
        with open(tmp, "w", newline="", encoding="utf-8") as fh:
            writer = csv.DictWriter(fh, fieldnames=FIELDS, lineterminator="\n")
            writer.writeheader()
            writer.writerows(rows)
        os.replace(tmp, args.csv)
        report["csv"] = args.csv
        report["hint"] = "now run: python3 tools/build_catalog.py && python3 tools/build_viz.py"
    if errors and not args.dry_run:
        report["hint"] = ("errors present: the CSV was NOT rewritten. Re-run, or pass --dry-run "
                          "to inspect the errors without touching the file.")
    print(json.dumps(report, indent=2, ensure_ascii=False))
    if args.dry_run:
        return 0 if rows else 1
    return 0 if rows and not errors else 1


if __name__ == "__main__":
    sys.exit(main())
