#!/usr/bin/env python3
"""Write engine measurements back into the asset graph.

Input: JSON Lines (or a JSON array) as produced by `assetgraph-verify-budget` inside
Unity, one record per measurement:

    {"asset_id": "asset:bmw-e30-car-cd91cd75", "engine": "unity", "tris": 81234,
     "measured_at": "2026-12-28T21:40:00Z", "materials": 3, "meshes": 1,
     "textures": [[2048, 2048]], "project": "MyGame", "unity_version": "6000.0.23f1",
     "asset_path": "Assets/AssetGraph/vehicle-hero/bmw-e30-car-cd91cd75.glb"}

Each record becomes a `measurement` node plus a `MEASURED_AS` edge, so the catalogue
claim and the measured value both survive and `v_latest_measurement` picks the newest.
Re-running the same file is a no-op: the node id carries the timestamp.

    python3 tools/record_measurements.py --file measurements.jsonl [--dry-run]
"""
import argparse
import hashlib
import json
import os
import re
import sqlite3
import sys
from datetime import datetime

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
DEFAULT_DB = os.path.join(ROOT, "data", "catalog.sqlite")

ENGINES = ("unity", "godot", "unreal", "other")
ISO_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}")


class RecordError(Exception):
    pass


def load_records(path):
    with open(path, encoding="utf-8") as fh:
        text = fh.read().strip()
    if not text:
        raise SystemExit("empty measurements file: %s" % path)
    if text.lstrip().startswith("["):
        records = json.loads(text)
        if not isinstance(records, list):
            raise SystemExit("JSON input must be an array of records")
        return records
    out = []
    for number, line in enumerate(text.splitlines(), start=1):
        line = line.strip()
        if not line:
            continue
        try:
            out.append(json.loads(line))
        except json.JSONDecodeError as exc:
            raise SystemExit("line %d is not JSON: %s" % (number, exc))
    return out


def resolve(con, reference):
    if not isinstance(reference, str) or not reference.strip():
        raise RecordError("asset_id is required")
    needle = reference.strip()
    candidates = [needle] if needle.startswith("asset:") else ["asset:" + needle, needle]
    for candidate in candidates:
        row = con.execute("SELECT id, name, tri_count FROM asset WHERE id = ? "
                          "AND superseded_by IS NULL", (candidate,)).fetchone()
        if row:
            return row
    raise RecordError("unknown asset: %s (search the graph first, do not guess ids)" % needle[:80])


def normalize(con, record, number):
    if not isinstance(record, dict):
        raise RecordError("record %d is not an object" % number)
    asset = resolve(con, record.get("asset_id"))
    engine = (record.get("engine") or "").strip().lower()
    if engine not in ENGINES:
        raise RecordError("record %d: engine must be one of %s" % (number, ", ".join(ENGINES)))
    tris = record.get("tris")
    if isinstance(tris, bool) or not isinstance(tris, int) or tris < 1:
        raise RecordError("record %d: tris must be a positive integer (a zero is not a measurement)"
                          % number)
    measured_at = str(record.get("measured_at") or "").strip()
    if not ISO_RE.match(measured_at):
        raise RecordError("record %d: measured_at must be ISO 8601, e.g. 2026-12-28T21:40:00Z" % number)
    textures = record.get("textures") or []
    if not isinstance(textures, list):
        raise RecordError("record %d: textures must be a list of [width, height]" % number)
    clean_textures = []
    for entry in textures:
        if not isinstance(entry, (list, tuple)) or len(entry) < 2:
            raise RecordError("record %d: textures must be a list of [width, height]" % number)
        try:
            clean_textures.append([int(entry[0]), int(entry[1])])
        except (TypeError, ValueError):
            raise RecordError("record %d: texture size must be numeric" % number)

    return {
        "asset_id": asset["id"],
        "asset_name": asset["name"],
        "catalogue_tris": asset["tri_count"],
        "engine": engine,
        "tris": tris,
        "measured_at": measured_at,
        "materials": record.get("materials"),
        "meshes": record.get("meshes"),
        "textures": clean_textures,
        "project": record.get("project"),
        "unity_version": record.get("unity_version"),
        "asset_path": record.get("asset_path"),
        "source": record.get("source") or "assetgraph-verify-budget",
    }


def write(con, measurement):
    slug = measurement["asset_id"].split(":", 1)[-1]
    stamp = measurement["measured_at"].replace(":", "").replace("-", "")
    node_id = "measurement:%s:%s:%s" % (slug, measurement["engine"], stamp)
    label = "%s · %s · %s" % (measurement["asset_name"], measurement["engine"],
                              measurement["measured_at"])
    props = {
        "engine": measurement["engine"], "tris": measurement["tris"],
        "measured_at": measurement["measured_at"], "materials": measurement["materials"],
        "meshes": measurement["meshes"], "textures": measurement["textures"],
        "project": measurement["project"], "unity_version": measurement["unity_version"],
        "asset_path": measurement["asset_path"], "source": measurement["source"],
        "catalogue_tris": measurement["catalogue_tris"],
    }
    body = json.dumps(props, sort_keys=True)
    con.execute("INSERT OR REPLACE INTO node(id,type,label) VALUES(?,?,?)",
                (node_id, "measurement", label))
    con.execute("INSERT OR REPLACE INTO edge(src_id,rel,dst_id,props_json,created_at) "
                "VALUES(?,?,?,?,strftime('%Y-%m-%dT%H:%M:%SZ','now'))",
                (measurement["asset_id"], "MEASURED_AS", node_id, body))
    return node_id, hashlib.sha256(body.encode()).hexdigest()


def main(argv=None):
    ap = argparse.ArgumentParser(description="Write engine measurements into the asset graph.")
    ap.add_argument("--file", required=True, help="JSONL or JSON array of measurements")
    ap.add_argument("--db", default=DEFAULT_DB)
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args(argv)

    if not os.path.exists(args.db):
        raise SystemExit("catalogue not found: %s (run tools/build_catalog.py first)" % args.db)
    records = load_records(args.file)

    con = sqlite3.connect(args.db)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA foreign_keys = ON")
    try:
        schema = con.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()
        if not schema or int(schema["value"]) < 2:
            raise SystemExit("catalogue schema is %s and measurements need 2: rebuild it with "
                             "tools/build_catalog.py" % (schema["value"] if schema else "missing"))

        errors, measurements = [], []
        for number, record in enumerate(records, start=1):
            try:
                measurements.append(normalize(con, record, number))
            except RecordError as exc:
                errors.append(str(exc))

        if errors:
            print(json.dumps({"written": 0, "errors": errors,
                              "note": "nothing was written: fix the records and re-run"},
                             indent=2))
            return 2

        written = []
        if not args.dry_run:
            for measurement in measurements:
                node_id, digest = write(con, measurement)
                written.append({"node": node_id, "sha256": digest[:12]})
            con.commit()

        drift = [{"asset_id": m["asset_id"], "catalogue_tris": m["catalogue_tris"],
                  "measured_tris": m["tris"],
                  "ratio": round(m["tris"] / m["catalogue_tris"], 3)}
                 for m in measurements
                 if m["catalogue_tris"] and (m["tris"] / m["catalogue_tris"] < 0.85
                                             or m["tris"] / m["catalogue_tris"] > 1.15)]
        print(json.dumps({
            "records": len(records), "written": len(written), "dry_run": args.dry_run,
            "assets": sorted({m["asset_id"] for m in measurements}), "errors": [],
            "catalogue_drift": drift,
            "nodes": written,
        }, indent=2))
        return 0
    finally:
        con.close()


if __name__ == "__main__":
    sys.exit(main())
