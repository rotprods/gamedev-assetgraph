"""The six tools, their MCP input schemas and their handlers.

Ids follow the ecosystem convention: kebab-case with an `assetgraph-` family
prefix, a human Title, and explicit read-only annotations.

`inputSchema` is enforced, not decorative: type, enum, minimum, maximum and
additionalProperties are checked here, because an LLM client sends `"limit": "10"`
and `"license_ok": "false"` routinely and a silent coercion changes the answer.
"""
from .protocol import RpcError, INVALID_PARAMS

READ_ONLY = {"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True,
             "openWorldHint": False}
MAX_STRING_ARG = 400

TOOLS = [
    {
        "name": "assetgraph-search",
        "title": "Search the asset graph",
        "description": (
            "Ranked search over the local catalogue of free game assets. Combines an FTS5 lexical match "
            "with the use-case score, the node degree and a licence preference. Returns ids with a short "
            "`why` (id, name, family, type, tris, license, redistributable, score), never full records: "
            "read `asset://<slug>` for the details."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "maxLength": MAX_STRING_ARG,
                          "description": "free text: car, hangar, hdri, katana (2+ letters per token)"},
                "family": {"type": "string", "maxLength": 64,
                           "description": "e.g. vehicle-hero, weapon-firearm, hdri-sky"},
                "type": {"type": "string",
                         "enum": ["model", "scene", "material", "hdr", "nodegroup"]},
                "max_tris": {"type": "integer", "minimum": 1, "maximum": 100000000,
                             "description": "drop measured assets over this; unmeasured assets stay"},
                "license_ok": {"type": "boolean", "default": False,
                               "description": "true = only assets whose licence allows redistributing "
                                              "the asset itself (CC0)"},
                "engine": {"type": "string", "enum": ["unity", "godot", "unreal"],
                           "description": "restrict to assets the engine can import"},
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
            "Candidates for a use case (racing-level-kitbash, fps-prop-pass, lighting-pass-hdri, ...) with "
            "the score, the basis, the licence and, when an engine is given, the expected format and its "
            "status. Assets over the tri budget or impossible for the engine come back in `excluded` with "
            "the reason, not silently dropped."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "usecase": {"type": "string", "maxLength": 80,
                            "description": "use-case name, e.g. racing-level-kitbash"},
                "engine": {"type": "string", "enum": ["unity", "godot", "unreal"]},
                "max_tris": {"type": "integer", "minimum": 1, "maximum": 100000000},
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
            "One or two hops from any node (asset, use_case, license, engine, category, source) following "
            "the edge table. Answers 'what else must I import', 'which assets share this use case', "
            "'what does this scene contain'. Caps at 200 nodes / 500 edges and says when it truncated."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "node_id": {"type": "string", "maxLength": 120,
                            "description": "asset:<slug>, asset:<slug> bare, use_case:<name>, license:<id>"},
                "rel": {"type": "string", "maxLength": 40,
                        "description": "restrict to one relation, e.g. FITS_USECASE or REQUIRES"},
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
            "Assets in the same family that share use cases or are close in triangle count, with the basis "
            "of each score. Computed on the graph, no embeddings: say so if the user asks how."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "asset_id": {"type": "string", "maxLength": 120},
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
            "Evaluates availability, licence, poly budget, engine format and texture budget for one asset. "
            "Returns pass / warn / unmeasured / block per constraint with measured vs limit, and a verdict "
            "ranked block > unmeasured > warn > pass. `unmeasured` is a real answer (the source publishes "
            "no number); `incomplete` means no engine, tri budget or texture limit was supplied, so there "
            "was nothing to gate."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "asset_id": {"type": "string", "maxLength": 120},
                "engine": {"type": "string", "enum": ["unity", "godot", "unreal"]},
                "tri_budget": {"type": "integer", "minimum": 1, "maximum": 100000000},
                "shipping": {"type": "string", "enum": ["game", "asset_pack"], "default": "game"},
                "texture_limit": {"type": "integer", "minimum": 128, "maximum": 16384},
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
            "Counts per node type, the integrity invariants with the failing rows, foreign-key check, "
            "whether every family has engine handoff data, and the last verification date. Run it first "
            "when an answer looks wrong."
        ),
        "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
        "annotations": dict(READ_ONLY),
    },
]

SPEC = {tool["name"]: tool["inputSchema"] for tool in TOOLS}

_TYPE_CHECKS = {
    "string": lambda v: isinstance(v, str),
    "integer": lambda v: isinstance(v, int) and not isinstance(v, bool),
    "number": lambda v: isinstance(v, (int, float)) and not isinstance(v, bool),
    "boolean": lambda v: isinstance(v, bool),
}


def _validate(name, args):
    if name not in SPEC:
        raise RpcError(INVALID_PARAMS, "unknown tool: %s" % str(name)[:80],
                       {"available": sorted(SPEC)})
    if not isinstance(args, dict):
        raise RpcError(INVALID_PARAMS, "arguments must be an object")

    schema = SPEC[name]
    properties = schema.get("properties", {})
    unknown = sorted(set(args) - set(properties))
    if unknown and schema.get("additionalProperties") is False:
        raise RpcError(INVALID_PARAMS, "unknown argument(s) for %s: %s" % (name, ", ".join(unknown)))
    missing = [key for key in schema.get("required", []) if args.get(key) in (None, "")]
    if missing:
        raise RpcError(INVALID_PARAMS, "missing required argument(s): %s" % ", ".join(missing))

    for key, value in args.items():
        if value is None:
            continue
        rule = properties.get(key, {})
        expected = rule.get("type")
        if expected and not _TYPE_CHECKS[expected](value):
            raise RpcError(INVALID_PARAMS, "%s must be %s" % (key, "an " + expected if expected[0] in "aeiou" else "a " + expected))
        if "enum" in rule and value not in rule["enum"]:
            raise RpcError(INVALID_PARAMS, "%s must be one of %s" % (key, ", ".join(map(str, rule["enum"]))))
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            if "minimum" in rule and value < rule["minimum"]:
                raise RpcError(INVALID_PARAMS, "%s must be >= %s" % (key, rule["minimum"]))
            if "maximum" in rule and value > rule["maximum"]:
                raise RpcError(INVALID_PARAMS, "%s must be <= %s" % (key, rule["maximum"]))
        if isinstance(value, str) and len(value) > rule.get("maxLength", MAX_STRING_ARG):
            raise RpcError(INVALID_PARAMS, "%s is longer than %d characters"
                           % (key, rule.get("maxLength", MAX_STRING_ARG)))


def call(catalog, name, args):
    """Dispatch one tools/call. Returns the tool payload as a dict."""
    _validate(name, args)
    if name == "assetgraph-search":
        return catalog.search(
            query=args.get("query"), family=args.get("family"), type=args.get("type"),
            max_tris=args.get("max_tris"), license_ok=args.get("license_ok", False),
            engine=args.get("engine"), limit=args.get("limit", 10))
    if name == "assetgraph-fits-usecase":
        return catalog.fits_usecase(
            usecase=args.get("usecase"), engine=args.get("engine"),
            max_tris=args.get("max_tris"), limit=args.get("limit", 10))
    if name == "assetgraph-neighbors":
        return catalog.neighbors(node_id=args.get("node_id"), rel=args.get("rel"),
                                 depth=args.get("depth", 1))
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
