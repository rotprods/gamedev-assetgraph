# Asset graph

[← README](../README.md) · [Configuration](configuration.md) · [Hosting and authentication](hosting.md) · [Data model](asset-graph-data-model.md)

A companion MCP server that answers one question an engine plugin cannot: **which free 3D asset do I put in this scene, and how may I use it?** It serves a local property graph of third-party assets, their licences, game-dev use cases and import budgets, so an agent inside Unity, Godot or Unreal can search a catalogue instead of guessing file names from memory.

This page is the reference for the catalogue that ships in this repository ([`docs/asset-graph/`](asset-graph/)): 114 verified free Blender assets with their metadata, plus the schema and the use-case taxonomy they are filed under.

## Why this is a companion server and not a tool set here

Every tool, prompt and resource this server exposes comes from the engine plugin over SignalR ([README](../README.md); [AGENTS.md](../AGENTS.md) — "New host code goes here, not engine or server logic"). A third-party catalogue is not editor state: it is data that is identical in all three engines and useful when no editor is open. So it runs as a **second local MCP server** next to `gamedev-mcp-server`, with its own stdio process and its own SQLite file:

```
agent ──MCP──┬── gamedev-mcp-server ──SignalR── Unity / Godot / Unreal plugin   (editor state)
             └── assetgraph-mcp      ──SQL───── catalog.sqlite                  (assets, licences, budgets)
```

Two consequences worth stating plainly:

