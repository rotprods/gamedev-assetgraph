#!/usr/bin/env python3
"""Generate viz/graph.html: a self-contained, offline interactive view of the graph.

The page must be one file because a `file://` document cannot fetch a sibling JSON
(CORS), and the user needs to open it by double-clicking.
"""
import argparse
import json
import os
import sqlite3
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)

from assetgraph import handoff  # noqa: E402

TEMPLATE = os.path.join(ROOT, "viz", "graph.template.html")
OUT = os.path.join(ROOT, "viz", "graph.html")
PLACEHOLDER = "__ASSETGRAPH_DATA__"

LICENSE_LABEL = {
    "CC0-1.0": "CC0 (dominio público)",
    "LicenseRef-Blendkit-RoyaltyFree": "Blendkit Royalty Free",
}
ENGINE_FORMAT = {"unity": "fbx", "godot": "gltf", "unreal": "fbx"}


def build_payload(db_path):
    con = sqlite3.connect(db_path)
    con.row_factory = sqlite3.Row

    assets = con.execute(
        "SELECT a.id, a.name, a.type AS assetType, a.family, a.tri_count, a.license_id, "
        "       a.has_blend, a.has_gltf, "
        "       a.has_gltf_godot, a.page_url, a.thumb_url, a.texture_max, a.dim_x, a.dim_y, a.dim_z, "
        "       l.name AS license_name, l.commercial_ok, l.redistribution_ok, l.attribution_required "
        "  FROM asset a JOIN license l ON l.id = a.license_id "
        " WHERE a.superseded_by IS NULL ORDER BY a.family, a.name").fetchall()

    uc_rows = con.execute("SELECT id, name, goal, tri_budget_min, tri_budget_max, formats_json "
                          "FROM use_case ORDER BY name").fetchall()
    license_rows = con.execute("SELECT * FROM license ORDER BY id").fetchall()
    fit_rows = con.execute("SELECT src_id, dst_id, props_json FROM edge WHERE rel='FITS_USECASE'").fetchall()
    measurements = {r["asset_id"]: r for r in con.execute("SELECT * FROM v_latest_measurement")}

    fits = {}
    for r in fit_rows:
        props = json.loads(r["props_json"] or "{}")
        fits.setdefault(r["src_id"], []).append((r["dst_id"].split(":", 1)[1], float(props.get("score") or 0)))

    nodes, links = [], []
    families = {}
    for a in assets:
        slug = a["id"].split(":", 1)[1]
        family = a["family"]
        formats = [f for f, key in (("blend", "has_blend"), ("gltf", "has_gltf"), ("gltf_godot", "has_gltf_godot"))
                   if a[key]]
        ucs = [{"name": name, "score": score} for name, score in fits.get(a["id"], [])]
        hand = handoff.for_family(family) or {}
        measurement = measurements.get(a["id"])
        measured_tris = int(measurement["tris"]) if measurement and measurement["tris"] else None
        drift = None
        if measured_tris and a["tri_count"]:
            drift = round(measured_tris / a["tri_count"], 3)
        import_state = "imported" if measured_tris else ("unmeasured" if a["tri_count"] is None
                                                         else "not_imported")
        nodes.append({
            "id": a["id"], "type": "asset", "assetType": a["assetType"], "label": a["name"],
            "family": family,
            "tris": a["tri_count"], "license": a["license_id"], "license_name": a["license_name"],
            "redistribution_ok": bool(a["redistribution_ok"]),
            "formats": formats, "page": a["page_url"], "thumb": a["thumb_url"],
            "usecases": ucs, "texture_max": a["texture_max"],
            "import_state": import_state, "measured_tris": measured_tris,
            "measured_at": (measurement["measured_at"] if measurement else None),
            "measured_engine": (measurement["engine"] if measurement else None),
            "drift": drift,
            "size_m": [a["dim_x"], a["dim_y"], a["dim_z"]],
            "handoff": {"formats": hand.get("formats"), "collision": hand.get("collision"),
                        "nanite": hand.get("nanite")} if hand else None,
        })
        links.append({"source": a["id"], "target": "family:" + family, "rel": "MEMBER_OF", "weight": 1})
        links.append({"source": a["id"], "target": "license:" + a["license_id"], "rel": "LICENSED", "weight": 1})
        for uc in ucs:
            links.append({"source": a["id"], "target": "usecase:" + uc["name"], "rel": "FITS_USECASE",
                          "weight": max(0.2, uc["score"])})
        fam = families.setdefault(family, {"count": 0, "usecases": set(), "formats": {}, "licenses": {},
                                           "engines": {e: 0 for e in ENGINE_FORMAT}})
        fam["count"] += 1
        for uc in ucs:
            fam["usecases"].add(uc["name"])
        for f in formats:
            fam["formats"][f] = fam["formats"].get(f, 0) + 1
        fam["licenses"][a["license_id"]] = fam["licenses"].get(a["license_id"], 0) + 1
        if a["has_gltf_godot"]:
            fam["engines"]["godot"] += 1
        if a["has_gltf"] or a["has_blend"]:
            fam["engines"]["unity"] += 1
            fam["engines"]["unreal"] += 1

    for family, fam in sorted(families.items()):
        nodes.append({
            "id": "family:" + family, "type": "family", "label": family, "slug": family,
            "count": fam["count"], "usecases": sorted(fam["usecases"]),
            "formats": fam["formats"], "licenses": fam["licenses"],
        })
        for uc in sorted(fam["usecases"]):
            links.append({"source": "family:" + family, "target": "usecase:" + uc,
                          "rel": "FAMILY_FITS", "weight": min(1.0, fam["count"] / 6)})
        for fmt, n in fam["formats"].items():
            links.append({"source": "family:" + family, "target": "format:" + fmt,
                          "rel": "FAMILY_FORMAT", "weight": min(1.0, n / max(1, fam["count"]))})
        for lic, n in fam["licenses"].items():
            links.append({"source": "family:" + family, "target": "license:" + lic,
                          "rel": "FAMILY_LICENSE", "weight": min(1.0, n / max(1, fam["count"]))})
        for engine, n in fam["engines"].items():
            if n:
                links.append({"source": "family:" + family, "target": "engine:" + engine,
                              "rel": "FAMILY_ENGINE", "weight": min(1.0, n / max(1, fam["count"]))})

    usecase_nodes = []
    for u in uc_rows:
        name = u["name"]
        members = sum(1 for a in assets if any(x[0] == name for x in fits.get(a["id"], [])))
        formats = json.loads(u["formats_json"] or "[]")
        usecase_nodes.append({
            "id": "usecase:" + name, "type": "usecase", "label": name, "name": name,
            "goal": u["goal"], "budget": [u["tri_budget_min"], u["tri_budget_max"]],
            "formats": formats, "count": members,
        })
        for fmt in ("blend", "gltf", "gltf_godot"):
            if fmt in formats:
                links.append({"source": "usecase:" + name, "target": "format:" + fmt,
                              "rel": "USECASE_FORMAT", "weight": 0.5})
    nodes.extend(usecase_nodes)

    for lic in license_rows:
        count = sum(1 for a in assets if a["license_id"] == lic["id"])
        nodes.append({
            "id": "license:" + lic["id"], "type": "license",
            "label": LICENSE_LABEL.get(lic["id"], lic["name"]), "slug": lic["id"],
            "count": count, "commercial_ok": bool(lic["commercial_ok"]),
            "redistribution_ok": bool(lic["redistribution_ok"]),
            "attribution_required": bool(lic["attribution_required"]),
        })

    fmt_counts = {
        "blend": sum(1 for a in assets if a["has_blend"]),
        "gltf": sum(1 for a in assets if a["has_gltf"]),
        "gltf_godot": sum(1 for a in assets if a["has_gltf_godot"]),
    }
    fmt_notes = {
        "blend": "requiere Blender instalado para importar",
        "gltf": "importable con glTFast (Unity) o nativo (UE experimental)",
        "gltf_godot": "importación directa en Godot 4 sin Blender",
    }
    for fmt, count in fmt_counts.items():
        nodes.append({"id": "format:" + fmt, "type": "format", "label": fmt, "count": count,
                      "note": fmt_notes[fmt]})

    for engine, fmt in ENGINE_FORMAT.items():
        compat = 0
        for a in assets:
            if engine == "godot" and a["has_gltf_godot"]:
                compat += 1
            elif engine != "godot" and (a["has_gltf"] or a["has_blend"]):
                compat += 1
        nodes.append({"id": "engine:" + engine, "type": "engine", "label": engine,
                      "format": fmt, "count": compat})

    # drop links whose endpoints do not exist (a format a use case asks for but no asset has)
    ids = {n["id"] for n in nodes}
    links = [l for l in links if l["source"] in ids and l["target"] in ids]

    stats = {
        "assets": len(assets),
        "imported": sum(1 for a in assets
                        if measurements.get(a["id"]) and measurements[a["id"]]["tris"]),
        "unmeasured": sum(1 for a in assets if a["tri_count"] is None),
        "not_imported": sum(1 for a in assets
                            if a["tri_count"] is not None and not measurements.get(a["id"])),
        "drifted": sum(1 for a in assets
                       if measurements.get(a["id"]) and measurements[a["id"]]["tris"]
                       and a["tri_count"]
                       and not (0.85 <= int(measurements[a["id"]]["tris"]) / a["tri_count"] <= 1.15)),
        "families": len(families),
        "usecases": len(uc_rows),
        "licenses": len(license_rows),
        "gltf_godot": fmt_counts["gltf_godot"],
        "measured": sum(1 for a in assets if a["tri_count"] is not None),
    }
    con.close()
    return {
        "generated_from": os.path.basename(db_path),
        "stats": stats,
        "families": [{"id": n["id"], "slug": n["slug"], "label": n["label"], "count": n["count"]}
                     for n in nodes if n["type"] == "family"],
        "usecases": [{"id": n["id"], "name": n["name"], "label": n["label"]} for n in nodes if n["type"] == "usecase"],
        "licenses": [{"id": n["id"], "slug": n["slug"], "label": n["label"], "count": n["count"]}
                     for n in nodes if n["type"] == "license"],
        "nodes": nodes,
        "links": links,
    }


def render(payload, template_path=TEMPLATE):
    with open(template_path, encoding="utf-8") as fh:
        template = fh.read()
    if PLACEHOLDER not in template:
        raise SystemExit("template is missing %s" % PLACEHOLDER)
    data = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    return template.replace(PLACEHOLDER, data)


def main(argv=None):
    ap = argparse.ArgumentParser(description="Build the interactive graph page.")
    ap.add_argument("--catalog", default=os.path.join(ROOT, "data", "catalog.sqlite"))
    ap.add_argument("--out", default=OUT)
    args = ap.parse_args(argv)
    payload = build_payload(args.catalog)
    html = render(payload)
    os.makedirs(os.path.dirname(args.out), exist_ok=True)
    with open(args.out, "w", encoding="utf-8") as fh:
        fh.write(html)
    print(json.dumps({"out": args.out, "bytes": len(html.encode()), "stats": payload["stats"],
                      "nodes": len(payload["nodes"]), "links": len(payload["links"])}, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
