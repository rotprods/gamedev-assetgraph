#!/usr/bin/env python3
"""Static contract check for the Unity toolset.

The C# cannot be compiled outside Unity, so what *can* be verified is verified here:

1. the generated catalogue and settings are up to date with catalog.sqlite;
2. the generated data has the right shape (114 unique entries, nulls where the
   source has no measurement);
3. the settings literals in C# equal the tested Python table;
4. the tool surface (ids, attributes, descriptions) equals the intended one and
   does not collide with the stdio server's tool ids;
5. the C# gate uses the same verdict vocabulary and precedence as the Python gate;
6. the package manifest and asmdefs follow the Unity-MCP extension conventions.

Exit code 0 means "the surface is what we designed"; it does not mean "it compiled".
"""
import json
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)
sys.path.insert(0, HERE)

PKG = os.path.join(ROOT, "unity", "Packages", "com.ivanmurzak.unity.mcp.assetgraph")
GENERATED = os.path.join(PKG, "Runtime", "Generated")
EDITOR = os.path.join(PKG, "Editor", "Scripts")

EXPECTED_TOOLS = ["assetgraph-candidates", "assetgraph-plan-import",
                  "assetgraph-import", "assetgraph-verify-budget"]
SERVER_TOOLS = {"assetgraph-search", "assetgraph-fits-usecase", "assetgraph-neighbors",
                "assetgraph-similar", "assetgraph-check-constraints", "assetgraph-status"}
VERDICTS = {"pass", "warn", "unmeasured", "block", "incomplete"}

FIELD_TO_SETTING = {
    "ScaleFactor": "scale_factor", "ConvertUnits": "convert_units",
    "BakeAxisConversion": "bake_axis_conversion", "ImportCameras": "import_cameras",
    "ImportLights": "import_lights", "ImportBlendShapes": "import_blend_shapes",
    "MaterialImportMode": "material_import_mode", "MeshCompression": "mesh_compression",
    "AddCollider": "add_collider", "AnimationType": "animation_type",
    "OptimizeGameObjects": "optimize_game_objects", "IsReadable": "is_readable",
}


def read(path):
    with open(path, encoding="utf-8") as fh:
        return fh.read()


def parse_literal(text):
    text = text.strip().rstrip(",").strip()
    if text in ("true", "false"):
        return text == "true"
    if text.startswith('"') and text.endswith('"'):
        return text[1:-1]
    text = text.rstrip("f")
    try:
        return float(text) if "." in text else int(text)
    except ValueError:
        return text


def check_generated(failures):
    from export_unity_catalog import build_files
    files = build_files(os.path.join(ROOT, "data", "catalog.sqlite"))
    if not os.path.isdir(GENERATED):
        failures.append("no generated folder at %s" % GENERATED)
        return files
    for name, content in files.items():
        path = os.path.join(GENERATED, name)
        if not os.path.exists(path):
            failures.append("%s is missing (run tools/export_unity_catalog.py)" % name)
        elif read(path) != content:
            failures.append("%s is stale (run tools/export_unity_catalog.py)" % name)
    return files


def check_catalogue(failures):
    text = read(os.path.join(GENERATED, "AssetGraphCatalog.g.cs"))
    count = int(re.search(r"public const int Count = (\d+);", text).group(1))
    entries = text.count("new Entry {")
    ids = re.findall(r'Id = "(asset:[^"]+)"', text)
    if count != 114 or entries != 114 or len(set(ids)) != 114:
        failures.append("catalogue shape: Count=%d entries=%d uniqueIds=%d (expected 114/114/114)"
                        % (count, entries, len(set(ids))))
    nulls = len(re.findall(r"TriCount = null", text))
    if nulls != 25:
        failures.append("catalogue: %d entries without a face count, expected 25" % nulls)
    if 'Access = "free"' not in text:
        failures.append("catalogue: entries lost their access field")
    use_cases = len(re.findall(r"new UseCase \{", text))
    if use_cases != 11:
        failures.append("catalogue: %d use cases, expected 11" % use_cases)


