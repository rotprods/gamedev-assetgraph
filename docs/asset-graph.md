# Asset graph

[← README](../README.md) · [Configuration](configuration.md) · [Hosting and authentication](hosting.md) · [Data model](asset-graph-data-model.md)

A companion MCP server that answers one question an engine plugin cannot: **which free 3D asset do I put in this scene, and how may I use it?** It serves a local property graph of third-party assets, their licences, game-dev use cases and import budgets.

This page documents the catalogue that ships in `docs/asset-graph/` and the server that reads it (implementation: `rotprods/gamedev-assetgraph`, directory `assetgraph/`).

## Why this is a companion server, not a tool set here

This repository is a thin host: the tools, prompts and resources *an editor session* exposes come from the engine plugin over SignalR, and `AGENTS.md` says new host code goes in `src/`, not engine or server logic. A third-party asset catalogue is not editor state: it is the same in all three engines and useful when no editor is open. So it lives in a **second local MCP server** with its own stdio process and its own SQLite file, and it defines its own surface locally rather than proxying a plugin:

```
agent ──MCP──┬── gamedev-mcp-server ──SignalR── Unity / Godot / Unreal plugin   (editor state)
             └── assetgraph-mcp       ──SQL───── catalog.sqlite                 (assets, licences, budgets)
```

Two consequences worth stating plainly:

- `configure --agent <id>` writes **one** URL-only entry pinned to the project ([Configuration](configuration.md#configure-an-ai-agent)). The graph is a second entry in the same client config, written by hand or by a setup script.
- The engine plugins keep owning anything that touches the editor. The graph never imports a mesh: it says which asset to fetch and with which export settings, and the plugin performs the import.

## Catalogue in this repository

| File | What it is |
| --- | --- |
| [`blendkit-free-catalog.csv`](asset-graph/blendkit-free-catalog.csv) | 114 assets resolved from Blendkit (formerly BlenderKit) `asset_base_id`s: name, type, family, use cases, licence, face count, dimensions, available formats, page URL, per-row snapshot hash |
| [`schema.sql`](asset-graph/schema.sql) | Executable schema: node/edge core, typed tables, provenance, FTS5, seeds, integrity views, ranked-query template |
| [`usecase-taxonomy.json`](asset-graph/usecase-taxonomy.json) | 18 families → use cases, and the tri budget and formats of each use case |

The catalogue was resolved on 2026-12-28 through the public Blendkit search API. Of the 114 ids in the reviewed list: all 114 returned a record; all 114 are `access=free`; 108 are Blendkit Royalty Free and 6 CC0; types are as filed (89 model, 9 scene, 9 material, 6 hdr, 1 nodegroup); 87 ship glTF and 82 ship `gltf_godot`.

**Measured triangles: 89 of 114.** 25 rows publish no usable face count: 9 materials, 6 HDRIs, 1 node group, 3 models with no value, and 6 models that report `faceCount: 0` (Geometry-Nodes-driven: Train Tracks, Magic Circle, the ammo chain, a road profile, caustics, a garland). A zero is not a measurement — it would pass every triangle budget — so the ingester stores NULL and the gate answers `unmeasured`.

## MCP surface

Tool ids are kebab-case with an `assetgraph-` family prefix, a human Title and read-only annotations, matching the plugin convention (`rql-query`, `screenshot-*`, `assetstore-*`). Resources are stable URIs; tools are parameterised queries; prompts are reusable workflows — the split the specification draws by who controls each primitive.

**Resources** — two listed concretely, four as templates (a client expands them; `resources/list` never returns 114 URIs):

| URI | Payload |
| --- | --- |
| `asset://{slug}` | name, family, tris, dimensions, formats, licence, access, engine handoff, use-case scores |
| `asset://{slug}/license` | licence id and flags, shipping rules, evidence hash and check date |
| `asset://{slug}/provenance` | source id, page, snapshot hash, fetch time, parser version, version log |
| `usecase://{slug}` | goal, tri budget, formats, ranked members |
| `graph://schema` | node and edge types with live counts, family list, verdict ranks, invariants |
| `catalog://stats` | assets per family / licence / type, format coverage, triangle spread, health |

A read answers with the canonical URI, so `asset://BMW-E30-Car-abc/` and `asset://bmw-e30-car-abc` collapse to the same cache key.

**Tools** — six, all read-only, `inputSchema` enforced (`type`, `enum`, `minimum`, `maximum`, `additionalProperties: false`):

| Tool | Arguments (defaults) | Returns |
| --- | --- | --- |
| `assetgraph-search` | `query`, `family`, `type` (model/scene/material/hdr/nodegroup), `max_tris`, `license_ok`, `engine`, `limit` (10, max 50) | ranked `{id, name, family, type, tris, license, redistributable, score, why}` |
| `assetgraph-fits-usecase` | `usecase` (required), `engine`, `max_tris`, `limit` (10) | `{use_case, items[] with score and basis, excluded[] with reason, truncated}` |
| `assetgraph-neighbors` | `node_id` (required), `rel`, `depth` (1, max 2) | `{node, nodes[], edges[], truncated}` capped at 200 nodes / 500 edges |
| `assetgraph-similar` | `asset_id` (required), `k` (5, max 20) | `{asset, items[] with score and basis}` |
| `assetgraph-check-constraints` | `asset_id` (required), `engine`, `tri_budget`, `shipping` (game), `texture_limit` | `{verdict, constraints[] (pass / warn / unmeasured / block), evaluated}` |
| `assetgraph-status` | — | counts, invariants with failing rows, foreign-key check, handoff coverage, last verification |

`license_ok: true` means "the licence allows redistributing the asset itself" (CC0 in this catalogue), not "licence reviewed".

**The gate.** `assetgraph-check-constraints` ranks `block > unmeasured > warn > pass`, and a call that supplies no engine, no tri budget and no texture limit returns `incomplete` — it never returns `pass` having checked nothing. Availability and licence are always evaluated; the poly budget, the engine format and the texture budget are evaluated when you supply them. `unmeasured` is a first-class answer: the source publishes no number, so measure after import instead of assuming.

**Prompts** — three, with real arguments and a pinned order of work (search → full record → gate → import settings → re-measure):

- `assetgraph-prototype-racing-level(engine required, tri_budget optional)` — hero car, road segments, barriers, one backdrop scene.
- `assetgraph-fps-kitbash(engine required, viewmodel_budget optional, 25 000 default)` — viewmodel and world weapon budgets.
- `assetgraph-license-audit(shipping optional, asset_ids optional)` — every asset in scope against its licence resource and the gate.

## Licences: what the graph refuses to guess

Blendkit publishes two licences, and "free" is not the same as "free to ship":

- **Royalty Free** — commercial use in a game is allowed; resale of the asset in the same form is not ("doesn't allow to re-sale of the asset in the same form", [licences](https://www.blendkit.com/docs/licenses/)). The [licensing FAQ](https://www.blendkit.com/docs/licenses/licensing-faq/) answers "Can I sell games made with Blendkit models?" with a condition — the assets "shouldn't be directly extractable in the distribution" — so do not ship the raw `.blend`/`.fbx` sources or an unsealed asset folder. Attribution is not required.
- **CC0** — public domain: redistribution and resale are allowed ([deed](https://creativecommons.org/publicdomain/zero/1.0/)).

So the graph stores `license_id` as an SPDX id (`CC0-1.0`, or `LicenseRef-Blendkit-RoyaltyFree` because SPDX has no id for it), the flags `commercial_ok` / `redistribution_ok` / `attribution_required`, the sha256 of the evidence snapshot and `checked_at`. Every asset carries exactly one `HAS_LICENSE` edge, and an integrity view fails the build if that edge is missing, duplicated or disagrees with the `license_id` column. `license_status` other than `verified` makes the gate answer `unmeasured`, so an unreviewed licence cannot ship as a pass.

Neither licence grants trademark rights — the CC0 deed states that "patent or trademark rights" are untouched. The branded vehicles in this catalogue (Lamborghini, Ferrari, McLaren, BMW, Audi, Mercedes-AMG, Bugatti, Rolls-Royce, Lexus, Kawasaki, Batmobile) are geometry only; shipping badges, liveries and model names in a marketed game is a separate decision the gate cannot make for you.

## Engine handoff

The gate and the prompts answer with settings, not only ids. The per-family data lives in `assetgraph/handoff.py`; the per-use-case budgets and formats live in [`usecase-taxonomy.json`](asset-graph/usecase-taxonomy.json).

| Family example | Use case | Formats per engine (Unity / Godot / Unreal) | Budget |
| --- | --- | --- | --- |
| vehicle-hero (31) | racing-level-kitbash, greybox-level | fbx / gltf / fbx | LOD0 150–300k tris, 4 LODs, wheels and doors separate |
| weapon-firearm (9) | fps-prop-pass | fbx / gltf / fbx | 8–25k viewmodel, 3–8k world pickup, box collider |
| environment-modular (7) | environment-dressing | fbx / gltf / fbx | 500–5k tris per module, grid snap, `-colonly` collision mesh |
| hdri-sky (6) | lighting-pass-hdri | hdr/exr / hdr/exr / hdr/exr | never through FBX or glTF; 32-bit for lighting, 8-bit as backdrop |
| material-pbr (8) | material-lookdev | blend/glb / glb/blend / blend | procedural node trees re-authored as engine shaders |
| vfx-fx (6) | vfx-pass | baked quads / GPUParticles3D / Niagara | never export an unapplied Geometry-Nodes tree |

Export rules the handoff repeats because each one costs a day when missed: metric scene scale 1.0, apply modifiers and transforms, triangulate on export, model forward on `-Y` in Blender, `-Z Forward / Y Up` FBX for UE5 and Unity (Unity also wants Bake Axis Conversion), glTF with Y Up for Godot, deform bones only for Rigify rigs, and no Nanite on translucent materials (glass, fire, rain, caustics).

## Refreshing the catalogue

1. Resolve each `asset_base_id` with `GET https://www.blendkit.com/api/v1/search/?query=asset_base_id:<id>&page_size=1&dict_parameters=1` (anonymous, browser User-Agent). The detail endpoint is keyed by version `id`, not by base id, so search is what resolves a base id.
2. Keep the raw record, hash it, and rewrite a row only when the hash changed — the refresh is idempotent and the diff lands in `asset_version`.
3. Drop `access=full` records: they are Full-plan assets, not free ones.
4. Fail the refresh instead of writing when any id errored: a partial refresh would silently delete rows from the source-of-truth CSV. Rows that cannot be resolved are kept and reported.
5. Run the four integrity views plus `PRAGMA foreign_key_check` and fail on a non-zero result. `tools/build_catalog.py` and the server's test suite do this on every run.

Blendkit has no batch lookup: one request per id at roughly 0.3 s each, so 114 ids take about 40–60 s plus the client's pacing. `faceCount` is not published for materials, HDRIs or node groups, nor for every model — the graph keeps those rows with a NULL tri count rather than inventing a number.

## Closing the loop: measurements come back

The catalogue's face count is a claim published by the source. After an import, the editor can measure the real thing and the graph keeps both.

1. `assetgraph-verify-budget` (Unity) measures the imported asset and appends one JSON line to `Library/AssetGraph/measurements.jsonl` — a measurement with no triangle count is never recorded.
2. `python3 tools/record_measurements.py --file measurements.jsonl` validates the lines and writes a `measurement` node plus a `MEASURED_AS` edge. History is kept; `v_latest_measurement` picks the newest per asset and engine.
3. From then on `assetgraph-check-constraints` answers with the **measured** value and says where it came from ("measured in unity on 2026-12-28T22:00:00Z"), quoting the catalogue figure only when the two differ by more than 15% — at which point the note calls the catalogue value stale.
4. The graph page filters by import state, so `importados (medidos)`, `sin importar`, `sin medición` and `con desfase` are visible before you open an engine.

Schema version 2 adds the measurement view; a version 1 catalogue is refused with a message that says to rebuild it.

## Data model

Node types, edge types, provenance, retrieval and the migration path are in [Asset graph data model](asset-graph-data-model.md). The executable definition is [`docs/asset-graph/schema.sql`](asset-graph/schema.sql).

## Related

- Engine plugins: [Unity-MCP](https://github.com/IvanMurzak/Unity-MCP) · [Godot-MCP](https://github.com/IvanMurzak/Godot-MCP) · [Unreal-MCP](https://github.com/IvanMurzak/Unreal-MCP)
- Catalogue source: [blendkit.com](https://www.blendkit.com/) · [licences](https://www.blendkit.com/docs/licenses/) · [licensing FAQ](https://www.blendkit.com/docs/licenses/licensing-faq/)
