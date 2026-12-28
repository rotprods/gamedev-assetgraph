"""The six tools, their MCP input schemas and their handlers.

Ids follow the ecosystem convention: kebab-case with an `assetgraph-` family
prefix, a human Title, and explicit read-only annotations.
"""
from .protocol import RpcError, INVALID_PARAMS

READ_ONLY = {"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False}

TOOLS = [
    {
        "name": "assetgraph-search",
        "title": "Search the asset graph",
        "description": (
            "Ranked search over the local catalogue of free game assets. Combines an FTS5 lexical match "
            "with the use-case score, the node degree and a licence preference. Returns ids with a short "
            "`why`, never full records: read `asset://<slug>` for the details."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "free text: car, hangar, hdri, katana"},
                "family": {"type": "string", "description": "e.g. vehicle-hero, weapon-firearm, hdri-sky"},
                "type": {"type": "string", "enum": ["model", "scene", "material", "hdr", "nodegroup", "brush"]},
                "max_tris": {"type": "integer", "minimum": 1,
                             "description": "drop assets whose published face count exceeds this; unmeasured assets stay"},
                "license_ok": {"type": "boolean", "default": False,
                               "description": "true = only assets whose licence allows redistributing the asset itself (CC0)"},
                "engine": {"type": "string", "enum": ["unity", "godot", "unreal"],
                           "description": "restrict to formats the engine can import (godot needs gltf_godot)"},
                "limit": {"type": "integer", "minimum": 1, "maximum": 50, "default": 10},
            },
            "additionalProperties": False,
        },
        "annotations": dict(READ_ONLY),
    },
    {
        "name": "assetgraph-fits-usecase",
        "title": "Assets that fit a game-dev use case",
        "description": (
            "Candidates for a use case (racing-level-kitbash, fps-prop-pass, lighting-pass-hdri, ...) with the "
            "score, the basis, the format for the target engine and the Nanite note. Assets the engine cannot "
            "import or that break the tri budget come back in `excluded` with the reason, not silently dropped."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "usecase": {"type": "string", "description": "use-case name, e.g. racing-level-kitbash"},
                "engine": {"type": "string", "enum": ["unity", "godot", "unreal"]},
                "max_tris": {"type": "integer", "minimum": 1},
                "limit": {"type": "integer", "minimum": 1, "maximum": 50, "default": 10},
            },
            "required": ["usecase"],
            "additionalProperties": False,
        },
        "annotations": dict(READ_ONLY),
    },
    {
        "name": "assetgraph-neighbors",
        "title": "Walk the graph around a node",
        "description": (
            "One or two hops from any node (asset, use_case, license, engine, category) following the edge "
            "table. Use it to answer 'what else must I import', 'which assets share this use case', or "
            "'what does this scene contain'."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "node_id": {"type": "string", "description": "asset:<slug>, use_case:<name>, license:<id>..."},
                "rel": {"type": "string", "description": "restrict to one relation, e.g. FITS_USECASE or REQUIRES"},
                "depth": {"type": "integer", "enum": [1, 2], "default": 1},
            },
            "required": ["node_id"],
            "additionalProperties": False,
        },
        "annotations": dict(READ_ONLY),
    },
    {
        "name": "assetgraph-similar",
        "title": "Swap candidates for an asset",
        "description": (
            "Assets in the same family that share use cases or are close in triangle count, with the basis of "
            "the similarity. Computed on the graph, no embeddings: say so in the answer if the user asks how."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "asset_id": {"type": "string"},
                "k": {"type": "integer", "minimum": 1, "maximum": 20, "default": 5},
            },
            "required": ["asset_id"],
            "additionalProperties": False,
        },
        "annotations": dict(READ_ONLY),
    },
    {
        "name": "assetgraph-check-constraints",
        "title": "Gate an asset before import",
        "description": (
            "Evaluates poly budget, engine format, licence and texture budget for one asset and returns "
            "pass/warn/block/unmeasured per constraint with measured vs limit. `unmeasured` is a real answer: "
            "materials, HDRIs and node groups publish no face count."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "asset_id": {"type": "string"},
                "engine": {"type": "string", "enum": ["unity", "godot", "unreal"]},
                "tri_budget": {"type": "integer", "minimum": 1},
                "shipping": {"type": "string", "enum": ["game", "asset_pack"], "default": "game"},
                "texture_limit": {"type": "integer", "minimum": 128},
            },
            "required": ["asset_id"],
            "additionalProperties": False,
        },
        "annotations": dict(READ_ONLY),
    },
    {
        "name": "assetgraph-status",
        "title": "Catalogue health",
        "description": (
            "Counts per node type, the three integrity invariants, the format coverage and whether every family "
            "in the catalogue has engine handoff data. Run it first when an answer looks wrong."
        ),
        "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
        "annotations": dict(READ_ONLY),
    },
]

REQUIRED = {t["name"]: t["inputSchema"].get("required", []) for t in TOOLS}
ALLOWED = {t["name"]: set(t["inputSchema"]["properties"]) for t in TOOLS}


def _validate(name, args):
    if not isinstance(args, dict):
        raise RpcError(INVALID_PARAMS, "arguments must be an object")
    missing = [r for r in REQUIRED.get(name, []) if args.get(r) in (None, "")]
    if missing:
        raise RpcError(INVALID_PARAMS, "missing required argument(s): %s" % ", ".join(missing))
    unknown = [k for k in args if k not in ALLOWED.get(name, set())]
    if unknown:
        raise RpcError(INVALID_PARAMS, "unknown argument(s) for %s: %s" % (name, ", ".join(sorted(unknown))))


def call(catalog, name, args):
    """Dispatch one tools/call. Returns the tool payload as a dict."""
    _validate(name, args)
    if name == "assetgraph-search":
        return catalog.search(
            query=args.get("query"), family=args.get("family"), type=args.get("type"),
            max_tris=args.get("max_tris"), license_ok=bool(args.get("license_ok")),
            engine=args.get("engine"), limit=args.get("limit", 10))
    if name == "assetgraph-fits-usecase":
        return catalog.fits_usecase(
            usecase=args.get("usecase"), engine=args.get("engine"),
            max_tris=args.get("max_tris"), limit=args.get("limit", 10))
    if name == "assetgraph-neighbors":
        return catalog.neighbors(
            node_id=args.get("node_id"), rel=args.get("rel"), depth=args.get("depth", 1))
    if name == "assetgraph-similar":
        return catalog.similar(asset_id=args.get("asset_id"), k=args.get("k", 5))
    if name == "assetgraph-check-constraints":
        return catalog.check_constraints(
            asset_id=args.get("asset_id"), engine=args.get("engine"),
            tri_budget=args.get("tri_budget"), shipping=args.get("shipping", "game"),
            texture_limit=args.get("texture_limit"))
    if name == "assetgraph-status":
        return catalog.status()
    raise RpcError(INVALID_PARAMS, "unknown tool: %s" % name)
