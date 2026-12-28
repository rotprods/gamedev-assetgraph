"""Family and use-case taxonomy for the catalogue.

One place decides which family an asset belongs to, so ingestion, the database and
the visualisation cannot disagree. `family_basis` records whether the family came
from the source category, from a name override (uploaders misfile assets) or from a
human, and a refresh keeps that judgement visible instead of silent.
"""

FAMILY_USECASES = {
    "vehicle-hero": ["racing-level-kitbash", "greybox-level", "marketing-beauty-shots"],
    "vehicle-industrial": ["environment-dressing", "greybox-level", "marketing-beauty-shots"],
    "vehicle-two-wheel": ["racing-level-kitbash", "greybox-level"],
    "vehicle-part": ["racing-level-kitbash", "vehicle-customisation"],
    "weapon-firearm": ["fps-prop-pass"],
    "weapon-melee": ["fps-prop-pass", "melee-combat-pass"],
    "military-prop": ["fps-prop-pass", "environment-dressing"],
    "character-rig": ["crowd-greybox", "fps-prop-pass"],
    "environment-modular": ["environment-dressing", "greybox-level"],
    "environment-scene": ["environment-dressing", "lighting-pass-hdri", "marketing-beauty-shots"],
    "interior-scene": ["environment-dressing", "lighting-pass-hdri"],
    "interior-prop": ["environment-dressing", "marketing-beauty-shots"],
    "nature-foliage": ["environment-dressing", "greybox-level"],
    "road-track": ["racing-level-kitbash"],
    "hdri-sky": ["lighting-pass-hdri", "marketing-beauty-shots"],
    "material-pbr": ["material-lookdev", "greybox-level"],
    "vfx-fx": ["vfx-pass", "lighting-pass-hdri"],
    "prop-generic": ["environment-dressing"],
}

RULES = {
    "model": {
        "luxury-supercar": "vehicle-hero", "car": "vehicle-hero", "sport": "vehicle-hero",
        "concept": "vehicle-hero", "standard": "vehicle-hero",
        "industrial-vehicle": "vehicle-industrial", "bus": "vehicle-industrial",
        "cargo": "environment-modular", "bicycle": "vehicle-two-wheel",
        "part-vehicle": "vehicle-part", "part-watercraft": "vehicle-part",
        "equipment": "weapon-firearm", "weapon": "weapon-melee",
        "military": "military-prop", "historic-military": "weapon-melee",
        "military-sci-fi": "weapon-firearm", "ground": "military-prop",
        "man": "character-rig", "woman": "character-rig", "full-body": "character-rig",
        "skeleton": "character-rig", "people": "character-rig",
        "architecture": "environment-modular", "landmark": "environment-modular",
        "cityspace": "environment-modular", "exterior": "environment-modular",
        "utility-industrial": "environment-modular", "vehicle": "environment-modular",
        "historic": "environment-modular", "house": "environment-modular",
        "nature_scenes": "environment-scene", "post-apocalyptic": "environment-scene",
        "scenes-public": "environment-scene", "urban": "environment-scene",
        "scenesinterior": "interior-scene", "scenes-private": "interior-scene",
        "desk": "interior-prop", "decoration": "interior-prop", "literature": "interior-prop",
        "drink": "interior-prop", "supplies": "interior-prop", "art": "interior-prop",
        "floor-lamp": "interior-prop", "floor": "interior-prop",
        "nature-grass": "nature-foliage", "nature-outdoor": "nature-foliage",
        "nature-indoor": "nature-foliage", "environment-elements": "nature-foliage",
        "effects-simulations": "vfx-fx", "modifier": "vfx-fx", "smoke-fire": "vfx-fx",
    },
    "scene": {
        "nature_scenes": "environment-scene", "post-apocalyptic": "environment-scene",
        "scenes-public": "environment-scene", "urban": "environment-scene",
        "scenesinterior": "interior-scene", "scenes-private": "interior-scene",
    },
    "material": {"glass": "material-pbr", "plastic": "material-pbr", "wood": "material-pbr",
                 "floor": "material-pbr", "tiles": "material-pbr", "metal": "material-pbr",
                 "liquid": "material-pbr", "fx": "vfx-fx", "human": "material-pbr"},
    "hdr": {"hdr-nature": "hdri-sky", "water-environments": "hdri-sky",
            "futuristic-environments_hdr": "hdri-sky"},
    "nodegroup": {"particle-physics": "vfx-fx"},
}

# An uploader's leaf category loses to what the asset actually is.
NAME_OVERRIDES = [
    ("Rural Highway Road Photoscan", "road-track"),
    ("Train Tracks", "road-track"),
    ("Procedural Road", "road-track"),
    ("Procedural 2 lanes road profile", "road-track"),
    ("Police car apocalypse", "vehicle-hero"),
    ("Medieval Covered Wagon", "vehicle-industrial"),
    ("Mexican Bus Stop", "environment-modular"),
    ("Rocks", "nature-foliage"),
    ("Coiled Manila Rope", "prop-generic"),
    ("Magic Circle", "vfx-fx"),
    ("Pinned-Up Papers", "interior-prop"),
    ("Building", "environment-modular"),
    ("Last Offering", "character-rig"),
    ("Arched hangar", "environment-modular"),
]


def family_of(name, asset_type, category):
    """Return (family, basis) for one source record."""
    lowered = (name or "").lower()
    for fragment, family in NAME_OVERRIDES:
        if fragment.lower() in lowered:
            return family, "override:name"
    family = RULES.get(asset_type, {}).get(category or "")
    if family:
        return family, "rule:category"
    return "environment-modular", "fallback"


def use_cases_for(family):
    return FAMILY_USECASES.get(family, [])
