"""Read layer over catalog.sqlite: every query the tools and resources need.

No ORM, no query builder: the schema is small and documented in
data/schema.sql, so plain SQL with named parameters is easier to audit than an
abstraction. Every method returns JSON-ready primitives.
"""
import json
import math
import os
import re
import sqlite3

from . import handoff
from .protocol import RpcError, RESOURCE_NOT_FOUND, INVALID_PARAMS

DEFAULT_LIMIT = 10
MAX_LIMIT = 50
MAX_NEIGHBOUR_NODES = 200
ENGINES = ("unity", "godot", "unreal")


def _clamp(limit):
    try:
        value = int(limit)
    except (TypeError, ValueError):
        return DEFAULT_LIMIT
    return max(1, min(MAX_LIMIT, value))


def _fts_match(text):
    """Turn free text into a safe FTS5 expression: quoted tokens, prefix on the last."""
    tokens = re.findall(r"[0-9A-Za-z_]+", text or "")
    if not tokens:
        return None
    quoted = ['"%s"' % t for t in tokens[:-1]]
    quoted.append('"%s"*' % tokens[-1])
    return " ".join(quoted)


def _short_id(full_id):
    return full_id.split(":", 1)[1] if ":" in full_id else full_id


class Catalog:
    def __init__(self, path):
        if not os.path.exists(path):
            raise FileNotFoundError("catalog not found: %s" % path)
        self.path = path
        self.conn = sqlite3.connect(path, check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA foreign_keys = ON")
        self._check_schema()

    # ------------------------------------------------------------------ setup
    def _check_schema(self):
        row = self.conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name='asset'").fetchone()
        if row is None:
            raise ValueError("%s is not an AssetGraph catalogue: table `asset` missing" % self.path)
        meta = {r["key"]: r["value"] for r in self.conn.execute("SELECT key,value FROM meta")}
        if "schema_version" not in meta:
            raise ValueError("%s has no schema_version in meta" % self.path)
        self.schema_version = int(meta["schema_version"])

    def close(self):
        self.conn.close()

    # ---------------------------------------------------------------- helpers
    def _rows(self, sql, params=()):
        return self.conn.execute(sql, params).fetchall()

    def _one(self, sql, params=()):
        return self.conn.execute(sql, params).fetchone()

    def _asset_row(self, ref):
        """Resolve `asset:slug`, `slug`, or an unambiguous suffix to one row."""
        if not ref:
            raise RpcError(INVALID_PARAMS, "asset_id is required")
        candidates = [ref]
        if not ref.startswith("asset:"):
            candidates.append("asset:" + ref)
        for cand in candidates:
            row = self._one(self.ASSET_SELECT + " WHERE a.id = ? AND a.superseded_by IS NULL", (cand,))
            if row:
                return row
        row = self._one(self.ASSET_SELECT + " WHERE a.id LIKE ? AND a.superseded_by IS NULL",
                        ("%:" + ref,))
        if row:
            return row
        row = self._one(self.ASSET_SELECT + " WHERE a.id LIKE ? AND a.superseded_by IS NULL",
                        ("asset:%" + ref + "%",))
        if row:
            return row
        raise RpcError(RESOURCE_NOT_FOUND, "unknown asset: %s" % ref)

    ASSET_SELECT = """
        SELECT a.id, a.name, a.type, a.family, a.family_basis, a.summary, a.tri_count, a.object_count,
               a.dim_x, a.dim_y, a.dim_z, a.texture_max, a.license_id, a.license_status, a.access,
               a.has_blend, a.has_gltf, a.has_gltf_godot, a.page_url, a.thumb_url, a.indexed_at,
               a.current_source_id,
               l.name AS license_name, l.commercial_ok, l.redistribution_ok, l.attribution_required,
               l.url AS license_url
          FROM asset a JOIN license l ON l.id = a.license_id
    """

    def _asset_dict(self, row):
        hand = handoff.for_family(row["family"]) or {}
        return {
            "id": row["id"],
            "slug": _short_id(row["id"]),
            "name": row["name"],
            "type": row["type"],
            "family": row["family"],
            "family_basis": row["family_basis"],
            "tris": row["tri_count"],
            "objects": row["object_count"],
            "size_m": [row["dim_x"], row["dim_y"], row["dim_z"]],
            "texture_max": row["texture_max"],
            "license": {
                "id": row["license_id"],
                "name": row["license_name"],
                "commercial_ok": bool(row["commercial_ok"]),
                "redistribution_ok": bool(row["redistribution_ok"]),
                "attribution_required": bool(row["attribution_required"]),
            },
            "formats": {"blend": bool(row["has_blend"]), "gltf": bool(row["has_gltf"]),
                        "gltf_godot": bool(row["has_gltf_godot"])},
            "page_url": row["page_url"],
            "thumb_url": row["thumb_url"],
            "handoff": {
                "formats": hand.get("formats"),
                "tris": hand.get("tris"),
                "collision": hand.get("collision"),
                "nanite": hand.get("nanite"),
                "export": hand.get("export"),
            } if hand else None,
        }

    def _use_case_scores(self, asset_id):
        rows = self._rows(
            "SELECT dst_id, props_json FROM edge WHERE src_id = ? AND rel = 'FITS_USECASE'", (asset_id,))
        out = {}
        for r in rows:
            props = json.loads(r["props_json"] or "{}")
            out[_short_id(r["dst_id"])] = float(props.get("score") or 0.0)
        return out

    def _degree(self, asset_id):
        row = self._one("SELECT count(*) AS n FROM edge WHERE src_id = ? OR dst_id = ?",
                        (asset_id, asset_id))
        return int(row["n"] if row else 0)

    # ------------------------------------------------------------------ tools
    def search(self, query=None, family=None, type=None, max_tris=None,
               license_ok=False, engine=None, limit=DEFAULT_LIMIT):
        limit = _clamp(limit)
        where, params = ["a.superseded_by IS NULL"], []
        match = _fts_match(query) if query else None

        if family:
            where.append("a.family = ?")
            params.append(family)
        if type:
            where.append("a.type = ?")
            params.append(type)
        if max_tris not in (None, ""):
            try:
                where.append("(a.tri_count IS NULL OR a.tri_count <= ?)")
                params.append(int(max_tris))
            except (TypeError, ValueError):
                raise RpcError(INVALID_PARAMS, "max_tris must be an integer")
        if license_ok:
            where.append("l.redistribution_ok = 1")
        if engine:
            if engine not in ENGINES:
                raise RpcError(INVALID_PARAMS, "engine must be one of %s" % (", ".join(ENGINES),))
            if engine == "godot":
                where.append("a.has_gltf_godot = 1")
            else:
                where.append("(a.has_gltf = 1 OR a.has_blend = 1)")

        clause = " AND ".join(where)
        if match:
            sql = (self.ASSET_SELECT.replace(
                "FROM asset a", "FROM asset_fts JOIN asset a ON a.id = asset_fts.id")
                + " WHERE asset_fts MATCH ? AND " + clause + " LIMIT 300")
            rows = self._rows(sql, [match] + params)
        else:
            sql = self.ASSET_SELECT + " WHERE " + clause + " ORDER BY a.tri_count IS NULL, a.tri_count LIMIT 300"
            rows = self._rows(sql, params)

        if not rows:
            return {"items": [], "count": 0,
                    "note": "no match; relax family/type/max_tris or try a single keyword"}

        # Rank: 0.55 lexical + 0.30 use-case + 0.10 degree + 0.05 licence.
        lex = {}
        if match:
            lex = {r["id"]: abs(r["lexical"]) for r in self._rows(
                "SELECT id, bm25(asset_fts) AS lexical FROM asset_fts WHERE asset_fts MATCH ?", (match,))}
        top_lex = max(lex.values()) if lex else 1.0
        top_deg = max((self._degree(r["id"]) for r in rows), default=1) or 1

        items = []
        for row in rows:
            uc = self._use_case_scores(row["id"])
            uc_score = max(uc.values()) if uc else 0.0
            lex_score = (lex.get(row["id"], 0.0) / top_lex) if lex else 0.0
            score = 0.55 * lex_score + 0.30 * uc_score + 0.10 * (self._degree(row["id"]) / top_deg) + \
                0.05 * (1.0 if row["redistribution_ok"] else 0.6)
            why = []
            if lex.get(row["id"]) is not None:
                why.append("lexical")
            if uc:
                why.append("use-case: " + ", ".join(sorted(uc)))
            if row["tri_count"] is not None:
                why.append("%d tris" % row["tri_count"])
            else:
                why.append("tris unmeasured")
            items.append({
                "id": row["id"],
                "name": row["name"],
                "family": row["family"],
                "type": row["type"],
                "tris": row["tri_count"],
                "license": row["license_id"],
                "redistributable": bool(row["redistribution_ok"]),
                "score": round(score, 3),
                "why": "; ".join(why),
            })
        items.sort(key=lambda x: (-x["score"], x["tris"] if x["tris"] is not None else 10 ** 12))
        return {"items": items[:limit], "count": len(items), "truncated": len(items) > limit}

    def fits_usecase(self, usecase, engine=None, max_tris=None, limit=DEFAULT_LIMIT):
        limit = _clamp(limit)
        use = self._one("SELECT * FROM use_case WHERE id = ? OR name = ?",
                        ("use_case:" + (usecase or ""), usecase))
        if not use:
            names = [r["name"] for r in self._rows("SELECT name FROM use_case ORDER BY name")]
            raise RpcError(INVALID_PARAMS, "unknown use case: %s" % usecase,
                           {"available": names})
        if engine and engine not in ENGINES:
            raise RpcError(INVALID_PARAMS, "engine must be one of %s" % (", ".join(ENGINES),))

        rows = self._rows(
            self.ASSET_SELECT.replace("FROM asset a", "FROM edge e JOIN asset a ON a.id = e.src_id")
            + " WHERE e.rel = 'FITS_USECASE' AND e.dst_id = ? AND a.superseded_by IS NULL"
            + " ORDER BY json_extract(e.props_json,'$.score') DESC, a.tri_count IS NULL, a.tri_count",
            (use["id"],))

        excluded = []
        items = []
        for row in rows:
            if max_tris not in (None, "") and row["tri_count"] is not None and row["tri_count"] > int(max_tris):
                excluded.append({"id": row["id"], "reason": "over tri budget (%d > %s)" % (row["tri_count"], max_tris)})
                continue
            if engine == "godot" and not row["has_gltf_godot"]:
                excluded.append({"id": row["id"], "reason": "no gltf_godot build: Godot would need Blender installed"})
                continue
            props = {}
            for e in self._rows("SELECT props_json FROM edge WHERE src_id=? AND dst_id=? AND rel='FITS_USECASE'",
                                (row["id"], use["id"])):
                props = json.loads(e["props_json"] or "{}")
            hand = handoff.for_family(row["family"]) or {}
            items.append({
                "id": row["id"],
                "name": row["name"],
                "family": row["family"],
                "tris": row["tri_count"],
                "use_case": use["name"],
                "score": round(float(props.get("score") or 0.0), 3),
                "basis": props.get("basis"),
                "format_for_engine": (hand.get("formats") or {}).get(engine) if engine else None,
                "nanite": hand.get("nanite"),
                "license": row["license_id"],
            })
        items.sort(key=lambda x: (-x["score"], x["tris"] if x["tris"] is not None else 10 ** 12))
        return {
            "use_case": {"name": use["name"], "goal": use["goal"],
                         "tri_budget": [use["tri_budget_min"], use["tri_budget_max"]],
                         "formats": json.loads(use["formats_json"] or "[]")},
            "engine": engine,
            "items": items[:limit],
            "count": len(items),
            "excluded": excluded[:8],
            "truncated": len(items) > limit,
        }

    def neighbors(self, node_id, rel=None, depth=1):
        try:
            depth = max(1, min(2, int(depth)))
        except (TypeError, ValueError):
            raise RpcError(INVALID_PARAMS, "depth must be 1 or 2")
        start = node_id if ":" in node_id else "asset:" + node_id
        known = self._one("SELECT id, type, label FROM node WHERE id = ?", (start,))
        if not known:
            raise RpcError(RESOURCE_NOT_FOUND, "unknown node: %s" % node_id)

        seen_nodes = {start: {"id": start, "type": known["type"], "label": known["label"]}}
        seen_edges = []
        frontier = [start]
        for _ in range(depth):
            nxt = []
            for current in frontier:
                sql = ("SELECT src_id, rel, dst_id, props_json FROM edge WHERE src_id = ? OR dst_id = ?")
                params = [current, current]
                if rel:
                    sql += " AND rel = ?"
                    params.append(rel)
                for e in self._rows(sql, params):
                    key = (e["src_id"], e["rel"], e["dst_id"])
                    if key in {(x["src"], x["rel"], x["dst"]) for x in seen_edges}:
                        continue
                    seen_edges.append({"src": e["src_id"], "rel": e["rel"], "dst": e["dst_id"],
                                       "props": json.loads(e["props_json"] or "{}")})
                    other = e["dst_id"] if e["src_id"] == current else e["src_id"]
                    if other not in seen_nodes:
                        meta = self._one("SELECT id, type, label FROM node WHERE id = ?", (other,))
                        if meta:
                            seen_nodes[other] = {"id": meta["id"], "type": meta["type"], "label": meta["label"]}
                            nxt.append(other)
                    if len(seen_nodes) >= MAX_NEIGHBOUR_NODES:
                        break
                if len(seen_nodes) >= MAX_NEIGHBOUR_NODES:
                    break
            frontier = nxt
            if not frontier or len(seen_nodes) >= MAX_NEIGHBOUR_NODES:
                break
        return {"node": seen_nodes[start], "depth": depth,
                "nodes": list(seen_nodes.values()), "edges": seen_edges,
                "truncated": len(seen_nodes) >= MAX_NEIGHBOUR_NODES}

    def similar(self, asset_id, k=5):
        k = _clamp(k)
        row = self._asset_row(asset_id)
        mine_uc = self._use_case_scores(row["id"])
        pool = self._rows(
            self.ASSET_SELECT + " WHERE a.family = ? AND a.id <> ? AND a.superseded_by IS NULL",
            (row["family"], row["id"]))
        mine_tris = row["tri_count"]
        out = []
        for cand in pool:
            their_uc = self._use_case_scores(cand["id"])
            shared = set(mine_uc) & set(their_uc)
            uc_overlap = (len(shared) / max(1, len(set(mine_uc) | set(their_uc)))) if mine_uc else 0.0
            if mine_tris and cand["tri_count"]:
                ratio = min(mine_tris, cand["tri_count"]) / max(mine_tris, cand["tri_count"])
            else:
                ratio = 0.5
            score = 0.6 * uc_overlap + 0.4 * ratio
            basis = []
            if shared:
                basis.append("shared use case: " + ", ".join(sorted(shared)))
            if mine_tris and cand["tri_count"]:
                basis.append("tri ratio %.2f" % ratio)
            out.append({
                "id": cand["id"], "name": cand["name"], "family": cand["family"],
                "tris": cand["tri_count"], "score": round(score, 3),
                "basis": "; ".join(basis) or "same family, no measurement to compare",
            })
        out.sort(key=lambda x: -x["score"])
        return {"asset": {"id": row["id"], "name": row["name"], "family": row["family"], "tris": row["tri_count"]},
                "items": out[:k], "count": len(out),
                "note": "computed on family + shared use case + tri ratio; no embeddings involved"}

    def check_constraints(self, asset_id, engine=None, tri_budget=None, shipping="game",
                          texture_limit=None):
        row = self._asset_row(asset_id)
        if engine and engine not in ENGINES:
            raise RpcError(INVALID_PARAMS, "engine must be one of %s" % (", ".join(ENGINES),))
        if shipping not in ("game", "asset_pack"):
            raise RpcError(INVALID_PARAMS, "shipping must be 'game' or 'asset_pack'")
        results = []

        def add(kind, status, measured, limit, note):
            results.append({"constraint": kind, "status": status,
                            "measured": measured, "limit": limit, "note": note})

        # poly budget
        if tri_budget not in (None, ""):
            budget = int(tri_budget)
            if row["tri_count"] is None:
                add("poly_budget", "unmeasured", None, budget,
                    "the source publishes no face count for this type; measure after import")
            elif row["tri_count"] > budget:
                add("poly_budget", "warn", row["tri_count"], budget,
                    "decimate or use a lower LOD before import")
            else:
                add("poly_budget", "pass", row["tri_count"], budget, "fits the budget")

        # format for the target engine
        if engine == "godot" and not row["has_gltf_godot"]:
            add("format", "block", "blend-only" if not row["has_gltf"] else "gltf, no gltf_godot",
                "gltf_godot",
                "Godot needs Blender installed to import a .blend; export glTF yourself first")
        elif engine and engine != "godot" and not (row["has_gltf"] or row["has_blend"]):
            add("format", "block", "no usable format", "fbx via blender", "regenerate the export")
        elif engine:
            add("format", "pass", "gltf_godot" if row["has_gltf_godot"] else "blend",
                (handoff.for_family(row["family"]) or {}).get("formats", {}).get(engine, "fbx"),
                "export with the family settings in handoff")

        # licence
        if shipping == "asset_pack" and not row["redistribution_ok"]:
            add("license", "block", row["license_id"], "redistributable",
                "Royalty Free forbids reselling the asset or shipping it as an asset pack; "
                "a cooked game build is allowed")
        else:
            add("license", "pass", row["license_id"],
                "redistribution" if shipping == "asset_pack" else "shipping inside a build",
                "keep it out of a directly extractable folder in the shipped build")

        # texture budget
        if texture_limit not in (None, ""):
            cap = int(texture_limit)
            if row["texture_max"] is None:
                add("texture", "unmeasured", None, cap, "resolution not published for this type")
            elif row["texture_max"] > cap:
                add("texture", "warn", row["texture_max"], cap, "downscale on import")
            else:
                add("texture", "pass", row["texture_max"], cap, "within budget")

        # nanite / translucency
        if engine == "unreal":
            if row["family"] in handoff.TRANSLUCENT_FAMILIES:
                add("engine_version", "warn", row["family"], "opaque",
                    "translucent materials cannot use Nanite and fall back to the default material")
            else:
                add("engine_version", "pass", row["family"], "opaque", "Nanite-safe while opaque")

        worst = "pass"
        for r in results:
            if r["status"] == "block":
                worst = "block"
                break
            if r["status"] in ("warn", "unmeasured") and worst == "pass":
                worst = r["status"]
        return {"asset": {"id": row["id"], "name": row["name"], "family": row["family"],
                          "tris": row["tri_count"], "license": row["license_id"]},
                "engine": engine, "shipping": shipping,
                "verdict": worst, "constraints": results}

    def status(self):
        meta = {r["key"]: r["value"] for r in self._rows("SELECT key,value FROM meta")}
        counts = {
            "assets": self._one("SELECT count(*) AS n FROM asset WHERE superseded_by IS NULL")["n"],
            "nodes": self._one("SELECT count(*) AS n FROM node")["n"],
            "edges": self._one("SELECT count(*) AS n FROM edge")["n"],
            "use_cases": self._one("SELECT count(*) AS n FROM use_case")["n"],
            "families": self._one("SELECT count(DISTINCT family) AS n FROM asset")["n"],
            "sources": self._one("SELECT count(*) AS n FROM asset_source")["n"],
            "fts_rows": self._one("SELECT count(*) AS n FROM asset_fts")["n"],
        }
        invariants = {
            "missing_license": self._one("SELECT count(*) AS n FROM v_invariant_missing_license")["n"],
            "unknown_license": self._one("SELECT count(*) AS n FROM v_invariant_unknown_license")["n"],
            "empty_usecase": self._one("SELECT count(*) AS n FROM v_invariant_empty_usecase")["n"],
        }
        families_in_db = {r["family"] for r in self._rows("SELECT DISTINCT family FROM asset")}
        return {
            "server": "assetgraph-mcp",
            "catalog": os.path.abspath(self.path),
            "schema_version": self.schema_version,
            "last_verified": meta.get("last_verified_utc"),
            "counts": counts,
            "invariants": invariants,
            "handoff_families": {"in_catalog": sorted(families_in_db),
                                 "with_handoff": [f for f in sorted(families_in_db) if handoff.for_family(f)],
                                 "missing_handoff": [f for f in sorted(families_in_db) if not handoff.for_family(f)]},
            "ok": all(v == 0 for v in invariants.values()) and
                  not [f for f in families_in_db if not handoff.for_family(f)],
        }

    # -------------------------------------------------------------- resources
    def asset_resource(self, ref):
        row = self._asset_row(ref)
        data = self._asset_dict(row)
        data["use_cases"] = self._use_case_scores(row["id"])
        return data

    def license_resource(self, ref):
        row = self._asset_row(ref)
        license_row = self._one("SELECT * FROM license WHERE id = ?", (row["license_id"],))
        sources = self._rows(
            "SELECT rel, dst_id FROM edge WHERE src_id = ? AND rel IN ('FROM_SOURCE','HAS_LICENSE')", (row["id"],))
        return {
            "asset": {"id": row["id"], "name": row["name"]},
            "license": {
                "id": license_row["id"],
                "name": license_row["name"],
                "url": license_row["url"],
                "commercial_ok": bool(license_row["commercial_ok"]),
                "redistribution_ok": bool(license_row["redistribution_ok"]),
                "attribution_required": bool(license_row["attribution_required"]),
                "evidence_sha256": license_row["evidence_sha256"],
                "checked_at": license_row["checked_at"],
                "status": row["license_status"],
            },
            "shipping_rules": {
                "commercial_game": "allowed under both Blendkit licences",
                "asset_pack_resale": "allowed for CC0 only"
                if license_row["redistribution_ok"] else "forbidden under Royalty Free",
                "extractable_in_build": "must not be directly extractable (Royalty Free FAQ)",
            },
            "edges": [{"rel": r["rel"], "to": r["dst_id"]} for r in sources],
        }

    def provenance_resource(self, ref):
        row = self._asset_row(ref)
        src = self._one("SELECT * FROM asset_source WHERE id = ?",
                        (row["current_source_id"],)) if row["current_source_id"] else None
        versions = self._rows(
            "SELECT record_hash, fetched_at FROM asset_version WHERE asset_id = ? ORDER BY fetched_at DESC LIMIT 5",
            (row["id"],))
        return {
            "asset": {"id": row["id"], "name": row["name"]},
            "source": None if src is None else {
                "id": src["id"], "kind": src["kind"], "native_id": src["native_id"],
                "page_url": src["page_url"], "api_endpoint": src["api_endpoint"],
                "fetched_at": src["fetched_at"], "snapshot_sha256": src["snapshot_sha256"],
                "parser_version": src["parser_version"],
            },
            "record_hash": (self._one("SELECT record_hash FROM asset WHERE id = ?",
                                      (row["id"],)) or {"record_hash": None})["record_hash"],
            "versions": [dict(v) for v in versions],
            "verified_on": "2026-12-28",
            "note": "re-ingest is idempotent: a row is rewritten only when its record_hash changes",
        }

    def usecase_resource(self, slug):
        slug = slug.replace("use_case:", "")
        use = self._one("SELECT * FROM use_case WHERE id = ? OR name = ?", ("use_case:" + slug, slug))
        if not use:
            raise RpcError(RESOURCE_NOT_FOUND, "unknown use case: %s" % slug)
        members = self._rows(
            "SELECT a.id, a.name, a.family, a.tri_count, e.props_json FROM edge e "
            "JOIN asset a ON a.id = e.src_id WHERE e.rel='FITS_USECASE' AND e.dst_id=? "
            "ORDER BY json_extract(e.props_json,'$.score') DESC, a.tri_count IS NULL, a.tri_count",
            (use["id"],))
        return {
            "id": use["id"], "name": use["name"], "goal": use["goal"],
            "tri_budget": [use["tri_budget_min"], use["tri_budget_max"]],
            "formats": json.loads(use["formats_json"] or "[]"),
            "members": [{"id": m["id"], "name": m["name"], "family": m["family"],
                         "tris": m["tri_count"],
                         "score": json.loads(m["props_json"] or "{}").get("score")} for m in members],
        }

    def stats_resource(self):
        by_family = [{"family": r["family"], "assets": r["n"]} for r in self._rows(
            "SELECT family, count(*) AS n FROM asset GROUP BY family ORDER BY n DESC")]
        by_license = [{"license": r["license_id"], "assets": r["n"]} for r in self._rows(
            "SELECT license_id, count(*) AS n FROM asset GROUP BY license_id ORDER BY n DESC")]
        by_type = [{"type": r["type"], "assets": r["n"]} for r in self._rows(
            "SELECT type, count(*) AS n FROM asset GROUP BY type ORDER BY n DESC")]
        formats = {
            "blend": self._one("SELECT count(*) AS n FROM asset WHERE has_blend=1")["n"],
            "gltf": self._one("SELECT count(*) AS n FROM asset WHERE has_gltf=1")["n"],
            "gltf_godot": self._one("SELECT count(*) AS n FROM asset WHERE has_gltf_godot=1")["n"],
        }
        tris = self._one("SELECT count(*) AS n, min(tri_count) AS lo, max(tri_count) AS hi, "
                         "avg(tri_count) AS mean FROM asset WHERE tri_count IS NOT NULL")
        return {
            "status": self.status(),
            "by_family": by_family, "by_license": by_license, "by_type": by_type,
            "formats": formats,
            "tri_counts": {"measured": tris["n"], "min": tris["lo"], "max": tris["hi"],
                           "mean": round(tris["mean"], 1) if tris["mean"] is not None else None},
        }

    def graph_schema(self):
        node_types = [{"type": r["type"], "nodes": r["n"]} for r in self._rows(
            "SELECT type, count(*) AS n FROM node GROUP BY type ORDER BY n DESC")]
        rels = [{"rel": r["rel"], "edges": r["n"]} for r in self._rows(
            "SELECT rel, count(*) AS n FROM edge GROUP BY rel ORDER BY n DESC")]
        return {
            "schema_version": self.schema_version,
            "node_types": node_types,
            "edge_types": rels,
            "node_definition": "node(id, type, label); every typed table owns one node row",
            "edge_definition": "edge(src_id, rel, dst_id, props_json) with a PRIMARY KEY on the first three",
            "families": handoff.families(),
            "engines": list(ENGINES),
            "invariants": ["v_invariant_missing_license", "v_invariant_unknown_license",
                           "v_invariant_empty_usecase"],
        }
