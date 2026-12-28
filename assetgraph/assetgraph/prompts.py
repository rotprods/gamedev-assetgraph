"""Three reusable prompts. User-controlled: the client chooses them and fills the
arguments; each one pins the order of tool calls so the agent does not improvise.
"""
import json

from . import handoff
from .protocol import RpcError, INVALID_PARAMS

PROMPTS = [
    {
        "name": "assetgraph-prototype-racing-level",
        "title": "Prototype a racing level with free assets",
        "description": (
            "Pick a hero car, road segments and barriers that fit a tri budget, gate them by licence and "
            "engine format, then hand the import settings to the editor plugin."
        ),
        "arguments": [
            {"name": "engine", "description": "unity, godot or unreal", "required": True},
            {"name": "tri_budget", "description": "total triangle budget for the prototype", "required": False},
        ],
    },
    {
        "name": "assetgraph-fps-kitbash",
        "title": "FPS prop pass",
        "description": (
            "Choose weapons and props for a first-person pass with grip pivots, colliders and a viewmodel "
            "budget, and flag anything whose licence forbids redistribution."
        ),
        "arguments": [
            {"name": "engine", "description": "unity, godot or unreal", "required": True},
            {"name": "viewmodel_budget", "description": "triangle budget per viewmodel", "required": False},
        ],
    },
    {
        "name": "assetgraph-license-audit",
        "title": "Licence audit of shipped assets",
        "description": (
            "Walk every asset you intend to ship, read its licence resource and produce the shipping verdict, "
            "including the trademark caveat for branded vehicles."
        ),
        "arguments": [
            {"name": "shipping", "description": "game or asset_pack", "required": False},
            {"name": "asset_ids", "description": "comma-separated slugs; empty = every asset in the catalogue", "required": False},
        ],
    },
]

REQUIRED_ARGS = {
    "assetgraph-prototype-racing-level": ["engine"],
    "assetgraph-fps-kitbash": ["engine"],
    "assetgraph-license-audit": [],
}

_ARG_NAMES = {p["name"]: {a["name"] for a in p["arguments"]} for p in PROMPTS}

_ORDER = (
    "Order of work, do not skip steps and do not invent asset ids:\n"
    "1. assetgraph-fits-usecase (or assetgraph-search) to get candidates with their score and `why`.\n"
    "2. asset://<slug> for the full record of a candidate you are about to use.\n"
    "3. assetgraph-check-constraints for every asset before you import it.\n"
    "4. Report the import settings from `handoff` (formats, collision, nanite, export steps).\n"
    "5. After the import, re-measure triangles and VRAM and state the measured numbers.\n"
)


def _budget(catalog, use_case):
    row = catalog.conn.execute(
        "SELECT tri_budget_min, tri_budget_max, goal FROM use_case WHERE name = ?", (use_case,)).fetchone()
    if row is None:
        return None
    return {"goal": row["goal"], "min": row["tri_budget_min"], "max": row["tri_budget_max"]}


def _handoff_table(families):
    lines = []
    for fam in families:
        entry = handoff.for_family(fam) or {}
        lines.append("- %s: formats %s; tris %s; collision %s; nanite %s" % (
            fam, json.dumps(entry.get("formats", {})), json.dumps(entry.get("tris", {})),
            entry.get("collision", "n/a"), entry.get("nanite", "n/a")))
    return "\n".join(lines)


