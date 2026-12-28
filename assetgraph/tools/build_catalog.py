#!/usr/bin/env python3
"""Build data/catalog.sqlite from data/schema.sql + data/blendkit-free-catalog.csv.

The CSV is the reviewable source of truth; this script is the only writer of the
graph, so a row that is not in the CSV cannot appear in the database. Idempotent:
it always rebuilds from scratch.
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


def slug(name, base_id):
    keep = "".join(c if c.isalnum() else "-" for c in name.lower())
    while "--" in keep:
        keep = keep.replace("--", "-")
    return keep.strip("-")[:60] + "-" + base_id[:8]


def build(csv_path, schema_path, db_path, taxonomy_path=None):
    if os.path.exists(db_path):
        os.remove(db_path)
    for suffix in ("-wal", "-shm"):
        if os.path.exists(db_path + suffix):
            os.remove(db_path + suffix)

    con = sqlite3.connect(db_path)
    with open(schema_path, encoding="utf-8") as fh:
        con.executescript(fh.read())
    with open(csv_path, encoding="utf-8") as fh:
        rows = list(csv.DictReader(fh))
    if not rows:
        raise SystemExit("empty catalogue: %s" % csv_path)

    for r in rows:
        aid = "asset:" + slug(r["name"], r["asset_base_id"])
        src = "blendkit:" + r["asset_base_id"]
        license_id = LICENSE_MAP.get(r["license"].strip().lower())
        if license_id is None:
            raise SystemExit("unknown licence %r for %s" % (r["license"], r["name"]))
        record_hash = hashlib.sha256(json.dumps(r, sort_keys=True).encode()).hexdigest()

        con.execute("INSERT OR REPLACE INTO node(id,type,label) VALUES(?,?,?)", (aid, "asset", r["name"]))
        con.execute("INSERT OR REPLACE INTO node(id,type,label) VALUES(?,?,?)", (src, "source", r["name"]))
        con.execute(
            "INSERT OR REPLACE INTO asset_source"
            "(id,kind,native_id,page_url,api_endpoint,fetched_at,snapshot_sha256,parser_version)"
            " VALUES(?,?,?,?,?,?,?,1)",
            (src, "blendkit", r["asset_base_id"], r["page_url"],
             "https://www.blendkit.com/api/v1/search/?query=asset_base_id:" + r["asset_base_id"],
             r["verified_at"], r["snapshot_sha256"]))
        con.execute(
            "INSERT OR REPLACE INTO asset"
            "(id,name,type,family,family_basis,summary,tri_count,object_count,dim_x,dim_y,dim_z,"
            " texture_max,license_id,access,has_gltf,has_gltf_godot,has_blend,page_url,thumb_url,"
            " current_source_id,record_hash)"
            " VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (aid, r["name"], r["type"], r["family"], r["family_basis"], None,
             int(r["face_count"]) if r["face_count"].strip() else None,
             int(r["object_count"]) if r["object_count"].strip() else None,
             float(r["dim_x"]) if r["dim_x"].strip() else None,
             float(r["dim_y"]) if r["dim_y"].strip() else None,
             float(r["dim_z"]) if r["dim_z"].strip() else None,
             int(r["tex_max"]) if r["tex_max"].strip() else None,
             license_id, r["access"], int(r["has_gltf"] == "True"),
             int(r["has_gltf_godot"] == "True"), int(r["has_blend"] == "True"),
             r["page_url"], r["thumb_url"], src, record_hash))

        con.execute("INSERT OR REPLACE INTO edge(src_id,rel,dst_id) VALUES(?,?,?)", (aid, "FROM_SOURCE", src))
        con.execute("INSERT OR REPLACE INTO edge(src_id,rel,dst_id,props_json) VALUES(?,?,?,?)",
                    (aid, "HAS_LICENSE", "license:" + license_id,
                     json.dumps({"source": "blendkit", "license": r["license"]})))
        for uc in filter(None, (r["use_cases"] or "").split("|")):
            con.execute("INSERT OR REPLACE INTO edge(src_id,rel,dst_id,props_json) VALUES(?,?,?,?)",
                        (aid, "FITS_USECASE", "use_case:" + uc,
                         json.dumps({"score": 0.8, "basis": "family-rule", "verified_by": "human"})))
        con.execute("INSERT OR REPLACE INTO asset_fts(id,name,family,tags,usecase_text) VALUES(?,?,?,?,?)",
                    (aid, r["name"], r["family"], r["family"], (r["use_cases"] or "").replace("|", " ")))

    con.execute("INSERT OR REPLACE INTO meta(key,value) VALUES('last_verified_utc',?)",
                (rows[0]["verified_at"],))
    con.execute("INSERT OR REPLACE INTO meta(key,value) VALUES('assets',?)", (str(len(rows)),))
    con.commit()

    invariants = {}
    for view in ("v_invariant_missing_license", "v_invariant_unknown_license", "v_invariant_empty_usecase"):
        invariants[view] = con.execute("SELECT count(*) FROM " + view).fetchone()[0]
    con.execute("PRAGMA journal_mode=WAL")
    con.commit()
    counts = {
        "assets": con.execute("SELECT count(*) FROM asset").fetchone()[0],
        "edges": con.execute("SELECT count(*) FROM edge").fetchone()[0],
        "nodes": con.execute("SELECT count(*) FROM node").fetchone()[0],
        "fts": con.execute("SELECT count(*) FROM asset_fts").fetchone()[0],
    }
    con.close()
    return counts, invariants


def main(argv=None):
    ap = argparse.ArgumentParser(description="Build the AssetGraph catalogue database.")
    ap.add_argument("--csv", default=os.path.join(DATA, "blendkit-free-catalog.csv"))
    ap.add_argument("--schema", default=os.path.join(DATA, "schema.sql"))
    ap.add_argument("--out", default=os.path.join(DATA, "catalog.sqlite"))
    ap.add_argument("--quiet", action="store_true")
    args = ap.parse_args(argv)

    counts, invariants = build(args.csv, args.schema, args.out)
    if not args.quiet:
        print(json.dumps({"db": args.out, "counts": counts, "invariants": invariants}, indent=2))
    return 0 if all(v == 0 for v in invariants.values()) else 1


if __name__ == "__main__":
    sys.exit(main())
