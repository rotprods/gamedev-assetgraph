"""Read layer over catalog.sqlite: every query the tools and resources need.

Rules this module exists to keep honest:
- The connection is read-only: the server can never write to the catalogue.
- A missing measurement is reported as `unmeasured`, never as `pass`.
- The constraint verdict ranks block > unmeasured > warn > pass, and a call that
  supplied no checkable constraint returns `incomplete`, not `pass`.
- An ambiguous asset reference is an error with candidates, never the first row.
"""
import json
import os
import re
import sqlite3
import urllib.parse

from . import handoff
from .protocol import RpcError, RESOURCE_NOT_FOUND, INVALID_PARAMS

SUPPORTED_SCHEMA_VERSIONS = (2,)   # v2 adds the measurement view
DEFAULT_LIMIT = 10
MAX_LIMIT = 50
MAX_NEIGHBOURS = 200
MAX_NEIGHBOUR_EDGES = 500
MAX_REF_LEN = 120
MIN_PREFIX = 3          # shorter tokens are matched exactly, not by prefix
MAX_FTS_TOKENS = 8
ENGINES = ("unity", "godot", "unreal")
SHIPPING = ("game", "asset_pack")
VERDICT_RANK = {"pass": 0, "warn": 1, "unmeasured": 2, "block": 3}


# --------------------------------------------------------------------- helpers
def _clamp(value, low=1, high=MAX_LIMIT, default=DEFAULT_LIMIT):
    try:
        number = int(value)
    except (TypeError, ValueError):
        return default
    return max(low, min(high, number))


def _int_arg(value, name, minimum=1, maximum=10 ** 9):
    """Strict integer argument: bools and strings are rejected, not coerced."""
    if isinstance(value, bool) or not isinstance(value, int):
        raise RpcError(INVALID_PARAMS, "%s must be an integer" % name)
    if value < minimum or value > maximum:
        raise RpcError(INVALID_PARAMS, "%s must be between %d and %d" % (name, minimum, maximum))
    return value


def _short(full_id):
    return full_id.split(":", 1)[1] if ":" in full_id else full_id


def _fts_match(text):
    """FTS5 expression: quoted tokens, prefix only for long-enough tokens."""
    tokens = re.findall(r"[0-9A-Za-z_]{2,}|[0-9A-Za-z]", text or "")
    if not tokens:
        return None
    tokens = tokens[:MAX_FTS_TOKENS]
    parts = []
    for token in tokens[:-1]:
        parts.append('"%s"' % token)
    last = tokens[-1]
    parts.append('"%s"*' % last if len(last) >= MIN_PREFIX else '"%s"' % last)
    return " ".join(parts)


def _like_escape(text):
    return text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


