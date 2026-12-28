"""Unity import flow: plan an import, then verify the result against the budget.

Three jobs, matching the three in-editor tools:

- `settings_for(family, formats)` → the ModelImporter settings a family needs.
- `plan_import(...)` → what to import, where, with which settings, and whether the
  licence/format/budget gate lets it happen at all.
- `verify_budget(...)` → the numbers measured after import, judged against the
  budget, plus whether the catalogue's own face count is now stale.

No file system, no editor, no network: pure functions over the catalogue, so the C#
gateway that talks to Unity can stay thin and this stays testable.
"""
from ..protocol import RpcError, INVALID_PARAMS

# The exact values the C# side must also use (checked by tools/unity_contract_check.py).
BASE_SETTINGS = {
    "scale_factor": 1.0,
    "convert_units": True,
    "bake_axis_conversion": True,
    "import_cameras": False,
    "import_lights": False,
    "import_blend_shapes": True,
    "material_import_mode": "ImportViaMaterialDescription",
    "mesh_compression": "Off",
    "add_collider": False,
    "animation_type": "Generic",
    "optimize_game_objects": True,
    "is_readable": False,
}

# Per-family overrides, kept small on purpose: only what actually differs.
FAMILY_SETTINGS = {
    "character-rig": {"animation_type": "Humanoid", "import_blend_shapes": True},
    "weapon-firearm": {"add_collider": True, "is_readable": True},
    "weapon-melee": {"add_collider": True},
    "military-prop": {"add_collider": True},
    "vehicle-hero": {"add_collider": False, "is_readable": True},
    "environment-modular": {"mesh_compression": "Medium"},
    "environment-scene": {"mesh_compression": "Medium", "is_readable": True},
    "interior-scene": {"mesh_compression": "Medium"},
    "nature-foliage": {"material_import_mode": "Standard", "is_readable": True},
    "hdri-sky": {"import_cameras": False, "import_lights": False},
    "material-pbr": {"material_import_mode": "Standard"},
    "vfx-fx": {"is_readable": True},
}

SOURCE_FORMAT = {
    "model": ("gltf", "fbx"),      # glTF if published, otherwise FBX exported from the .blend
    "scene": ("gltf", "fbx"),
    "material": ("glb", "blend"),
    "hdr": ("hdr", "exr"),
    "nodegroup": ("none", "none"),  # never transported: rebuilt in the engine
}

MAX_FOLDER_DEPTH = 4


def settings_for(family, formats=None):
    """ModelImporter settings for one family, with the asset's formats applied."""
    settings = dict(BASE_SETTINGS)
    settings.update(FAMILY_SETTINGS.get(family, {}))
    if family == "hdri-sky":
        settings["material_import_mode"] = "None"
    if formats and not formats.get("gltf") and formats.get("blend"):
        # FBX from Blender: Unity converts nothing itself, so keep the axis bake on.
        settings["bake_axis_conversion"] = True
    return settings


def _safe_folder(folder):
    folder = (folder or "Assets/AssetGraph").strip().replace("\\", "/").strip("/")
    raw_parts = [p for p in folder.split("/") if p not in ("", ".")]
    if any(part == ".." for part in raw_parts):
        raise RpcError(INVALID_PARAMS, "target_folder cannot contain '..'")
    parts = raw_parts
    if not parts or parts[0] != "Assets":
        raise RpcError(INVALID_PARAMS, "target_folder must be under Assets/, e.g. Assets/Art/Proto")
    if len(parts) > MAX_FOLDER_DEPTH:
        raise RpcError(INVALID_PARAMS, "target_folder is deeper than %d levels" % MAX_FOLDER_DEPTH)
    if any(part.startswith(".") for part in parts):
        raise RpcError(INVALID_PARAMS, "target_folder cannot contain hidden segments")
    return "/".join(parts)


