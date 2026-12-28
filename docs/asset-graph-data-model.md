# Asset graph data model

[← README](../README.md) · [Asset graph](asset-graph.md) · [Configuration](configuration.md) · [Compatibility](compatibility.md)

The executable definition is [`asset-graph/schema.sql`](asset-graph/schema.sql). This page explains the choices behind it, so a future change is a decision and not a rewrite.

## One file, one process

SQLite in WAL mode holds the whole graph in `catalog.sqlite`: property-graph tables, typed tables and an FTS5 index. Nothing else runs.

| Option | Why not |
| --- | --- |
| Kùzu 0.11 (embedded, Cypher) | single-file like SQLite and a fine fit technically, but the upstream repository is archived: no patch stream for a catalogue that is re-ingested for years. Kept as the documented exit path, see "Migration" below |
| Neo4j Community | a JVM server; Neo4j's own memory guidance puts ~1 GB of OS memory aside before heap and page cache, which is half of a small developer box, and the graph is 114 assets |

The graph is small and the queries are shallow, so the smallest stack that answers them wins. SQLite is a library, not a service: no port, no container, no backup procedure beyond copying one file.

## Generic core, typed detail

`node(id, type, label)` and `edge(src_id, rel, dst_id, props_json)` are the graph. Every typed table owns one node row, so a traversal is one recursive CTE instead of a union of fourteen tables: `MATCH (a:Asset)-[:FITS_USECASE]->(u:UseCase)` becomes `SELECT … FROM edge WHERE rel='FITS_USECASE'`.

**Nodes**: `asset` (the logical asset), `blender_file` (one deliverable file of that asset), `material`, `scene`, `hdri`, `node_group`, `category`, `use_case`, `engine`, `license`, `constraint`, `project`, `pipeline_step`, `asset_source`.

**Edges**

| Edge | Direction, cardinality | Properties |
| --- | --- | --- |
| `HAS_LICENSE` | asset → license, exactly one | — |
| `FITS_USECASE` | asset ↔ use_case, N:M | `score` 0–1, `rank`, `reason`, `verified_by` |
| `EXPORTS_TO` | asset → engine, N:M | `format`, `tested`, `notes` |
| `REQUIRES` | asset → node_group/material/hdri, N:M | `optional` |
| `SIMILAR_TO` | asset ↔ asset, stored once with `src < dst` | `score`, `basis` (tag_jaccard, category, material) |
| `DERIVED_FROM` | asset → asset | `transform` (retopo, kitbash, LOD, recolor) |
| `VIOLATES` | asset/project → constraint, N:M | `measured`, `limit`, `checked_at` — computed, never authored |
| `TAGGED_AS` | asset → category, N:M | `confidence`, `source` |
| `FROM_SOURCE` | asset → asset_source, N:1 | — |
| `CONTAINS` | scene → blender_file | — |
| `TARGETS` | use_case → engine | — |
| `PRECEDES` | pipeline_step → pipeline_step | — |

`VIOLATES` is the only edge the model forbids writing by hand: it is produced by rules over the asset and the project, so a budget claim always has a measurement beside it.

## Provenance and idempotent ingestion

Three stages, each safe to re-run:

1. **Snapshot.** One fetch per source record, kept as `raw/<kind>/<native_id>.json` with its `etag`, `fetched_at` and `snapshot_sha256`, plus the `parser_version` that read it. A field the parser forgets is recoverable from the snapshot; a field the parser invents is not.
2. **Record hash.** `record_hash` = sha256 of the normalised fields (sorted keys, units normalised) and the `asset_source` idempotency key is `sha256(kind + '\x1f' + native_id)` with `native_id` the canonical id, never the raw URL. `INSERT … ON CONFLICT DO UPDATE` only when the hash differs, else the row is untouched and a version row is unnecessary.
3. **Entity resolution.** Same normalised name and type blocks; identical file hash merges; otherwise fuzzy name ≥ 0.90 plus a shared category merges into one asset with several `asset_source` rows and an `asset_alias` per old id, so no id ever stops resolving. Nothing is deleted: `superseded_by` marks a replaced row.

The catalogue in this repository is the first pass over a curated id list: `family_basis` records whether the family came from a category rule, a name override (the source filed "Rural Highway Road Photoscan" under `vehicle`) or a human, and `snapshot_sha256` makes each row auditable against the response it came from.

## Licences are evidence, not a field

`license_id` is an SPDX identifier where one exists (`CC0-1.0`) and a `LicenseRef-` id where none does (`LicenseRef-Blendkit-RoyaltyFree`). Beside it the graph keeps `commercial_ok`, `redistribution_ok`, `attribution_required`, the sha256 of the licence text it read and `checked_at`. Invariants enforced in CI:

- every asset has exactly one licence edge (nobody ships an unlicenced asset by omission);
- `license_status='verified'` for anything a query may return, so `license_ok` filters rather than assumes;
- an empty use case fails the refresh, because it means the family rules stopped matching.

## Retrieval without embeddings

Four steps, in this order, because the cheapest that can answer does:

1. **Lexical.** FTS5 over name, family, tags and use-case text, ordered by `bm25()`; a small `term_expansion` table covers the synonyms a porter tokenizer misses (car → vehicle, coupe, hatchback).
2. **Graph.** Two hops is enough: `asset → FITS_USECASE → use_case ← FITS_USECASE ← asset` answers "what else fits this", `SIMILAR_TO` answers "swap this", `REQUIRES` answers "what else must I import". Depth is capped at two and every level is `LIMIT`ed.
3. **Constraints.** `VIOLATES` rows drop the asset when the project budget, engine format or licence rule is broken.
4. **Rank.** `0.55 × normalised(bm25) + 0.30 × use-case score + 0.10 × degree + 0.05 × licence preference`.

Embeddings earn their place when queries turn aesthetic ("wet asphalt at dusk"), cross-modal (a screenshot → an asset) or when the catalogue passes roughly 5k assets. Even then the vectors are float32 BLOBs in the same SQLite file — 114 × 768 dims is about 0.5 MB — so there is no vector database and no GPU. Adopt on evidence: top-5 precision under ~60% on 30–50 labelled queries.

## Migration

The single `edge` table maps one-to-one onto Cypher, so moving to an embedded graph engine is a re-import, not a redesign. Revisit only if variable-length path queries (`*1..4`) become routine, which at 114 assets and eleven use cases they are not.

## What breaks the model

- **Invented measurements.** A NULL tri count is honest; a budget check on a fabricated number is not. Keep "unmeasured" as a distinct answer in every tool. A zero is the same lie with a number attached: the source reports `faceCount: 0` for Geometry-Nodes models, and a zero passes every budget, so the ingester converts it to NULL.
- **A second source of truth for licences.** The CSV is the reviewable artifact; the graph is generated from it. Editing flags in both is how a release ships the wrong licence.
- **Unsorted `SIMILAR_TO`.** Storing the pair in both directions quietly breaks dedupe; store `src < dst` and refuse the reverse row.