class Catalog:
    ASSET_SELECT = """
        SELECT a.id, a.name, a.type, a.family, a.family_basis, a.summary, a.tri_count,
               a.object_count, a.dim_x, a.dim_y, a.dim_z, a.texture_max, a.license_id,
               a.license_status, a.access, a.has_blend, a.has_gltf, a.has_gltf_godot,
               a.page_url, a.thumb_url, a.indexed_at, a.current_source_id,
               l.name AS license_name, l.commercial_ok, l.redistribution_ok,
               l.attribution_required, l.url AS license_url
          FROM asset a JOIN license l ON l.id = a.license_id
    """

    def __init__(self, path):
        if not os.path.exists(path):
            raise FileNotFoundError("catalog not found: %s" % path)
        self.path = path
        encoded = urllib.parse.quote(os.path.abspath(path))
        # Read-only, but not `immutable`: the catalogue is append-only for measurements, and
        # an immutable connection would keep serving the snapshot it opened with, hiding
        # every measurement recorded while the server runs.
        self.conn = sqlite3.connect("file:%s?mode=ro" % encoded, uri=True,
                                    check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA query_only = ON")
        self._check_schema()

    def _check_schema(self):
        try:
            tables = {r["name"] for r in self.conn.execute(
                "SELECT name FROM sqlite_master WHERE type IN ('table','view')")}
        except sqlite3.DatabaseError as exc:
            raise ValueError("%s is not readable as an AssetGraph catalogue: %s" % (self.path, exc))
        required = {"asset", "license", "edge", "node", "use_case", "asset_fts", "meta",
                    "asset_source", "v_invariant_missing_license", "v_invariant_unknown_license",
                    "v_invariant_empty_usecase", "v_invariant_asset_without_node",
                    "v_latest_measurement"}
        missing = sorted(required - tables)
        if missing:
            raise ValueError("%s is not an AssetGraph catalogue (missing: %s)" %
                             (self.path, ", ".join(missing)))
        meta = {r["key"]: r["value"] for r in self.conn.execute("SELECT key,value FROM meta")}
        try:
            version = int(meta.get("schema_version", ""))
        except (TypeError, ValueError):
            raise ValueError("catalogue has no numeric schema_version")
        if version not in SUPPORTED_SCHEMA_VERSIONS:
            raise ValueError("catalogue schema_version %s is not supported (this server reads %s)" %
                             (version, ", ".join(str(v) for v in SUPPORTED_SCHEMA_VERSIONS)))
        self.schema_version = version

    def close(self):
        self.conn.close()

    # ------------------------------------------------------------- row helpers
    def _rows(self, sql, params=()):
        return self.conn.execute(sql, params).fetchall()

    def _one(self, sql, params=()):
        return self.conn.execute(sql, params).fetchone()

    def _resolve(self, ref):
        """Resolve one asset: exact id, short slug, or alias. Ambiguity is an error."""
        if not isinstance(ref, str) or not ref.strip():
            raise RpcError(INVALID_PARAMS, "asset_id must be a non-empty string")
        ref = ref.strip()
        if len(ref) > MAX_REF_LEN:
            raise RpcError(INVALID_PARAMS, "asset_id is longer than %d characters" % MAX_REF_LEN)

        exact = [ref] if ref.startswith("asset:") else ["asset:" + ref, ref]
        for candidate in exact:
            row = self._one(self.ASSET_SELECT + " WHERE a.id = ? AND a.superseded_by IS NULL",
                            (candidate,))
            if row:
                return row
        alias = self._one(
            "SELECT asset_id FROM asset_alias WHERE alias_id = ?", (ref,))
        if alias:
            row = self._one(self.ASSET_SELECT + " WHERE a.id = ? AND a.superseded_by IS NULL",
                            (alias["asset_id"],))
            if row:
                return row

        needle = "%" + _like_escape(ref.lower()) + "%"
        rows = self._rows(
            self.ASSET_SELECT + " WHERE lower(a.id) LIKE ? ESCAPE '\\' AND a.superseded_by IS NULL"
            " ORDER BY length(a.id) LIMIT 6", (needle,))
        if len(rows) == 1:
            return rows[0]
        if len(rows) > 1:
            raise RpcError(INVALID_PARAMS, "ambiguous asset reference: %s" % ref[:80],
                           {"candidates": [{"id": r["id"], "name": r["name"]} for r in rows]})
        raise RpcError(RESOURCE_NOT_FOUND, "unknown asset: %s" % ref[:80])

    def _asset_dict(self, row):
        hand = handoff.for_family(row["family"]) or {}
        return {
            "id": row["id"],
            "slug": _short(row["id"]),
            "name": row["name"],
            "type": row["type"],
            "family": row["family"],
            "family_basis": row["family_basis"],
            "tris": row["tri_count"],
            "objects": row["object_count"],
            "size_m": [row["dim_x"], row["dim_y"], row["dim_z"]],
            "texture_max": row["texture_max"],
            "access": row["access"],
            "license": {
                "id": row["license_id"],
                "name": row["license_name"],
                "commercial_ok": bool(row["commercial_ok"]),
                "redistribution_ok": bool(row["redistribution_ok"]),
                "attribution_required": bool(row["attribution_required"]),
                "status": row["license_status"],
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

    def _latest_measurement(self, asset_id, engine=None):
        """The newest measurement written back by an engine, or None."""
        sql = "SELECT * FROM v_latest_measurement WHERE asset_id = ?"
        params = [asset_id]
        if engine:
            sql += " AND engine = ?"
            params.append(engine)
        return self._one(sql + " ORDER BY measured_at DESC LIMIT 1", params)

    def _use_case_scores_map(self, asset_ids):
        """One query instead of one per asset."""
        if not asset_ids:
            return {}
        chunk = list(asset_ids)
        placeholders = ",".join("?" * len(chunk))
        out = {}
        for row in self._rows(
                "SELECT src_id, dst_id, props_json FROM edge WHERE rel='FITS_USECASE' "
                "AND src_id IN (%s)" % placeholders, chunk):
            props = json.loads(row["props_json"] or "{}")
            out.setdefault(row["src_id"], {})[_short(row["dst_id"])] = float(props.get("score") or 0.0)
        return out

    def _degrees(self, asset_ids):
        if not asset_ids:
            return {}
        chunk = list(asset_ids)
        placeholders = ",".join("?" * len(chunk))
        sql = ("SELECT id, count(*) AS n FROM ("
               "  SELECT src_id AS id FROM edge WHERE src_id IN (%s)"
               "  UNION ALL SELECT dst_id AS id FROM edge WHERE dst_id IN (%s)"
               ") GROUP BY id" % (placeholders, placeholders))
        return {r["id"]: r["n"] for r in self._rows(sql, chunk + chunk)}

    # ------------------------------------------------------------------- search
    def search(self, query=None, family=None, type=None, max_tris=None, license_ok=False,
               engine=None, limit=DEFAULT_LIMIT):
        limit = _clamp(limit)
        if engine and engine not in ENGINES:
            raise RpcError(INVALID_PARAMS, "engine must be one of %s" % (", ".join(ENGINES),))
        if max_tris not in (None, ""):
            max_tris = _int_arg(max_tris, "max_tris")

        where, params = ["a.superseded_by IS NULL", "a.access = 'free'"], []
        if family:
            where.append("a.family = ?")
            params.append(family)
        if type:
            where.append("a.type = ?")
            params.append(type)
        if max_tris is not None:
            where.append("(a.tri_count IS NULL OR a.tri_count > 0 AND a.tri_count <= ?)")
            params.append(max_tris)
        if license_ok:
            where.append("l.redistribution_ok = 1")
        if engine:
            where.extend(self._engine_sql(engine))

        match = _fts_match(query) if query else None
        if query and match is None:
            raise RpcError(INVALID_PARAMS,
                           "query has no searchable tokens (2+ letters or digits); "
                           "use family/type filters or a longer keyword",
                           {"query": str(query)[:80]})

        clause = " AND ".join(where)
        if match:
            sql = self.ASSET_SELECT.replace(
                "FROM asset a", "FROM asset_fts JOIN asset a ON a.id = asset_fts.id")
            sql += " WHERE asset_fts MATCH ? AND " + clause + " LIMIT 300"
            rows = self._rows(sql, [match] + params)
            lexical = {r["id"]: abs(r["lexical"]) for r in self._rows(
                "SELECT id, bm25(asset_fts) AS lexical FROM asset_fts WHERE asset_fts MATCH ? LIMIT 300",
                (match,))}
        else:
            rows = self._rows(self.ASSET_SELECT + " WHERE " + clause +
                              " ORDER BY a.tri_count IS NULL, a.tri_count, a.name LIMIT 300", params)
            lexical = {}

        if not rows:
            return {"items": [], "count": 0,
                    "note": "no match; relax family/type/max_tris/engine or try a single keyword"}

        ids = [r["id"] for r in rows]
        uc_map = self._use_case_scores_map(ids)
        degrees = self._degrees(ids)
        top_lex = max(lexical.values()) if lexical else 0.0
        top_deg = max(degrees.values()) if degrees else 1

        items = []
        for row in rows:
            use_cases = uc_map.get(row["id"], {})
            uc_score = max(use_cases.values()) if use_cases else 0.0
            lex_score = (lexical.get(row["id"], 0.0) / top_lex) if top_lex else 0.0
            score = (0.55 * lex_score + 0.30 * uc_score +
                     0.10 * (degrees.get(row["id"], 0) / top_deg) +
                     0.05 * (1.0 if row["redistribution_ok"] else 0.6))
            why = []
            if row["id"] in lexical:
                why.append("lexical")
            if use_cases:
                why.append("use-case: " + ", ".join(sorted(use_cases)))
            why.append("%d tris" % row["tri_count"] if row["tri_count"] else "tris unmeasured")
            items.append({
                "id": row["id"], "name": row["name"], "family": row["family"],
                "type": row["type"], "tris": row["tri_count"], "license": row["license_id"],
                "redistributable": bool(row["redistribution_ok"]),
                "score": round(min(1.0, score), 3), "why": "; ".join(why),
            })
        items.sort(key=lambda x: (-x["score"], x["tris"] if x["tris"] else 10 ** 12))
        return {"items": items[:limit], "count": len(items), "truncated": len(items) > limit}

    def _engine_sql(self, engine):
        """Engine filter expressed as SQL facts, not as one flag.

        Unity and Unreal import FBX and (in practice) glTF; neither reads a .blend
        without Blender. Only models and scenes depend on the mesh formats, so
        materials, HDRIs and node groups are not filtered by them.
        """
        if engine == "godot":
            return ["(a.type NOT IN ('model','scene') OR a.has_gltf_godot = 1 OR a.has_gltf = 1)"]
        return ["(a.type NOT IN ('model','scene') OR a.has_blend = 1 OR a.has_gltf = 1)"]

    # --------------------------------------------------------------- use cases
    def fits_usecase(self, usecase, engine=None, max_tris=None, limit=DEFAULT_LIMIT):
        limit = _clamp(limit)
        if engine and engine not in ENGINES:
            raise RpcError(INVALID_PARAMS, "engine must be one of %s" % (", ".join(ENGINES),))
        if max_tris not in (None, ""):
            max_tris = _int_arg(max_tris, "max_tris")
        if not isinstance(usecase, str) or not usecase.strip():
            raise RpcError(INVALID_PARAMS, "usecase must be a non-empty string")
        name = usecase.strip()
        use = self._one("SELECT * FROM use_case WHERE id = ? OR name = ?",
                        ("use_case:" + name, name))
        if not use:
            names = [r["name"] for r in self._rows("SELECT name FROM use_case ORDER BY name")]
            raise RpcError(INVALID_PARAMS, "unknown use case: %s" % name[:80],
                           {"available": names})

        rows = self._rows(
            self.ASSET_SELECT.replace("FROM asset a", "FROM edge e JOIN asset a ON a.id = e.src_id")
            + " WHERE e.rel='FITS_USECASE' AND e.dst_id=? AND a.superseded_by IS NULL"
              " AND a.access='free'", (use["id"],))
        props = {}
        for edge in self._rows("SELECT src_id, props_json FROM edge WHERE rel='FITS_USECASE' AND dst_id=?",
                               (use["id"],)):
            props[edge["src_id"]] = json.loads(edge["props_json"] or "{}")

        items, excluded = [], []
        for row in rows:
            if max_tris is not None and row["tri_count"] and row["tri_count"] > max_tris:
                excluded.append({"id": row["id"], "name": row["name"],
                                 "reason": "over tri budget (%d > %d)" % (row["tri_count"], max_tris)})
                continue
            compatibility = self._format_status(row, engine) if engine else None
            if compatibility and compatibility["status"] == "block":
                excluded.append({"id": row["id"], "name": row["name"], "reason": compatibility["note"]})
                continue
            hand = handoff.for_family(row["family"]) or {}
            entry = {
                "id": row["id"], "name": row["name"], "family": row["family"],
                "tris": row["tri_count"], "use_case": use["name"],
                "score": round(float(props.get(row["id"], {}).get("score") or 0.0), 3),
                "basis": props.get(row["id"], {}).get("basis"),
                "license": row["license_id"],
                "redistributable": bool(row["redistribution_ok"]),
                "nanite": hand.get("nanite"),
            }
            if engine:
                entry["format_for_engine"] = (hand.get("formats") or {}).get(engine)
                entry["format_status"] = compatibility["status"]
            items.append(entry)
        items.sort(key=lambda x: (-x["score"], x["tris"] if x["tris"] else 10 ** 12))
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

    # ------------------------------------------------------------------- graph
    def neighbors(self, node_id, rel=None, depth=1):
        depth = _int_arg(depth, "depth", 1, 2)
        if not isinstance(node_id, str) or not node_id.strip():
            raise RpcError(INVALID_PARAMS, "node_id must be a non-empty string")
        start = node_id.strip()
        if ":" not in start:
            start = "asset:" + start
        known = self._one("SELECT id, type, label FROM node WHERE id = ?", (start,))
        if not known:
            raise RpcError(RESOURCE_NOT_FOUND, "unknown node: %s" % start[:80])

        seen_nodes = {start: {"id": start, "type": known["type"], "label": known["label"]}}
        seen_edges, seen_keys = [], set()
        frontier, truncated = [start], False
        for _ in range(depth):
            nxt = []
            for current in frontier:
                sql = "SELECT src_id, rel, dst_id, props_json FROM edge WHERE src_id = ? OR dst_id = ?"
                params = [current, current]
                if rel:
                    sql += " AND rel = ?"
                    params.append(rel)
                for edge in self._rows(sql, params):
                    key = (edge["src_id"], edge["rel"], edge["dst_id"])
                    if key in seen_keys:
                        continue
                    seen_keys.add(key)
                    seen_edges.append({"src": edge["src_id"], "rel": edge["rel"],
                                       "dst": edge["dst_id"],
                                       "props": json.loads(edge["props_json"] or "{}")})
                    other = edge["dst_id"] if edge["src_id"] == current else edge["src_id"]
                    if other not in seen_nodes:
                        meta = self._one("SELECT id,type,label FROM node WHERE id = ?", (other,))
                        if meta:
                            seen_nodes[other] = {"id": meta["id"], "type": meta["type"],
                                                 "label": meta["label"]}
                            nxt.append(other)
                    if len(seen_nodes) >= MAX_NEIGHBOURS or len(seen_edges) >= MAX_NEIGHBOUR_EDGES:
                        truncated = True
                        break
                if truncated:
                    break
            frontier = nxt
            if not frontier or truncated:
                break
        return {"node": seen_nodes[start], "depth": depth, "nodes": list(seen_nodes.values()),
                "edges": seen_edges, "truncated": truncated}

    def similar(self, asset_id, k=5):
        k = _clamp(k, 1, 20, 5)
        row = self._resolve(asset_id)
        mine = self._use_case_scores_map([row["id"]]).get(row["id"], {})
        pool = self._rows(
            self.ASSET_SELECT + " WHERE a.family = ? AND a.id <> ? AND a.superseded_by IS NULL"
                                " AND a.access = 'free'", (row["family"], row["id"]))
        theirs = self._use_case_scores_map([r["id"] for r in pool])
        items = []
        for candidate in pool:
            their = theirs.get(candidate["id"], {})
            shared = set(mine) & set(their)
            overlap = len(shared) / max(1, len(set(mine) | set(their))) if mine else 0.0
            if row["tri_count"] and candidate["tri_count"]:
                ratio = min(row["tri_count"], candidate["tri_count"]) / max(row["tri_count"], candidate["tri_count"])
            else:
                ratio = 0.5
            basis = []
            if shared:
                basis.append("shared use case: " + ", ".join(sorted(shared)))
            basis.append("tri ratio %.2f" % ratio)
            items.append({"id": candidate["id"], "name": candidate["name"],
                          "family": candidate["family"], "tris": candidate["tri_count"],
                          "score": round(min(1.0, 0.6 * overlap + 0.4 * ratio), 3),
                          "basis": "; ".join(basis)})
        items.sort(key=lambda x: -x["score"])
        return {"asset": {"id": row["id"], "name": row["name"], "family": row["family"],
                          "tris": row["tri_count"]},
                "items": items[:k], "count": len(items),
                "note": "computed from family, shared use cases and tri ratio; no embeddings"}

    # ------------------------------------------------------------------ the gate
    def _format_status(self, row, engine):
        """How the asset reaches this engine, per the family handoff."""
        family_formats = (handoff.for_family(row["family"]) or {}).get("formats") or {}
        declared = family_formats.get(engine)
        if row["type"] in ("material", "hdr", "nodegroup"):
            if row["type"] == "nodegroup":
                return {"status": "warn", "note": "node groups do not port: rebuild the effect in the "
                                                  "engine (%s)" % (declared or "engine FX system")}
            if row["type"] == "hdr":
                return {"status": "pass", "note": "import as %s, never through FBX or glTF" % (declared or "hdr")}
            return {"status": "pass" if (row["has_gltf"] or row["has_blend"]) else "warn",
                    "note": "append as %s; procedural trees must be re-authored as engine shaders"
                            % (declared or "material")}
        if engine == "godot":
            if row["has_gltf_godot"]:
                return {"status": "pass", "note": "gltf_godot imports directly"}
            if row["has_gltf"]:
                return {"status": "warn", "note": "plain glTF works in Godot 4; the gltf_godot export is tuned"}
            if row["has_blend"]:
                return {"status": "warn", "note": "needs Blender installed so Godot can import the .blend"}
            return {"status": "block", "note": "no glTF and no .blend to convert"}
        if engine in ("unity", "unreal"):
            if row["has_blend"] or row["has_gltf"]:
                note = "export FBX from the .blend" if row["has_blend"] else "glTF via glTFast (Unity)"
                if engine == "unreal" and not row["has_blend"]:
                    note = "glTF import is experimental in UE5; prefer an FBX export"
                return {"status": "pass", "note": note}
            return {"status": "block", "note": "no source file to convert"}
        return {"status": "pass", "note": "no engine requested"}

    def check_constraints(self, asset_id, engine=None, tri_budget=None, shipping="game",
                          texture_limit=None):
        row = self._resolve(asset_id)
        if engine and engine not in ENGINES:
            raise RpcError(INVALID_PARAMS, "engine must be one of %s" % (", ".join(ENGINES),))
        if shipping not in SHIPPING:
            raise RpcError(INVALID_PARAMS, "shipping must be 'game' or 'asset_pack'")
        if tri_budget not in (None, ""):
            tri_budget = _int_arg(tri_budget, "tri_budget")
        if texture_limit not in (None, ""):
            texture_limit = _int_arg(texture_limit, "texture_limit", 128, 16384)

        results = []

        def add(kind, status, measured, limit, note):
            results.append({"constraint": kind, "status": status, "measured": measured,
                            "limit": limit, "note": note})

        # availability + licence: always evaluated
        if row["access"] != "free":
            add("access", "block", row["access"], "free",
                "not a free asset: the catalogue is free-only, so this row needs review")
        else:
            add("access", "pass", "free", "free", "free to download")

        if row["license_status"] != "verified":
            add("license", "unmeasured", row["license_status"], "verified",
                "licence not verified against the source; a human must confirm before shipping")
        elif not row["commercial_ok"]:
            add("license", "block", row["license_id"], "commercial use",
                "this licence does not allow commercial use")
        elif shipping == "asset_pack" and not row["redistribution_ok"]:
            add("license", "block", row["license_id"], "redistributable",
                "Royalty Free forbids reselling the asset or shipping it as an asset pack; "
                "a cooked game build is allowed")
        else:
            note = "attribution required in the credits" if row["attribution_required"] \
                else "no attribution required"
            add("license", "pass" if not row["attribution_required"] else "warn",
                row["license_id"], "shipping inside a build", note)

        # poly budget: a measurement from the engine outranks the catalogue claim
        measurement = self._latest_measurement(row["id"])
        measured_tris = int(measurement["tris"]) if measurement and measurement["tris"] else None
        if tri_budget is not None:
            if measured_tris:
                note = "measured in %s on %s" % (measurement["engine"], measurement["measured_at"])
                if row["tri_count"] and row["tri_count"] > 0:
                    ratio = measured_tris / row["tri_count"]
                    if ratio < 0.85 or ratio > 1.15:
                        note += "; the catalogue says %d, so the catalogue value is stale" % row["tri_count"]
                status = "warn" if measured_tris > tri_budget else "pass"
                if status == "warn":
                    note += "; decimate or pick a lower LOD"
                add("poly_budget", status, measured_tris, tri_budget, note)
            elif not row["tri_count"]:
                add("poly_budget", "unmeasured", None, tri_budget,
                    "no usable face count published and nothing measured yet; "
                    "import it and run the verify step")
            elif row["tri_count"] > tri_budget:
                add("poly_budget", "warn", row["tri_count"], tri_budget,
                    "catalogue value (not measured); decimate or pick a lower LOD before import")
            else:
                add("poly_budget", "pass", row["tri_count"], tri_budget,
                    "catalogue value (not measured) fits the budget")

        # engine format
        if engine:
            status = self._format_status(row, engine)
            add("format", status["status"],
                "gltf_godot" if row["has_gltf_godot"] else ("gltf" if row["has_gltf"]
                                                            else ("blend" if row["has_blend"] else "none")),
                (handoff.for_family(row["family"]) or {}).get("formats", {}).get(engine, "n/a"),
                status["note"])
            if engine == "unreal":
                if row["family"] in handoff.TRANSLUCENT_FAMILIES:
                    add("engine_version", "warn", row["family"], "opaque",
                        "translucent materials cannot use Nanite and fall back to the default material")
                else:
                    add("engine_version", "pass", row["family"], "opaque", "Nanite-safe while opaque")

        # texture budget
        if texture_limit is not None:
            if not row["texture_max"]:
                add("texture", "unmeasured", None, texture_limit,
                    "texture resolution not published for this type")
            elif row["texture_max"] > texture_limit:
                add("texture", "warn", row["texture_max"], texture_limit, "downscale on import")
            else:
                add("texture", "pass", row["texture_max"], texture_limit, "within budget")

        optional = [r for r in results if r["constraint"] not in ("access", "license")]
        ranked = max((r["status"] for r in results), key=lambda s: VERDICT_RANK[s])
        if ranked == "block":
            verdict = "block"                 # a blocker never hides behind an absent check
        elif not optional:
            verdict = "incomplete"            # only availability/licence were looked at
        else:
            verdict = ranked
        return {
            "asset": {"id": row["id"], "name": row["name"], "family": row["family"],
                      "tris": row["tri_count"], "catalogue_tris": row["tri_count"],
                      "measured_tris": measured_tris,
                      "measurement": None if not measurement else {
                          "engine": measurement["engine"], "measured_at": measurement["measured_at"],
                          "project": measurement["project"]},
                      "license": row["license_id"], "access": row["access"]},
            "engine": engine, "shipping": shipping,
            "verdict": verdict,
            "verdict_note": {
                "pass": "every evaluated constraint passed",
                "warn": "usable with the warnings listed",
                "unmeasured": "at least one constraint cannot be evaluated: measure it, do not assume",
                "block": "do not ship or import as requested",
                "incomplete": "no engine, tri budget or texture limit was supplied: nothing to gate",
            }[verdict],
            "constraints": results,
            "evaluated": len(optional),
        }

    # ------------------------------------------------------------------ status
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
            "measurements": self._one(
                "SELECT count(*) AS n FROM edge WHERE rel = 'MEASURED_AS'")["n"],
            "measured_assets": self._one(
                "SELECT count(DISTINCT src_id) AS n FROM edge WHERE rel = 'MEASURED_AS'")["n"],
            "measured_tris": self._one(
                "SELECT count(*) AS n FROM asset WHERE tri_count IS NOT NULL AND tri_count > 0")["n"],
        }
        invariants, detail = {}, {}
        for view in ("v_invariant_missing_license", "v_invariant_unknown_license",
                     "v_invariant_empty_usecase", "v_invariant_asset_without_node"):
            rows = self._rows("SELECT * FROM " + view + " LIMIT 5")
            invariants[view] = self._one("SELECT count(*) AS n FROM " + view)["n"]
            detail[view] = [dict(r) for r in rows]
        fk = self._rows("PRAGMA foreign_key_check")
        invariants["foreign_key_violations"] = len(fk)
        families = {r["family"] for r in self._rows("SELECT DISTINCT family FROM asset")}
        missing_handoff = sorted(f for f in families if not handoff.for_family(f))
        return {
            "server": "assetgraph-mcp",
            "catalog": os.path.basename(self.path),
            "schema_version": self.schema_version,
            "last_verified": meta.get("last_verified_utc"),
            "counts": counts,
            "invariants": invariants,
            "invariant_detail": detail,
            "handoff_families": {"in_catalog": sorted(families),
                                 "missing_handoff": missing_handoff},
            "ok": all(v == 0 for v in invariants.values()) and not missing_handoff,
            "read_only": True,
        }

    # --------------------------------------------------------------- resources
    def asset_resource(self, ref):
        row = self._resolve(ref)
        data = self._asset_dict(row)
        data["use_cases"] = self._use_case_scores_map([row["id"]]).get(row["id"], {})
        measurement = self._latest_measurement(row["id"])
        data["measured"] = None if not measurement else {
            "tris": int(measurement["tris"]) if measurement["tris"] else None,
            "materials": measurement["materials"], "meshes": measurement["meshes"],
            "engine": measurement["engine"], "measured_at": measurement["measured_at"],
            "project": measurement["project"],
            "catalogue_tris": row["tri_count"],
            "drift": None if not (measurement["tris"] and row["tri_count"]) else
                     round(int(measurement["tris"]) / row["tri_count"], 3),
        }
        return data

    def license_resource(self, ref):
        row = self._resolve(ref)
        license_row = self._one("SELECT * FROM license WHERE id = ?", (row["license_id"],))
        if license_row is None:
            raise RpcError(RESOURCE_NOT_FOUND, "asset %s references an unknown licence" % row["id"])
        return {
            "asset": {"id": row["id"], "name": row["name"]},
            "license": {
                "id": license_row["id"], "name": license_row["name"], "url": license_row["url"],
                "commercial_ok": bool(license_row["commercial_ok"]),
                "redistribution_ok": bool(license_row["redistribution_ok"]),
                "attribution_required": bool(license_row["attribution_required"]),
                "evidence_sha256": license_row["evidence_sha256"],
                "checked_at": license_row["checked_at"],
                "status": row["license_status"],
            },
            "shipping_rules": {
                "commercial_game": "allowed" if license_row["commercial_ok"] else "not allowed",
                "asset_pack_resale": "allowed (CC0)" if license_row["redistribution_ok"]
                else "forbidden: Royalty Free does not allow resale of the asset in the same form",
                "extractable_in_build": "keep the cooked build from exposing the raw asset "
                                        "(Blendkit licensing FAQ)",
                "trademark": "the licence grants no trademark rights; branded vehicles are "
                             "geometry only (CC0 deed leaves patent and trademark rights untouched)",
            },
            "edges": [{"rel": r["rel"], "to": r["dst_id"]} for r in self._rows(
                "SELECT rel, dst_id FROM edge WHERE src_id = ? "
                "AND rel IN ('FROM_SOURCE','HAS_LICENSE')", (row["id"],))],
        }

    def provenance_resource(self, ref):
        row = self._resolve(ref)
        src = self._one("SELECT * FROM asset_source WHERE id = ?", (row["current_source_id"],)) \
            if row["current_source_id"] else None
        versions = self._rows(
            "SELECT record_hash, fetched_at FROM asset_version WHERE asset_id = ? "
            "ORDER BY fetched_at DESC LIMIT 5", (row["id"],))
        record = self._one("SELECT record_hash FROM asset WHERE id = ?", (row["id"],))
        return {
            "asset": {"id": row["id"], "name": row["name"]},
            "source": None if src is None else {
                "id": src["id"], "kind": src["kind"], "native_id": src["native_id"],
                "page_url": src["page_url"], "api_endpoint": src["api_endpoint"],
                "fetched_at": src["fetched_at"], "snapshot_sha256": src["snapshot_sha256"],
                "parser_version": src["parser_version"],
            },
            "record_hash": (record or {})["record_hash"] if record else None,
            "versions": [dict(v) for v in versions],
            "note": "re-ingest is idempotent: a row is rewritten only when its record_hash changes",
        }

    def usecase_resource(self, slug):
        if not isinstance(slug, str) or not slug.strip():
            raise RpcError(RESOURCE_NOT_FOUND, "empty use case URI")
        name = slug.strip().replace("use_case:", "")
        use = self._one("SELECT * FROM use_case WHERE id = ? OR name = ?",
                        ("use_case:" + name, name))
        if not use:
            raise RpcError(RESOURCE_NOT_FOUND, "unknown use case: %s" % name[:80])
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
                         "score": json.loads(m["props_json"] or "{}").get("score")}
                        for m in members],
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
                         "avg(tri_count) AS mean FROM asset WHERE tri_count IS NOT NULL AND tri_count > 0")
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
            "node_types": node_types, "edge_types": rels,
            "node_definition": "node(id, type, label); every typed table owns one node row",
            "edge_definition": "edge(src_id, rel, dst_id, props_json), PK on the first three",
            "families": handoff.families(), "engines": list(ENGINES),
            "verdict_rank": VERDICT_RANK,
            "invariants": ["v_invariant_missing_license", "v_invariant_unknown_license",
                           "v_invariant_empty_usecase", "foreign_key_violations"],
        }