def plan_import(catalog, asset_id, target_folder="Assets/AssetGraph", tri_budget=None,
                shipping="game"):
    """Everything the editor needs before it touches the project."""
    asset = catalog.asset_resource(asset_id)
    gate = catalog.check_constraints(asset_id, engine="unity", tri_budget=tri_budget,
                                     shipping=shipping)
    family = asset["family"]
    preferred, fallback = SOURCE_FORMAT.get(asset["type"], ("gltf", "fbx"))
    formats = asset["formats"]

    if asset["type"] == "model" or asset["type"] == "scene":
        source_format = preferred if formats.get("gltf") else (fallback if formats.get("blend") else "none")
    elif asset["type"] == "material":
        source_format = "glb" if formats.get("gltf") else "blend"
    else:
        source_format = preferred

    folder = _safe_folder(target_folder)
    target = "%s/%s/%s" % (folder, family, asset["slug"])
    settings = settings_for(family, formats)
    handoff = asset.get("handoff") or {}

    warnings = []
    if asset["tris"] is None:
        warnings.append("no published face count: measure after import, do not assume it fits")
    if source_format == "blend":
        warnings.append("no glTF in the catalogue: export FBX from the .blend first")
    if asset["type"] == "nodegroup":
        warnings.append("node group: not importable, rebuild the effect in the engine")
    if not asset["license"]["redistribution_ok"]:
        warnings.append("Royalty Free: keep it out of a directly extractable build "
                        "(Blendkit licensing FAQ)")
    if asset["license"]["attribution_required"]:
        warnings.append("attribution required: add the credit to the project's credits file")
    if handoff.get("nanite"):
        warnings.append("Nanite note: %s" % handoff["nanite"])

    steps = [
        {"order": 1, "action": "download-or-cache",
         "detail": "place the %s file for %s in a local cache; the editor never downloads" %
                   (source_format, asset["name"])},
        {"order": 2, "action": "copy-into-project",
         "detail": "copy to %s and let AssetDatabase import" % target},
        {"order": 3, "action": "apply-importer-settings",
         "detail": "ModelImporter: %s" % ", ".join("%s=%s" % (k, settings[k]) for k in
                                                   ("scale_factor", "convert_units",
                                                    "bake_axis_conversion", "import_cameras",
                                                    "material_import_mode"))},
        {"order": 4, "action": "verify-budget",
         "detail": "measure triangles and textures, then compare with the budget"},
    ]

    return {
        "asset": {"id": asset["id"], "slug": asset["slug"], "name": asset["name"],
                  "family": family, "type": asset["type"], "tris": asset["tris"],
                  "license": asset["license"]["id"]},
        "engine": "unity",
        "gate": {"verdict": gate["verdict"], "constraints": gate["constraints"],
                 "note": gate["verdict_note"]},
        "importable": gate["verdict"] != "block",
        "source_format": source_format,
        "target_path": target,
        "settings": settings,
        "steps": steps,
        "warnings": warnings,
        "handoff": {"collision": handoff.get("collision"), "export": handoff.get("export")},
    }


def verify_budget(measured, tri_budget=None, texture_limit=None, catalogue_tris=None):
    """Judge the numbers measured inside the engine.

    `measured` is what the editor reports: {"tris": int|None, "textures": [[w,h],...],
    "materials": int, "meshes": int}. Nothing is invented: a missing number is
    `unmeasured`, never `pass`.
    """
    if not isinstance(measured, dict):
        raise RpcError(INVALID_PARAMS, "measured must be an object")
    results = []

    tris = measured.get("tris")
    if tris is not None and (not isinstance(tris, int) or isinstance(tris, bool) or tris < 0):
        raise RpcError(INVALID_PARAMS, "measured.tris must be a non-negative integer")
    if tri_budget is not None:
        if not isinstance(tri_budget, int) or isinstance(tri_budget, bool) or tri_budget < 1:
            raise RpcError(INVALID_PARAMS, "tri_budget must be a positive integer")
        if tris is None:
            results.append({"metric": "triangles", "status": "unmeasured", "measured": None,
                            "limit": tri_budget, "note": "the importer reported no triangle count"})
        elif tris > tri_budget:
            results.append({"metric": "triangles", "status": "warn", "measured": tris,
                            "limit": tri_budget, "note": "over budget: add a LOD or decimate"})
        else:
            results.append({"metric": "triangles", "status": "pass", "measured": tris,
                            "limit": tri_budget, "note": "fits"})

    textures = measured.get("textures") or []
    biggest = None
    for entry in textures:
        try:
            width, height = int(entry[0]), int(entry[1])
        except (TypeError, ValueError, IndexError):
            raise RpcError(INVALID_PARAMS, "measured.textures must be [[width,height],...]")
        biggest = max(biggest or 0, width, height)
    if texture_limit is not None:
        if not isinstance(texture_limit, int) or isinstance(texture_limit, bool) or texture_limit < 128:
            raise RpcError(INVALID_PARAMS, "texture_limit must be an integer >= 128")
        if biggest is None:
            results.append({"metric": "texture", "status": "unmeasured", "measured": None,
                            "limit": texture_limit, "note": "no textures found on the imported asset"})
        elif biggest > texture_limit:
            results.append({"metric": "texture", "status": "warn", "measured": biggest,
                            "limit": texture_limit, "note": "downscale on import"})
        else:
            results.append({"metric": "texture", "status": "pass", "measured": biggest,
                            "limit": texture_limit, "note": "within budget"})

    rank = {"pass": 0, "warn": 1, "unmeasured": 2, "block": 3}
    if not results:
        verdict = "incomplete"
    else:
        verdict = max((r["status"] for r in results), key=lambda s: rank[s])

    drift = None
    if catalogue_tris and tris:
        ratio = tris / catalogue_tris
        if ratio < 0.85 or ratio > 1.15:
            drift = {"catalogue_tris": catalogue_tris, "measured_tris": tris,
                     "ratio": round(ratio, 3),
                     "note": "the catalogue face count is stale: write the measured value back"}

    return {"verdict": verdict, "metrics": results, "measured": {
        "tris": tris, "largest_texture": biggest,
        "materials": measured.get("materials"), "meshes": measured.get("meshes")},
        "catalogue_drift": drift}