def check_settings(failures):
    from assetgraph.engine import unity as engine
    text = read(os.path.join(GENERATED, "AssetGraphSettings.g.cs"))
    base_block = text[text.index("public static ImportSettings Base()"):text.index("public static ImportSettings ForFamily")]
    parsed = {}
    for field, value in re.findall(r"(\w+) = ([^,\n]+),", base_block):
        if field in FIELD_TO_SETTING:
            parsed[FIELD_TO_SETTING[field]] = parse_literal(value)
    for key, expected in engine.BASE_SETTINGS.items():
        if key not in parsed:
            failures.append("settings: %s missing from the C# base table" % key)
        elif parsed[key] != expected:
            failures.append("settings: %s is %r in C#, %r in Python" % (key, parsed[key], expected))

    for family, overrides in engine.FAMILY_SETTINGS.items():
        block = re.search(r'case "%s":\n(.*?)return settings;' % re.escape(family), text, re.S)
        if not block:
            failures.append("settings: no C# case for family %s" % family)
            continue
        found = {FIELD_TO_SETTING[f]: parse_literal(v)
                 for f, v in re.findall(r"settings\.(\w+) = ([^;]+);", block.group(1))}
        for key, expected in overrides.items():
            if found.get(key) != expected:
                failures.append("settings: family %s overrides %s=%r in C#, %r in Python"
                                % (family, key, found.get(key), expected))


def check_tools(failures):
    consts = dict(re.findall(r'public const string (\w+) = "([^"]+)";',
                             read(os.path.join(EDITOR, "Tool_AssetGraph.cs"))))
    declared, missing_description = [], []
    for path in sorted(os.listdir(EDITOR)):
        if not path.startswith("Tool_AssetGraph") or not path.endswith(".cs"):
            continue
        text = read(os.path.join(EDITOR, path))
        if "[AiToolType]" not in text and path == "Tool_AssetGraph.cs":
            failures.append("Tool_AssetGraph.cs has no [AiToolType]")
        for argument in re.findall(r"\[AiTool\((\w+|\"[^\"]+\")", text):
            tool_id = argument.strip('"') if argument.startswith('"') else consts.get(argument)
            if not tool_id:
                failures.append("%s: [AiTool(%s)] cannot be resolved to an id" % (path, argument))
                continue
            declared.append(tool_id)
            start = text.index(argument)
            method = text.index("public Task<", start)
            attributes = text[start:method]
            if "[Description(" not in attributes:
                missing_description.append(tool_id)
            if 'Title = "' not in text:
                failures.append("%s: [AiTool] has no Title" % path)

    if sorted(declared) != sorted(EXPECTED_TOOLS):
        failures.append("tool ids are %s, expected %s" % (sorted(declared), sorted(EXPECTED_TOOLS)))
    if missing_description:
        failures.append("tools without a description: %s" % missing_description)
    collisions = SERVER_TOOLS & set(declared)
    if collisions:
        failures.append("tool ids collide with the stdio server: %s" % sorted(collisions))
    for tool_id in declared:
        if not re.fullmatch(r"assetgraph-[a-z0-9]+(-[a-z0-9]+)*", tool_id):
            failures.append("tool id is not kebab-case: %s" % tool_id)


def check_gate_vocabulary(failures):
    text = read(os.path.join(EDITOR, "AssetGraphGate.cs"))
    for verdict in VERDICTS:
        if 'public const string %s' % verdict.capitalize() not in text:
            failures.append("gate: no constant for verdict %s" % verdict)
    order = re.search(r"\{ Pass, 0 \}, \{ Warn, 1 \}, \{ Unmeasured, 2 \}, \{ Block, 3 \}", text)
    if not order:
        failures.append("gate: precedence table is not pass<warn<unmeasured<block")
    if "verdict = ranked == Block" not in text:
        failures.append("gate: a blocker can hide behind an absent check")