def get(catalog, name, args):
    if name not in _ARG_NAMES:
        raise RpcError(INVALID_PARAMS, "unknown prompt: %s" % str(name)[:80],
                       {"available": sorted(_ARG_NAMES)})
    if args is None:
        args = {}
    if not isinstance(args, dict):
        raise RpcError(INVALID_PARAMS, "prompt arguments must be an object")
    unknown = sorted(set(args) - _ARG_NAMES[name])
    if unknown:
        raise RpcError(INVALID_PARAMS, "unknown argument(s) for %s: %s" % (name, ", ".join(unknown)))
    missing = [a for a in REQUIRED_ARGS[name] if args.get(a) in (None, "")]
    if missing:
        raise RpcError(INVALID_PARAMS, "missing required argument(s): %s" % ", ".join(missing))

    if name == "assetgraph-prototype-racing-level":
        engine = args.get("engine") or "unity"
        budget = args.get("tri_budget")
        kit = _budget(catalog, "racing-level-kitbash") or {}
        total = budget or kit.get("max") or 3000000
        text = (
            "Build a playable prototype of a racing level in %s from the free catalogue in this graph.\n\n"
            "%s"
            "6. Keep the total under %s triangles: one hero car, 8-16 road or track segments, barriers, "
            "and at most one environment scene as a backdrop.\n\n"
            "Budget reference for racing-level-kitbash: %s\n\n"
            "Family handoff (format per engine, tri ranges, collision, Nanite):\n%s\n\n"
            "Licence: Blendkit Royalty Free allows shipping inside a game and forbids reselling the asset; "
            "CC0 has no restriction. Branded cars are geometry only: strip or swap badges and liveries before "
            "a public build. State the licence of every asset you pick.\n"
            "Return a compact table: asset id, tris, format, collision, licence, and the measured totals "
            "after import."
        ) % (engine, _ORDER, total, json.dumps(kit), _handoff_table(
            ["vehicle-hero", "road-track", "vehicle-part", "environment-scene", "military-prop"]))
        return {"description": "Prototype a racing level in %s" % engine,
                "messages": [{"role": "user", "content": {"type": "text", "text": text}}]}

    if name == "assetgraph-fps-kitbash":
        engine = args.get("engine") or "unity"
        vm = args.get("viewmodel_budget") or 25000
        text = (
            "Do the first-person prop pass in %s with free assets from this graph.\n\n"
            "%s"
            "6. Viewmodels stay under %s triangles; world pickups under 8000. Pivot at the grip, barrel on the "
            "forward axis, one box collider each, no Nanite on sights or lasers.\n\n"
            "Family handoff:\n%s\n\n"
            "Report: asset id, tris, collider type, licence, and anything you rejected with the reason "
            "(`excluded` in the tool answer)."
        ) % (engine, _ORDER, vm, _handoff_table(["weapon-firearm", "weapon-melee", "military-prop"]))
        return {"description": "FPS prop pass in %s" % engine,
                "messages": [{"role": "user", "content": {"type": "text", "text": text}}]}

    shipping = args.get("shipping") or "game"
    ids = args.get("asset_ids") or ""
    scope = ("these assets: %s" % ids) if ids else "every asset in the catalogue (use assetgraph-status for the count)"
    text = (
        "Audit the licences of %s.\n\n"
        "Shipping target: %s.\n\n"
        "Order of work:\n"
        "1. assetgraph-status for the catalogue count and health.\n"
        "2. asset://<slug>/license for every asset in scope.\n"
        "3. assetgraph-check-constraints with the shipping target for each verdict.\n"
        "For each asset read `asset://<slug>/license` and report: licence id, commercial use, resale of the "
        "asset itself, attribution, and the shipping verdict.\n"
        "Rules you must apply, from the Blendkit licence pages:\n"
        "- Royalty Free: commercial use in a game is allowed; reselling the asset, an asset pack or a level "
        "built from it is not; the shipped build must not expose the asset in a directly extractable form; "
        "attribution is not required.\n"
        "- CC0: public domain, redistribution and resale allowed.\n"
        "- Neither licence grants trademark rights: branded vehicles (Lamborghini, Ferrari, McLaren, BMW, "
        "Audi, Mercedes-AMG, Bugatti, Rolls-Royce, Lexus, Kawasaki, Batmobile) are geometry only, so badges, "
        "liveries and model names need a separate decision before a marketed release.\n"
        "4. For every asset that blocks the %s target, run `assetgraph-check-constraints` with "
        "shipping=%s to get the machine verdict (pass/warn/block) and quote it: the resource states the rule, "
        "the tool applies it.\n"
        "Finish with a count per licence, the list of assets that block the %s target, and what you changed "
        "to unblock them."
    ) % (scope, shipping, shipping, shipping, shipping)
    return {"description": "Licence audit for %s" % shipping,
            "messages": [{"role": "user", "content": {"type": "text", "text": text}}]}
