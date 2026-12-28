# assetgraph — MCP server over the asset knowledge graph

A zero-dependency MCP server (Python 3.9+, standard library only) that answers the
question the engine plugins cannot: **which free 3D asset fits this scene, and how
may I use it?** It serves a local SQLite property graph of 114 verified free
Blender assets with their families, use cases, licences, formats and import
budgets.

It sits beside `gamedev-mcp-server`, not inside it: the host forwards tools to the
engine plugin, and a third-party catalogue is not editor state. The reasoning is in
[`../docs/asset-graph.md`](../docs/asset-graph.md).

```
agent ──MCP──┬── gamedev-mcp-server ──SignalR── Unity / Godot / Unreal plugin   (editor state)
             └── assetgraph-mcp       ──SQL───── data/catalog.sqlite            (assets, licences, budgets)
```

## Run it

```bash
# from this directory
python3 tools/build_catalog.py          # CSV + schema -> data/catalog.sqlite (idempotent)
python3 -m assetgraph --selftest        # protocol smoke test, prints a JSON report
python3 -m assetgraph --catalog data/catalog.sqlite   # MCP server on stdio
```

Register it next to the host in any MCP client:

```json
{
  "mcpServers": {
    "GameDev-MCP": { "command": "gamedev-mcp-server", "args": ["--port=8080", "--client-transport=stdio"] },
    "AssetGraph":  { "command": "python3", "args": ["-m", "assetgraph", "--catalog", "/abs/path/assetgraph/data/catalog.sqlite"] }
  }
}
```

Environment: `ASSETGRAPH_CATALOG` overrides the default catalogue path.

## Surface

| Kind | Name | What it answers |
| --- | --- | --- |
| tool | `assetgraph-search` | ranked search: `query`, `family`, `type`, `max_tris`, `license_ok`, `engine`, `limit` |
| tool | `assetgraph-fits-usecase` | candidates for a use case, with `excluded` and the reason |
| tool | `assetgraph-neighbors` | one or two hops from any node (`rel`, `depth`) |
| tool | `assetgraph-similar` | swap candidates in the same family, with the basis |
| tool | `assetgraph-check-constraints` | poly / format / licence / texture gate: pass, warn, block or unmeasured |
| tool | `assetgraph-status` | counts, invariants, handoff coverage |
| resource | `asset://{slug}` · `/license` · `/provenance` | one asset, its licence, its provenance |
| resource | `usecase://{slug}` · `graph://schema` · `catalog://stats` | one use case, the schema, the statistics |
| prompt | `assetgraph-prototype-racing-level` · `assetgraph-fps-kitbash` · `assetgraph-license-audit` | workflows that pin the order of tool calls |

All six tools are read-only. The server never imports, downloads or edits
anything: it tells the agent which id to use and with which export settings, and
the engine plugin does the import.

### Design decisions worth knowing before you change it

- **`unmeasured` is a real answer.** 25 of the 114 assets publish no face count
  (materials, HDRIs, node groups), and six report `faceCount: 0` for
  Geometry-Nodes models. A zero would pass every budget, so ingestion stores NULL
  and the constraint gate says `unmeasured` instead of `pass`.
- **Exclusions are returned, not swallowed.** `assetgraph-fits-usecase` lists what
  it dropped (over budget, no `gltf_godot` for Godot) so an agent can explain a
  short list.
- **No embeddings.** Retrieval is FTS5 `bm25()` + two graph hops + a constraint
  filter. At 114 assets that beats a vector store on cost and auditability.
- **The CSV is the source of truth.** `data/catalog.sqlite` is generated; a row
  that is not in `data/blendkit-free-catalog.csv` cannot appear in the graph.

## Measurements come back

`assetgraph-verify-budget` in the editor appends a JSON line per measurement to
`Library/AssetGraph/measurements.jsonl`; the graph ingests it:

```bash
python3 tools/record_measurements.py --file measurements.jsonl --dry-run   # validate
python3 tools/record_measurements.py --file measurements.jsonl             # write
```

Each record becomes a `measurement` node plus a `MEASURED_AS` edge (history kept), and
`v_latest_measurement` resolves the newest. From then on the gate answers with the
measured triangle count, quotes the catalogue value only when the two differ by more
than 15%, and the graph page filters by import state.

## Unity toolset (phase 2)

`unity/Packages/com.ivanmurzak.unity.mcp.assetgraph/` is a Unity-MCP extension that takes
the same catalogue inside the editor: `assetgraph-candidates`, `assetgraph-plan-import`,
`assetgraph-import` and `assetgraph-verify-budget`. The catalogue and the
`ModelImporter` settings are generated from `data/catalog.sqlite` into C#, so the tools
answer offline with no database and no dependency; `assetgraph-import` copies a file the
user already downloaded, applies the settings and measures the result.

The Python module `assetgraph/engine/unity.py` is the tested specification of that flow.
The C# has not been compiled here (no Unity, no .NET SDK), so what runs is the contract:

```bash
make unity-data     # sqlite -> Runtime/Generated/*.g.cs
make unity-check    # generated data fresh, settings equal, tool ids and verdicts match
```

That check fails on a stale snapshot, a changed setting, a renamed tool id, or a tool id
that collides with the stdio server's. It does not replace Unity's Test Runner: the
EditMode suite in `Tests/Editor/` is the acceptance gate.

## Tests

```bash
python3 -m unittest discover -s tests      # 43 tests: protocol, tools, resources, prompts, e2e stdio
python3 tools/build_viz.py                 # regenerate viz/graph.html
python3 tools/viz_selftest.py              # 20 checks in headless Chromium against the real page
```

The e2e test spawns the real process, speaks MCP over stdio and asserts that
stdout carries JSON only (MCP stream purity).

## Layout

```
assetgraph/            protocol.py (JSON-RPC over stdio), catalog.py (SQL), tools.py,
                       resources.py, prompts.py, handoff.py (engine data), server.py
tests/                 unittest suite, including the stdio e2e
tools/                 build_catalog.py (CSV+schema -> sqlite), build_viz.py, viz_selftest.py
data/                  blendkit-free-catalog.csv, schema.sql, usecase-taxonomy.json, catalog.sqlite
viz/                   graph.template.html, graph.html (self-contained, offline), screenshots
```

## Refreshing the catalogue

One anonymous request per asset id, because Blendkit has no batch lookup and its
detail endpoint is keyed by version id, not by `asset_base_id`:

```
GET https://www.blendkit.com/api/v1/search/?query=asset_base_id:<id>&page_size=1&dict_parameters=1
```

The refresh script keeps a raw snapshot per row and writes it only when the record
hash changes. Refresh instructions and the licensing rules live in
[`../docs/asset-graph.md`](../docs/asset-graph.md).

## Licence

Apache-2.0. The catalogue data is not ours: every row keeps its Blendkit licence
and a link to its page. See [`../NOTICE`](../NOTICE).