def check_package(failures):
    manifest = json.loads(read(os.path.join(PKG, "package.json")))
    if manifest.get("name") != "com.ivanmurzak.unity.mcp.assetgraph":
        failures.append("package.json name is %r" % manifest.get("name"))
    deps = manifest.get("dependencies", {})
    if "com.ivanmurzak.unity.mcp" not in deps:
        failures.append("package.json does not depend on the MCP core")
    extra = sorted(set(deps) - {"com.ivanmurzak.unity.mcp"})
    if extra:
        failures.append("package.json gained dependencies: %s" % extra)
    if manifest.get("unity") != "6000.0":
        failures.append("package.json unity is %r" % manifest.get("unity"))

    editor_asmdef = json.loads(read(os.path.join(
        EDITOR, "com.IvanMurzak.Unity.MCP.AssetGraph.Editor.asmdef")))
    if "com.IvanMurzak.Unity.MCP.Editor" not in editor_asmdef.get("references", []):
        failures.append("editor asmdef does not reference the MCP core")
    if "com.IvanMurzak.Unity.MCP.AssetGraph.Runtime" not in editor_asmdef.get("references", []):
        failures.append("editor asmdef does not reference its own runtime")
    for define in ("UNITY_MCP_READY", "!UNITY_MCP_EXCLUDE_FROM_COMPILATION", "UNITY_MCP_CORE_MATCH"):
        if define not in editor_asmdef.get("defineConstraints", []):
            failures.append("editor asmdef is missing the define %s" % define)
    if editor_asmdef.get("includePlatforms") != ["Editor"]:
        failures.append("editor asmdef must be Editor-only")


def check_tests(failures):
    tests = os.path.join(PKG, "Tests", "Editor")
    files = [f for f in os.listdir(tests) if f.endswith(".cs")] if os.path.isdir(tests) else []
    if not files:
        failures.append("no EditMode tests")
        return
    text = "".join(read(os.path.join(tests, f)) for f in files)
    for needle in ("AssetGraphGate.Evaluate", "AssetGraphGate.Plan", "AssetGraphGate.Verify",
                   "needs-download", "asset_pack"):
        if needle not in text:
            failures.append("tests do not cover %s" % needle)


def check_measurement_contract(failures):
    """The C# record and the Python ingest must agree on the wire format."""
    record = read(os.path.join(EDITOR, "AssetGraphMeasurementRecord.cs"))
    ingest = read(os.path.join(HERE, "record_measurements.py"))
    for key in ("asset_id", "engine", "tris", "measured_at"):
        if '"\\"%s\\":"' % key not in record and '"\"%s\":"' % key not in record:
            failures.append("measurement record does not emit the key %r" % key)
        if key not in ingest:
            failures.append("the Python ingest does not read %r" % key)
    if "IsRecordable" not in record:
        failures.append("measurement record has no IsRecordable guard")
    gateway = read(os.path.join(EDITOR, "IAssetGraphGateway.cs"))
    if "Record(" not in gateway:
        failures.append("the gateway has no Record method")
    unity = read(os.path.join(EDITOR, "UnityAssetGraphGateway.cs"))
    if "Library/AssetGraph/measurements.jsonl" not in unity:
        failures.append("the unity gateway does not append to Library/AssetGraph/measurements.jsonl")
    tool = read(os.path.join(EDITOR, "Tool_AssetGraph.VerifyBudget.cs"))
    if "Gateway.Record" not in tool:
        failures.append("verify-budget never calls Gateway.Record")
    if "nothing recorded" not in tool:
        failures.append("verify-budget does not explain why it recorded nothing")


def main(argv=None):
    import argparse
    global PKG, GENERATED, EDITOR
    ap = argparse.ArgumentParser(description="Static contract check for the Unity toolset.")
    ap.add_argument("--pkg", default=PKG, help="package folder (default: the one in this repo)")
    args = ap.parse_args(argv)
    PKG = os.path.abspath(args.pkg)
    GENERATED = os.path.join(PKG, "Runtime", "Generated")
    EDITOR = os.path.join(PKG, "Editor", "Scripts")
    failures = []
    check_generated(failures)
    check_catalogue(failures)
    check_settings(failures)
    check_tools(failures)
    check_gate_vocabulary(failures)
    check_package(failures)
    check_tests(failures)
    check_measurement_contract(failures)

    report = {"checks": 8, "failures": failures,
              "note": "static surface check only: the C# is not compiled here"}
    print(json.dumps(report, indent=2))
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
