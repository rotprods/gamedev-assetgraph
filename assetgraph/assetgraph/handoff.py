"""Engine handoff: what to do with an asset once you have chosen it.

Curated from the design (see docs/asset-graph.md, "Engine handoff") and from the
engine manuals it cites. Kept as data in code, not in the catalogue, because it is
knowledge about families and engines rather than a measurement of one asset.

Invariant enforced by the test suite: every family present in catalog.sqlite has
an entry here.
"""

FAMILIES = {
    "vehicle-hero": {
        "formats": {"unity": "fbx", "godot": "gltf", "unreal": "fbx"},
        "tris": {"lod0": [150000, 300000], "lod1": [50000, 80000], "lod2": [15000, 25000], "lod3": [3000, 8000]},
        "collision": "convex hull per body panel; wheels as separate nodes with their own colliders",
        "textures": "4k body, 1k interior",
        "nanite": "static shell only; never on wheels, doors or glass",
        "export": ["apply modifiers", "apply transforms", "triangulate",
                   "model forward on -Y in Blender", "FBX -Z Forward / Y Up for UE and Unity",
                   "Bake Axis Conversion on the Unity importer"],
    },
    "vehicle-industrial": {
        "formats": {"unity": "fbx", "godot": "gltf", "unreal": "fbx"},
        "tris": {"lod0": [80000, 200000]},
        "collision": "box per moving part, `-convcol` on Godot",
        "textures": "2k",
        "nanite": "ok while opaque",
        "export": ["apply modifiers", "triangulate", "split hydraulics into separate nodes"],
    },
    "vehicle-two-wheel": {
        "formats": {"unity": "fbx", "godot": "gltf", "unreal": "fbx"},
        "tris": {"lod0": [60000, 150000]},
        "collision": "capsule body + two wheel colliders",
        "textures": "2k",
        "nanite": "off (thin geometry, wheels animate)",
        "export": ["apply modifiers", "triangulate", "rig wheel pivots before export"],
    },
    "vehicle-part": {
        "formats": {"unity": "fbx", "godot": "gltf", "unreal": "fbx"},
        "tris": {"lod0": [3000, 20000]},
        "collision": "none, it is a socket swap",
        "textures": "2k",
        "nanite": "off",
        "export": ["origin at the mounting point", "apply transforms", "triangulate"],
    },
    "weapon-firearm": {
        "formats": {"unity": "fbx", "godot": "gltf", "unreal": "fbx"},
        "tris": {"viewmodel": [8000, 25000], "world": [3000, 8000]},
        "collision": "single box, `-convcol` on Godot",
        "textures": "2k",
        "nanite": "off: small parts and translucent sights fall back to the default material",
        "export": ["pivot at the grip", "barrel along the forward axis", "triangulate", "no unapplied booleans"],
    },
    "weapon-melee": {
        "formats": {"unity": "fbx", "godot": "gltf", "unreal": "fbx"},
        "tris": {"viewmodel": [4000, 15000]},
        "collision": "box or capsule, `-convcol`",
        "textures": "2k",
        "nanite": "off",
        "export": ["hand socket empty at the grip", "triangulate"],
    },
    "military-prop": {
        "formats": {"unity": "fbx", "godot": "gltf", "unreal": "fbx"},
        "tris": {"prop": [3000, 60000]},
        "collision": "box per module, `-colonly` mesh for the hull",
        "textures": "2k trimsheet",
        "nanite": "ok for hulls and vehicles while opaque",
        "export": ["apply modifiers", "triangulate", "separate destructible parts"],
    },
    "character-rig": {
        "formats": {"unity": "fbx", "godot": "gltf", "unreal": "fbx"},
        "tris": {"hero": [40000, 80000], "crowd": [10000, 20000]},
        "collision": "capsule, never a mesh collider",
        "textures": "2k",
        "nanite": "skeletal meshes use animation LODs, not Nanite",
        "export": ["deform bones only", "rest/T-pose at export", "bake Rigify control rig to deform keys",
                   "glTF keeps shape keys as morph targets"],
    },
    "environment-modular": {
        "formats": {"unity": "fbx", "godot": "gltf", "unreal": "fbx"},
        "tris": {"per_module": [500, 5000]},
        "collision": "separate `-colonly` mesh, grid snap 1/2/4 m",
        "textures": "2k trimsheet shared across the kit",
        "nanite": "on for dense merged kits",
        "export": ["apply modifiers", "triangulate", "module origin at the grid pivot"],
    },
    "environment-scene": {
        "formats": {"unity": "fbx", "godot": "gltf", "unreal": "fbx"},
        "tris": {"whole_scene": [200000, 1000000]},
        "collision": "`-colonly` on walkable surfaces only",
        "textures": "2k, baked GI preferred",
        "nanite": "on for shells, off for anything translucent",
        "export": ["re-light in the engine, do not import the Blender lights",
                   "strip cameras", "triangulate", "apply modifiers"],
    },
    "interior-scene": {
        "formats": {"unity": "fbx", "godot": "gltf", "unreal": "fbx"},
        "tris": {"whole_scene": [200000, 600000]},
        "collision": "`-colonly` walls and floors",
        "textures": "2k",
        "nanite": "off where glass or curtains are translucent",
        "export": ["re-light in the engine", "triangulate", "keep props as separate nodes"],
    },
    "interior-prop": {
        "formats": {"unity": "fbx", "godot": "gltf", "unreal": "fbx"},
        "tris": {"prop": [500, 8000]},
        "collision": "simple box, `-convcol`",
        "textures": "2k",
        "nanite": "off (small triangles, no win)",
        "export": ["origin at the base", "triangulate"],
    },
    "nature-foliage": {
        "formats": {"unity": "fbx", "godot": "gltf", "unreal": "fbx"},
        "tris": {"foliage": [100, 2000], "rock": [1000, 8000]},
        "collision": "none for foliage, convex for rocks",
        "textures": "1k atlas, two-sided alpha",
        "nanite": "static rocks only",
        "export": ["pivot at the root", "vertex-colour the wind instead of exporting node trees",
                   "apply modifiers", "triangulate"],
    },
    "road-track": {
        "formats": {"unity": "fbx", "godot": "gltf", "unreal": "fbx"},
        "tris": {"per_segment": [1000, 4000]},
        "collision": "driving surface only",
        "textures": "tileable 2k along the segment",
        "nanite": "static only, never on spline-deformed meshes",
        "export": ["author the module straight along the forward axis", "tileable UVs",
                   "50-100 m segments", "triangulate"],
    },
    "hdri-sky": {
        "formats": {"unity": "hdr/exr", "godot": "hdr/exr", "unreal": "hdr/exr"},
        "tris": {"none": [0, 0]},
        "collision": "none",
        "textures": "2k-8k equirect; 32-bit for lighting, 8-bit as a backdrop",
        "nanite": "not applicable",
        "export": ["never through FBX or glTF", "import as cubemap / Sky / HDRIBackdrop"],
    },
    "material-pbr": {
        "formats": {"unity": "blend/glb", "godot": "glb/blend", "unreal": "blend"},
        "tris": {"none": [0, 0]},
        "collision": "not applicable",
        "textures": "1k-2k tileable, ORM packed",
        "nanite": "translucent materials cannot use Nanite",
        "export": ["append the material, do not import geometry",
                   "procedural node trees must be re-authored as engine shaders"],
    },
    "vfx-fx": {
        "formats": {"unity": "baked_quads", "godot": "gpuparticles3d", "unreal": "niagara"},
        "tris": {"per_instance": [0, 4]},
        "collision": "none",
        "textures": "1k-2k sprite atlas",
        "nanite": "off, additive or translucent",
        "export": ["never export an unapplied Geometry Nodes tree",
                   "bake to textured quads or vertex animation", "rebuild in the engine FX system"],
    },
    "prop-generic": {
        "formats": {"unity": "fbx", "godot": "gltf", "unreal": "fbx"},
        "tris": {"prop": [500, 10000]},
        "collision": "simple box",
        "textures": "2k",
        "nanite": "off",
        "export": ["apply modifiers", "triangulate", "origin at the base"],
    },
}

# Families whose surfaces are usually translucent: Nanite cannot render them.
TRANSLUCENT_FAMILIES = {"material-pbr", "vfx-fx", "hdri-sky"}


def for_family(family):
    return FAMILIES.get(family)


def families():
    return sorted(FAMILIES)