- `configure --agent <id>` writes **one** URL-only entry pinned to the project ([Configuration](configuration.md#configure-an-ai-agent)). The graph is a second entry in the same client config, written by hand or by your own setup script.
- The engine plugins keep owning anything that touches the editor. The graph never imports a mesh itself: it tells the agent which asset id to fetch and with which export settings, and the plugin performs the import.

## Catalogue in this repository

| File | What it is |
| --- | --- |
| [`blendkit-free-catalog.csv`](asset-graph/blendkit-free-catalog.csv) | 114 assets resolved from Blendkit (formerly BlenderKit) asset_base_ids: name, type, family, use cases, licence, face count, dimensions, available formats, thumbnail, canonical page, per-record snapshot hash |
| [`schema.sql`](asset-graph/schema.sql) | The graph schema: node/edge core, typed tables, provenance tables, FTS5 table, seeds (licences, engines, use cases, constraints, pipeline), integrity views |
| [`usecase-taxonomy.json`](asset-graph/usecase-taxonomy.json) | Family → use cases, and the tri budget and formats of each use case |

The catalogue was resolved on 2026-12-28 through the public Blendkit search API: 114 of 114 ids returned a record, every one `access=free`, 108 `royalty_free` and 6 `cc_zero`, types matching the ids as filed (`model` 89, `scene` 9, `material` 9, `hdr` 6, `nodegroup` 1). 82 of the 114 also ship `gltf_godot`, which is the only format Godot can import without Blender installed.

## MCP surface

Tool ids follow the plugin convention: kebab-case, family prefix, `Title` plus read-only hints. Resources are stable URIs, tools are parameterised queries, prompts are reusable workflows — the same split the specification draws (`modelcontextprotocol.io`, 2025-06-18).

**Resources** — address by id after a search, cheap to cache, never 114 URIs in `resources/list` (parameterised templates only):

| URI | Payload |
| --- | --- |
| `asset://{asset_id}` | name, family, tri count, dimensions, formats, thumbnail, page URL |
| `asset://{asset_id}/license` | licence id, commercial/redistribution flags, evidence hash, checked date |
| `asset://{asset_id}/provenance` | source id, snapshot hash, fetch time, parser version |
| `usecase://{slug}` | goal, tri budget, formats, ranked members |
| `graph://schema` | node and edge types with their properties |
| `catalog://stats` | counts per type, per family, per licence; last refresh |

**Tools** — parameterised, model-controlled, JSON Schema input, compact JSON out (ids not blobs, hard cap ~8 KB):

| Tool | Arguments | Returns |
| --- | --- | --- |
| `assetgraph-search` | `query`, `family?`, `type?`, `max_tris?`, `license_ok?`, `limit?` | ranked `{id, name, family, tris, license, score, why}` |
| `assetgraph-fits-usecase` | `usecase`, `engine?`, `max_tris?`, `limit?` | candidates with `score`, `rank`, `reason` |
| `assetgraph-neighbors` | `node_id`, `rel?`, `depth?` (≤2) | edges with direction and properties |
| `assetgraph-similar` | `asset_id`, `k?` | swap candidates with the basis of similarity |
| `assetgraph-check-constraints` | `asset_id`, `project_id?` | pass/warn/block per constraint with measured vs limit |
| `assetgraph-status` | — | counts, last refresh, per-source errors |

**Prompts** — user-controlled, argument-templated, and they force the order of operations so an agent does not freelance:

- `assetgraph-prototype-racing-level(engine, tri_budget)` — `fits-use-case` → `check-constraints` → import order → budget re-measure.
- `assetgraph-fps-kitbash` — weapons and props: grip pivots, colliders, viewmodel budget.
- `assetgraph-license-audit` — every shipped asset against its redistribution flag, and the trademark caveat for branded vehicles.

## Licences: what the graph refuses to guess

Blendkit publishes two licences, and "free" is not the same as "free to ship":

- **Royalty Free** — commercial use in a game is allowed, reselling the asset itself (or an asset pack, or a level on a marketplace) is not, and the shipped build must not expose the asset in a directly extractable form. Attribution is not required.
- **CC0** — public domain: redistribution and resale are allowed.

So the graph stores `license_id` as an SPDX identifier (`CC0-1.0`, or `LicenseRef-Blendkit-RoyaltyFree` for the non-SPDX licence), the flag pair `commercial_ok` / `redistribution_ok`, the sha256 of the snapshot the flag was read from, and a `checked_at` date. Every asset carries exactly one `HAS_LICENSE` edge; `assetgraph-check-constraints` blocks a redistribution-unsafe asset from being published as a standalone asset pack, and `license_status` other than `verified` is filtered out by `license_ok` queries instead of being assumed safe.

Neither licence grants trademark rights. The branded vehicles in this catalogue (Lamborghini, Ferrari, McLaren, BMW, Audi, Mercedes-AMG, Bugatti, Rolls-Royce, Lexus, Kawasaki) are fine as geometry; shipping their badges, liveries and model names in a marketed game is a separate decision. The agent is instructed to strip or swap liveries for public builds and to treat branded cars as prototype and marketing-preview assets.

## Engine handoff

The graph answers with settings, not only ids. Formats and budgets come from [`usecase-taxonomy.json`](asset-graph/usecase-taxonomy.json):

| Family example | Use case | Formats | Budget |
| --- | --- | --- | --- |
| vehicle-hero (31 assets) | `racing-level-kitbash`, `greybox-level` | FBX (Unity, UE5), glTF (Godot) | LOD0 150–300k tris, 4 LODs, wheels and doors separate |
| weapon-firearm (9) | `fps-prop-pass` | FBX | 8–25k viewmodel, 3–8k world pickup, box collider |
| environment-modular (7) / environment-scene (5) | `environment-dressing` | FBX, glTF, `.blend` | 500–5k tris per module, grid snap, `-colonly` collision mesh |
| hdri-sky (6) | `lighting-pass-hdri` | `.hdr` / `.exr` only | never FBX; 32-bit for lighting, 8-bit as backdrop |
| material-pbr (8) | `material-lookdev` | `.blend`, `.glb` | procedural node trees must be re-authored as engine shaders |
| vfx-fx (6) | `vfx-pass` | baked quads / vertex animation | rebuild in Niagara / VFX Graph / GPUParticles3D |

Export rules the handoff repeats because they cost a day each time they are missed: metric scene scale 1.0, apply modifiers, apply object transforms, triangulate on export, model forward on `-Y` in Blender, `-Z Forward / Y Up` FBX for UE5 and Unity (Unity also wants Bake Axis Conversion), glTF with Y Up for Godot, deform bones only for Rigify rigs, and no Nanite on translucent materials (glass, fire, rain, caustics).

## Refreshing the catalogue

1. Resolve each `asset_base_id` with `GET https://www.blendkit.com/api/v1/search/?query=asset_base_id:<id>&page_size=1&dict_parameters=1` (anonymous, browser User-Agent). The detail endpoint is keyed by version `id`, not by base id, so search is the endpoint that resolves a base id.
2. Keep the raw record, hash it, and write the row only when the hash changed — the refresh is idempotent and the diff lands in `asset_version`.
3. Drop `access=full` records: they are Full-plan assets, not free ones.
4. Run the three integrity views (`v_invariant_missing_license`, `v_invariant_unknown_license`, `v_invariant_empty_usecase`) and fail the refresh on a non-empty result.

Blendkit has no batch lookup: one request per id, roughly 0.3 s each, so the 114 ids refresh in about a minute. `faceCount` is published for models and scenes but not for materials, HDRIs or node groups — the graph keeps those rows with a NULL tri count rather than inventing a number, and `assetgraph-check-constraints` reports "unmeasured" instead of "passes". A published `faceCount` of **zero** counts as unpublished: the source returns 0 for Geometry-Nodes-driven models (Train Tracks, Magic Circle, the ammo chain), and a zero would sail through every triangle budget as a pass. The ingester stores it as NULL, which is why the catalogue has 89 measured assets out of 114.

## Data model

Node types, edge types, provenance, retrieval and the migration path are in [Asset graph data model](asset-graph-data-model.md). The executable definition is [`docs/asset-graph/schema.sql`](asset-graph/schema.sql).

## Related

- Engine plugins: [Unity-MCP](https://github.com/IvanMurzak/Unity-MCP) · [Godot-MCP](https://github.com/IvanMurzak/Godot-MCP) · [Unreal-MCP](https://github.com/IvanMurzak/Unreal-MCP)
- Catalogue source: [blendkit.com](https://www.blendkit.com/) · [licences](https://www.blendkit.com/docs/licenses/) · [licensing FAQ](https://www.blendkit.com/docs/licenses/licensing-faq/)
