#!/usr/bin/env python3
"""Build data/catalog.sqlite from data/schema.sql + data/blendkit-free-catalog.csv.

The CSV is the reviewable source of truth; this script is the only writer of the
graph, so a row that is not in the CSV cannot appear in the database. Idempotent
and safe: every row is parsed and validated BEFORE the target file is touched, so a
typo in the CSV cannot destroy a working catalogue.
"""
import argparse
import csv
import hashlib
import json
import os
import sqlite3
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
DATA = os.path.join(ROOT, "data")

LICENSE_MAP = {"cc_zero": "CC0-1.0", "royalty_free": "LicenseRef-Blendkit-RoyaltyFree"}
REQUIRED_COLUMNS = ("asset_base_id", "asset_id", "name", "type", "family", "family_basis",
                    "use_cases", "license", "access", "face_count", "page_url", "snapshot_sha256")


class RowError(Exception):
    pass


def slug(name, base_id):
    keep = "".join(c if c.isalnum() else "-" for c in name.lower())
    while "--" in keep:
        keep = keep.replace("--", "-")
    return keep.strip("-")[:60] + "-" + base_id[:8]


def _optional_int(value, field, row_name, minimum=None):
    text = (value or "").strip()
    if not text:
        return None
    try:
        number = int(float(text)) if "." in text else int(text)
    except ValueError:
        raise RowError("%s: %s %r is not an integer" % (row_name, field, value))
    if minimum is not None and number < minimum:
        return None          # a zero face count is not a measurement
    return number


def _optional_float(value, field, row_name):
    text = (value or "").strip()
    if not text:
        return None
    try:
        return round(float(text), 3)
    except ValueError:
        raise RowError("%s: %s %r is not a number" % (row_name, field, value))


def parse_rows(csv_path):
    with open(csv_path, newline="", encoding="utf-8") as fh:
        reader = csv.DictReader(fh)
        missing = [c for c in REQUIRED_COLUMNS if c not in (reader.fieldnames or [])]
        if missing:
            raise SystemExit("%s is missing column(s): %s" % (csv_path, ", ".join(missing)))
        raw_rows = list(reader)
    if not raw_rows:
        raise SystemExit("empty catalogue: %s" % csv_path)

    rows, seen = [], {}
    for index, raw in enumerate(raw_rows, start=2):
        name = (raw.get("name") or "").strip()
        base = (raw.get("asset_base_id") or "").strip()
        if not name or not base:
            raise RowError("line %d: empty name or asset_base_id" % index)
        if base in seen:
            raise RowError("line %d: duplicate asset_base_id %s (first at line %d)"
                           % (index, base, seen[base]))
        seen[base] = index
        license_key = (raw.get("license") or "").strip().lower()
        if license_key not in LICENSE_MAP:
            raise RowError("line %d (%s): unknown licence %r" % (index, name, raw.get("license")))
        family = (raw.get("family") or "").strip()
        if not family:
            raise RowError("line %d (%s): empty family" % (index, name))
        rows.append({
            "asset_base_id": base,
            "asset_id": (raw.get("asset_id") or "").strip(),
            "name": name,
            "type": (raw.get("type") or "model").strip(),
            "family": family,
            "family_basis": (raw.get("family_basis") or "fallback").strip(),
            "use_cases": [u for u in (raw.get("use_cases") or "").split("|") if u],
            "license": license_key,
            "license_id": LICENSE_MAP[license_key],
            "access": (raw.get("access") or "free").strip(),
            "tri_count": _optional_int(raw.get("face_count"), "face_count", name, minimum=1),
            "object_count": _optional_int(raw.get("object_count"), "object_count", name),
            "dim_x": _optional_float(raw.get("dim_x"), "dim_x", name),
            "dim_y": _optional_float(raw.get("dim_y"), "dim_y", name),
            "dim_z": _optional_float(raw.get("dim_z"), "dim_z", name),
            "texture_max": _optional_int(raw.get("tex_max"), "tex_max", name),
            "has_gltf": (raw.get("has_gltf") or "").strip() == "True",
            "has_gltf_godot": (raw.get("has_gltf_godot") or "").strip() == "True",
            "has_blend": (raw.get("has_blend") or "").strip() == "True",
            "page_url": (raw.get("page_url") or "").strip(),
            "thumb_url": (raw.get("thumb_url") or "").strip(),
            "verified_at": (raw.get("verified_at") or "").strip(),
            "snapshot_sha256": (raw.get("snapshot_sha256") or "").strip(),
        })
    return rows


def build(csv_path, schema_path, db_path, quiet=False):
    rows = parse_rows(csv_path)          # validate everything first
    if os.path.isdir(db_path):
        raise SystemExit("%s is a directory" % db_path)
    for suffix in ("", "-wal", "-shm"):
        if os.path.exists(db_path + suffix):
            os.remove(db_path + suffix)

    with open(schema_path, encoding="utf-8") as fh:
        schema_sql = fh.read()
    con = sqlite3.connect(db_path)
    try:
        con.executescript(schema_sql)
        for row in rows:
            aid = "asset:" + slug(row["name"], row["asset_base_id"])
            src = "blendkit:" + row["asset_base_id"]
            record_hash = hashlib.sha256(json.dumps(row, sort_keys=True, default=str).encode()).hexdigest()
            con.execute("INSERT OR REPLACE INTO node(id,type,label) VALUES(?,?,?)", (aid, "asset", row["name"]))
            con.execute("INSERT OR REPLACE INTO node(id,type,label) VALUES(?,?,?)", (src, "source", row["name"]))
            con.execute(
                "INSERT OR REPLACE INTO asset_source"
                "(id,kind,native_id,page_url,api_endpoint,fetched_at,snapshot_sha256,parser_version)"
                " VALUES(?,?,?,?,?,?,?,1)",
                (src, "blendkit", row["asset_base_id"], row["page_url"],
                 "https://www.blendkit.com/api/v1/search/?query=asset_base_id:" + row["asset_base_id"],
                 row["verified_at"], row["snapshot_sha256"]))
            con.execute(
                "INSERT INTO asset"
                "(id,name,type,family,family_basis,summary,tri_count,object_count,dim_x,dim_y,dim_z,"
                " texture_max,license_id,access,has_gltf,has_gltf_godot,has_blend,page_url,thumb_url,"
                " current_source_id,record_hash)"
                " VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (aid, row["name"], row["type"], row["family"], row["family_basis"], None,
                 row["tri_count"], row["object_count"], row["dim_x"], row["dim_y"], row["dim_z"],
                 row["texture_max"], row["license_id"], row["access"],
                 int(row["has_gltf"]), int(row["has_gltf_godot"]), int(row["has_blend"]),
                 row["page_url"], row["thumb_url"], src, record_hash))
            con.execute("INSERT OR REPLACE INTO edge(src_id,rel,dst_id) VALUES(?,?,?)",
                        (aid, "FROM_SOURCE", src))
            con.execute("INSERT OR REPLACE INTO edge(src_id,rel,dst_id,props_json) VALUES(?,?,?,?)",
                        (aid, "HAS_LICENSE", "license:" + row["license_id"],
                         json.dumps({"source": "blendkit", "license": row["license"]})))
            for use_case in row["use_cases"]:
                con.execute("INSERT OR REPLACE INTO edge(src_id,rel,dst_id,props_json) VALUES(?,?,?,?)",
                            (aid, "FITS_USECASE", "use_case:" + use_case,
                             json.dumps({"score": 0.8, "basis": "family-rule", "verified_by": "human"})))
            con.execute("INSERT OR REPLACE INTO asset_fts(id,name,family,tags,usecase_text) VALUES(?,?,?,?,?)",
                        (aid, row["name"], row["family"], row["family"], " ".join(row["use_cases"])))

        con.execute("INSERT OR REPLACE INTO meta(key,value) VALUES('last_verified_utc',?)",
                    (rows[0]["verified_at"],))
        con.execute("INSERT OR REPLACE INTO meta(key,value) VALUES('assets',?)", (str(len(rows)),))
        fk = len(con.execute("PRAGMA foreign_key_check").fetchall())
        con.execute("INSERT OR REPLACE INTO meta(key,value) VALUES('fk_violations',?)", (str(fk),))
        con.commit()

        invariants = {}
        for view in ("v_invariant_missing_license", "v_invariant_unknown_license",
                     "v_invariant_empty_usecase", "v_invariant_asset_without_node"):
            invariants[view] = con.execute("SELECT count(*) FROM " + view).fetchone()[0]
        invariants["foreign_key_violations"] = fk
        counts = {
            "assets": con.execute("SELECT count(*) FROM asset").fetchone()[0],
            "measured": con.execute(
                "SELECT count(*) FROM asset WHERE tri_count IS NOT NULL AND tri_count > 0").fetchone()[0],
            "edges": con.execute("SELECT count(*) FROM edge").fetchone()[0],
            "nodes": con.execute("SELECT count(*) FROM node").fetchone()[0],
            "fts": con.execute("SELECT count(*) FROM asset_fts").fetchone()[0],
        }
        con.execute("PRAGMA journal_mode=DELETE")
    finally:
        con.close()
    return counts, invariants


def main(argv=None):
    ap = argparse.ArgumentParser(description="Build the AssetGraph catalogue database.")
    ap.add_argument("--csv", default=os.path.join(DATA, "blendkit-free-catalog.csv"))
    ap.add_argument("--schema", default=os.path.join(DATA, "schema.sql"))
    ap.add_argument("--out", default=os.path.join(DATA, "catalog.sqlite"))
    ap.add_argument("--quiet", action="store_true")
    args = ap.parse_args(argv)

    try:
        counts, invariants = build(args.csv, args.schema, args.out)
    except RowError as exc:
        print("build failed: %s" % exc, file=sys.stderr)
        return 2
    if not args.quiet:
        print(json.dumps({"db": args.out, "counts": counts, "invariants": invariants}, indent=2))
    return 0 if all(v == 0 for v in invariants.values()) else 1


if __name__ == "__main__":
    sys.exit(main())
