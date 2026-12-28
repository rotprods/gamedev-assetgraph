-- AssetGraph — property-graph catalogue for free game-dev assets.
-- Reference schema for the knowledge graph described in ../asset-graph.md.
-- Engine: SQLite 3.38+ (FTS5). One file, no server, no JVM.
-- $ sqlite3 catalog.sqlite < schema.sql

PRAGMA journal_mode = DELETE;   -- single file, no -wal: the server opens it read-only and immutable
PRAGMA foreign_keys = ON;
PRAGMA synchronous = NORMAL;

-- ---------------------------------------------------------------------------
-- 0. Provenance of the schema itself
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS meta (
  key         TEXT PRIMARY KEY,
  value       TEXT NOT NULL
);

INSERT OR REPLACE INTO meta(key, value) VALUES
  ('schema_version',        '2'),
  ('graph_kind',            'asset-catalog'),
  ('source_of_truth',       'docs/asset-graph/blendkit-free-catalog.csv'),
  ('license_policy',        'SPDX + LicenseRef-*; redistribution_ok gates shipping'),
  ('last_verified_utc',     '2026-12-28');

-- ---------------------------------------------------------------------------
-- 1. Generic graph core
--    One row per node, one row per edge. Every typed table below owns a node row,
--    so traversal never needs a union of 14 tables.
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS node (
  id     TEXT PRIMARY KEY,          -- '<type>:<slug>' e.g. 'asset:lamborghini-revuelto'
  type   TEXT NOT NULL,             -- asset|use_case|engine|license|category|constraint|project|source|pipeline_step
  label  TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS node_type_idx ON node(type);

CREATE TABLE IF NOT EXISTS edge (
  src_id     TEXT NOT NULL REFERENCES node(id) ON DELETE CASCADE,
  rel        TEXT NOT NULL,         -- FITS_USECASE|REQUIRES|EXPORTS_TO|SIMILAR_TO|HAS_LICENSE|...
  dst_id     TEXT NOT NULL REFERENCES node(id) ON DELETE CASCADE,
  props_json TEXT NOT NULL DEFAULT '{}',
  created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ','now')),
  PRIMARY KEY (src_id, rel, dst_id)
);
CREATE INDEX IF NOT EXISTS edge_dst_idx ON edge(rel, dst_id);
CREATE INDEX IF NOT EXISTS edge_dst_only_idx ON edge(dst_id);
CREATE INDEX IF NOT EXISTS edge_src_only_idx ON edge(src_id);

-- ---------------------------------------------------------------------------
-- 2. Source + provenance (idempotent re-ingest)
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS asset_source (
  id                TEXT PRIMARY KEY,        -- 'blendkit:<asset_base_id>'
  kind              TEXT NOT NULL CHECK (kind IN ('blendkit','manual','derived')),
  native_id         TEXT NOT NULL,           -- asset_base_id
  page_url          TEXT NOT NULL,
  api_endpoint      TEXT,
  etag              TEXT,
  fetched_at        TEXT NOT NULL,
  snapshot_sha256   TEXT NOT NULL,           -- sha256 of the normalised API record
  parser_version    INTEGER NOT NULL,
  UNIQUE (kind, native_id)
);

CREATE TABLE IF NOT EXISTS asset_version (
  asset_id     TEXT NOT NULL REFERENCES asset(id) ON DELETE CASCADE,
  record_hash  TEXT NOT NULL,
  fetched_at   TEXT NOT NULL,
  changed_json TEXT,                          -- field-by-field diff vs the previous row
  PRIMARY KEY (asset_id, record_hash)
);

CREATE TABLE IF NOT EXISTS asset_alias (
  alias_id  TEXT PRIMARY KEY,                -- a second source id for the same asset
  asset_id  TEXT NOT NULL REFERENCES asset(id) ON DELETE CASCADE,
  source_id TEXT REFERENCES asset_source(id)
);

-- ---------------------------------------------------------------------------
-- 3. Typed nodes
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS license (
  id                    TEXT PRIMARY KEY,    -- SPDX id or LicenseRef-*
  name                  TEXT NOT NULL,
  url                   TEXT NOT NULL,
  commercial_ok         INTEGER NOT NULL CHECK (commercial_ok IN (0,1)),
  redistribution_ok     INTEGER NOT NULL CHECK (redistribution_ok IN (0,1)),
  attribution_required  INTEGER NOT NULL CHECK (attribution_required IN (0,1)),
  evidence_sha256       TEXT,                -- snapshot of the licence text
  checked_at            TEXT
);

CREATE TABLE IF NOT EXISTS asset (
  id                TEXT PRIMARY KEY,        -- 'asset:<slug>'
  name              TEXT NOT NULL,
  type              TEXT NOT NULL CHECK (type IN ('model','scene','material','hdr','nodegroup','brush')),
  family            TEXT NOT NULL,           -- vehicle-hero, weapon-firearm, hdri-sky, ...
  family_basis      TEXT NOT NULL CHECK (family_basis IN ('rule:category','override:name','human','fallback')),
  summary           TEXT,
  tri_count         INTEGER CHECK (tri_count IS NULL OR tri_count > 0),  -- NULL = not published; 0 is not a measurement
  object_count      INTEGER,
  dim_x             REAL, dim_y REAL, dim_z REAL,   -- metres
  size_bytes        INTEGER,
  texture_max       INTEGER,
  license_id        TEXT NOT NULL REFERENCES license(id),
  license_status    TEXT NOT NULL DEFAULT 'verified' CHECK (license_status IN ('verified','unknown','restricted')),
  access            TEXT NOT NULL DEFAULT 'free' CHECK (access IN ('free','full')),
  has_blend         INTEGER NOT NULL DEFAULT 0 CHECK (has_blend IN (0,1)),
  has_gltf          INTEGER NOT NULL DEFAULT 0 CHECK (has_gltf IN (0,1)),
  has_gltf_godot    INTEGER NOT NULL DEFAULT 0 CHECK (has_gltf_godot IN (0,1)),
  page_url          TEXT NOT NULL,
  thumb_url         TEXT,
  current_source_id TEXT REFERENCES asset_source(id),
  record_hash       TEXT NOT NULL,
  superseded_by     TEXT REFERENCES asset(id),   -- soft delete only
  indexed_at        TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ','now'))
);
CREATE INDEX IF NOT EXISTS asset_family_idx ON asset(family);
CREATE INDEX IF NOT EXISTS asset_type_idx   ON asset(type);
CREATE INDEX IF NOT EXISTS asset_tri_idx    ON asset(tri_count);

CREATE TABLE IF NOT EXISTS blender_file (
  id              TEXT PRIMARY KEY,
  asset_id        TEXT NOT NULL REFERENCES asset(id) ON DELETE CASCADE,
  file_type       TEXT NOT NULL CHECK (file_type IN ('blend','gltf','gltf_godot','fbx','hdr','exr','zip')),
  file_uuid       TEXT,                      -- Blendkit file uuid for /api/v1/downloads/{uuid}/
  path            TEXT,
  size_bytes      INTEGER,
  sha256          TEXT,
  blender_version TEXT,
  packed_textures INTEGER
);

CREATE TABLE IF NOT EXISTS material (
  id            TEXT PRIMARY KEY,
  shader_model  TEXT,
  tex_resolution INTEGER,
  pbr_maps      TEXT,                        -- comma list: basecolor,orm,normal,...
  tileable      INTEGER,
  procedural    INTEGER                      -- 1 = node tree, must be re-authored in engine
);

CREATE TABLE IF NOT EXISTS scene (
  id            TEXT PRIMARY KEY,
  object_count  INTEGER,
  unit_scale    REAL,
  has_lighting  INTEGER,
  engine_ready  INTEGER
);

CREATE TABLE IF NOT EXISTS hdri (
  id          TEXT PRIMARY KEY,
  width       INTEGER,
  height      INTEGER,
  projection  TEXT,
  time_of_day TEXT
);

CREATE TABLE IF NOT EXISTS node_group (
  id                TEXT PRIMARY KEY,
  geometry_nodes    INTEGER,
  requires_addon    TEXT,
  blender_version_min TEXT
);

CREATE TABLE IF NOT EXISTS category (
  id        TEXT PRIMARY KEY,                -- 'category:luxury-supercar'
  slug      TEXT NOT NULL UNIQUE,
  parent_id TEXT REFERENCES category(id),
  path      TEXT
);

CREATE TABLE IF NOT EXISTS use_case (
  id             TEXT PRIMARY KEY,           -- 'use_case:racing-level-kitbash'
  name           TEXT NOT NULL UNIQUE,
  goal           TEXT NOT NULL,
  tri_budget_min INTEGER,
  tri_budget_max INTEGER,
  formats_json   TEXT NOT NULL               -- ["fbx","gltf"]
);

CREATE TABLE IF NOT EXISTS engine (
  id             TEXT PRIMARY KEY,           -- 'engine:unity'
  name           TEXT NOT NULL,
  version        TEXT,
  up_axis        TEXT,
  scale_factor   REAL,
  formats_json   TEXT
);

CREATE TABLE IF NOT EXISTS asset_constraint (
  id              TEXT PRIMARY KEY,
  kind            TEXT NOT NULL CHECK (kind IN ('poly_budget','format','scale','lod','license','engine_version','texture')),
  expression      TEXT NOT NULL,             -- 'tri_count <= project.tri_budget'
  severity        TEXT NOT NULL CHECK (severity IN ('info','warn','block')),
  applies_to_type TEXT
);

CREATE TABLE IF NOT EXISTS project (
  id           TEXT PRIMARY KEY,
  engine_id    TEXT REFERENCES engine(id),
  tri_budget   INTEGER,
  art_direction TEXT,
  deadline     TEXT
);

CREATE TABLE IF NOT EXISTS pipeline_step (
  id     TEXT PRIMARY KEY,
  name   TEXT NOT NULL,
  ord    INTEGER NOT NULL,
  tool   TEXT,
  notes  TEXT
);

-- ---------------------------------------------------------------------------
-- 4. Full-text retrieval (no embeddings needed at this size)
-- ---------------------------------------------------------------------------
CREATE VIRTUAL TABLE IF NOT EXISTS asset_fts USING fts5(
  id UNINDEXED,
  name,
  family,
  tags,
  usecase_text,
  tokenize = 'porter unicode61'
);

-- ---------------------------------------------------------------------------
-- 5. Seeds: licences, engines, use cases, constraints, pipeline
-- ---------------------------------------------------------------------------
INSERT OR REPLACE INTO license(id, name, url, commercial_ok, redistribution_ok, attribution_required, checked_at) VALUES
  ('CC0-1.0', 'Creative Commons Zero 1.0', 'https://creativecommons.org/publicdomain/zero/1.0/', 1, 1, 0, '2026-12-28'),
  ('LicenseRef-Blendkit-RoyaltyFree', 'Blendkit Royalty Free', 'https://www.blendkit.com/docs/licenses/', 1, 0, 0, '2026-12-28');

INSERT OR REPLACE INTO node(id, type, label) SELECT 'license:' || id, 'license', name FROM license;

INSERT OR REPLACE INTO engine(id, name, version, up_axis, scale_factor, formats_json) VALUES
  ('engine:unity',  'Unity',        '6.x',  'Y-up',  1.0,  '["fbx","gltf_via_gltfast","blend_via_blender"]'),
  ('engine:godot',  'Godot',        '4.x',  'Y-up',  1.0,  '["gltf","gltf_godot","blend_via_blender","fbx_via_ufbx"]'),
  ('engine:unreal', 'Unreal Engine','5.x',  'Z-up',  100.0,'["fbx","gltf_experimental"]');

INSERT OR REPLACE INTO node(id, type, label) SELECT id, 'engine', name FROM engine;

INSERT OR REPLACE INTO use_case(id, name, goal, tri_budget_min, tri_budget_max, formats_json) VALUES
  ('use_case:greybox-level',        'greybox-level',        'Blockout a playable level with real-scale placeholders',            500000, 3000000, '["fbx","gltf"]'),
  ('use_case:racing-level-kitbash', 'racing-level-kitbash', 'Hero car + road segments + barriers at driving speed',             1000000, 5000000, '["fbx","gltf"]'),
  ('use_case:fps-prop-pass',        'fps-prop-pass',        'Viewmodel and world weapons with grip pivots and box colliders',     200000,  800000, '["fbx","gltf"]'),
  ('use_case:melee-combat-pass',    'melee-combat-pass',    'Melee props with hand sockets',                                       50000,  200000, '["fbx"]'),
  ('use_case:environment-dressing', 'environment-dressing', 'Modular kits, interiors and nature scattered into a scene',        2000000, 8000000, '["fbx","gltf"]'),
  ('use_case:lighting-pass-hdri',   'lighting-pass-hdri',   'HDRI sky, sun direction and exposure baseline',                            0,       0, '["hdr","exr"]'),
  ('use_case:material-lookdev',     'material-lookdev',     'PBR material library for look development',                                0,       0, '["blend","glb"]'),
  ('use_case:vfx-pass',             'vfx-pass',             'Rebuild Blender FX as engine particles, never export node trees',          0,   50000, '["baked_quads","engine_rebuild"]'),
  ('use_case:crowd-greybox',        'crowd-greybox',        'Rigged placeholders with capsule colliders',                         20000,  200000, '["fbx","gltf"]'),
  ('use_case:vehicle-customisation','vehicle-customisation','Swap wheels, seats and rims on a hero vehicle',                      50000,  150000, '["fbx"]'),
  ('use_case:marketing-beauty-shots','marketing-beauty-shots','High-fidelity stills and trailers, no realtime budget',          5000000,20000000, '["fbx","gltf","hdr"]');

INSERT OR REPLACE INTO node(id, type, label) SELECT id, 'use_case', name FROM use_case;

-- Only the rules the gate actually implements are seeded here; a rule that exists
-- in the table but not in the code would be documentation pretending to be a check.
INSERT OR REPLACE INTO asset_constraint(id, kind, expression, severity, applies_to_type) VALUES
  ('constraint:access-free',      'license',      'asset.access = ''free''',                                    'block', 'model'),
  ('constraint:license-commercial','license',     'license.commercial_ok = 1',                                  'block', 'model'),
  ('constraint:license-resale',   'license',      'shipping = asset_pack AND license.redistribution_ok = 1',     'block', 'model'),
  ('constraint:tri-budget',       'poly_budget',  'asset.tri_count IS NOT NULL AND asset.tri_count <= tri_budget','warn', 'model'),
  ('constraint:engine-format',    'format',       'family handoff accepts the engine AND a source file exists',  'block', 'model'),
  ('constraint:tex-budget',       'texture',      'asset.texture_max IS NOT NULL AND asset.texture_max <= limit','warn', 'model'),
  ('constraint:nanite-opaque',    'engine_version','engine = unreal AND family is not translucent',              'warn',  'model');

INSERT OR REPLACE INTO pipeline_step(id, name, ord, tool, notes) VALUES
  ('pipeline_step:search',    'search_assets',      1, 'assetgraph-mcp', 'family / use case / tri budget'),
  ('pipeline_step:select',    'fits_usecase',        2, 'assetgraph-mcp', 'ranked candidates with reasons'),
  ('pipeline_step:audit',     'check_constraints',   3, 'assetgraph-mcp', 'licence + budget + format gate'),
  ('pipeline_step:download',  'blendkit download',   4, 'ingest_blendkit.py', 'free assets only, scene_uuid required'),
  ('pipeline_step:import',    'engine import',       5, 'Unity/Godot/Unreal importer', 'apply export settings from handoff_json'),
  ('pipeline_step:verify',    'budget re-measure',   6, 'engine profiler', 'record measured tris/VRAM back into graph');

-- ---------------------------------------------------------------------------
-- 6. Integrity invariants (run in CI; these must return 0 rows)
-- ---------------------------------------------------------------------------
-- an asset must carry exactly one HAS_LICENSE edge, and it must match the column:
-- the graph is what resources report, the column is what the gate reads, so a mismatch
-- would let the two disagree silently.
CREATE VIEW IF NOT EXISTS v_invariant_missing_license AS
  SELECT a.id AS id, 'no HAS_LICENSE edge' AS problem FROM asset a
   WHERE NOT EXISTS (SELECT 1 FROM edge e WHERE e.src_id = a.id AND e.rel = 'HAS_LICENSE')
  UNION ALL
  SELECT a.id, 'HAS_LICENSE edge disagrees with asset.license_id' FROM asset a
   WHERE EXISTS (SELECT 1 FROM edge e WHERE e.src_id = a.id AND e.rel = 'HAS_LICENSE'
                   AND e.dst_id <> 'license:' || a.license_id)
  UNION ALL
  SELECT a.id, 'more than one HAS_LICENSE edge' FROM asset a
   WHERE (SELECT count(*) FROM edge e WHERE e.src_id = a.id AND e.rel = 'HAS_LICENSE') > 1;

-- Measurements come back from the engine: one node per (asset, engine, timestamp) and a
-- MEASURED_AS edge carrying the numbers. History is kept; the newest wins in the view.
-- This is how a catalogue face count stops being a claim and becomes a measurement.
CREATE VIEW IF NOT EXISTS v_latest_measurement AS
  SELECT e.src_id AS asset_id,
         json_extract(e.props_json,'$.engine')      AS engine,
         json_extract(e.props_json,'$.tris')        AS tris,
         json_extract(e.props_json,'$.materials')   AS materials,
         json_extract(e.props_json,'$.meshes')      AS meshes,
         json_extract(e.props_json,'$.measured_at') AS measured_at,
         json_extract(e.props_json,'$.project')     AS project,
         e.dst_id                                   AS measurement_id
    FROM edge e
   WHERE e.rel = 'MEASURED_AS'
     AND json_extract(e.props_json,'$.measured_at') = (
           SELECT max(json_extract(e2.props_json,'$.measured_at'))
             FROM edge e2
            WHERE e2.rel = 'MEASURED_AS' AND e2.src_id = e.src_id
              AND json_extract(e2.props_json,'$.engine') =
                  json_extract(e.props_json,'$.engine'));

-- every asset must own its node row, or the graph and the table disagree
CREATE VIEW IF NOT EXISTS v_invariant_asset_without_node AS
  SELECT a.id AS id, a.name AS problem FROM asset a
   WHERE NOT EXISTS (SELECT 1 FROM node n WHERE n.id = a.id);

-- assets marked free that a human must re-check because the licence is unknown
CREATE VIEW IF NOT EXISTS v_invariant_unknown_license AS
  SELECT a.id FROM asset a WHERE a.license_status <> 'verified';

-- use cases with no asset
CREATE VIEW IF NOT EXISTS v_invariant_empty_usecase AS
  SELECT u.id FROM use_case u
   WHERE NOT EXISTS (SELECT 1 FROM edge e WHERE e.rel = 'FITS_USECASE' AND e.dst_id = u.id);

-- ---------------------------------------------------------------------------
-- 7. Read views used by the MCP tools
-- ---------------------------------------------------------------------------
CREATE VIEW IF NOT EXISTS v_asset_full AS
  SELECT a.id, a.name, a.type, a.family, a.tri_count, a.license_id, l.redistribution_ok,
         a.has_gltf, a.has_gltf_godot, a.page_url, a.thumb_url,
         (SELECT group_concat(e.dst_id) FROM edge e
           WHERE e.src_id = a.id AND e.rel = 'FITS_USECASE') AS use_cases,
         (SELECT max(json_extract(e.props_json,'$.score')) FROM edge e
           WHERE e.src_id = a.id AND e.rel = 'FITS_USECASE') AS best_use_case_score
    FROM asset a JOIN license l ON l.id = a.license_id
   WHERE a.superseded_by IS NULL;

-- Ranked retrieval is a query template, not a view (a view cannot take the MATCH
-- needle). The server binds both parameters:
--
--   SELECT f.id, f.name, f.family, a.tri_count, bm25(asset_fts) AS lexical
--     FROM asset_fts f
--     JOIN asset a ON a.id = f.id
--    WHERE asset_fts MATCH :needle
--      AND a.superseded_by IS NULL
--      AND (:max_tris IS NULL OR a.tri_count IS NULL OR a.tri_count <= :max_tris)
--    ORDER BY lexical
--    LIMIT :limit;
--
-- Final score = 0.55*normalised(bm25) + 0.30*use-case score + 0.10*degree
--               + 0.05*licence preference (redistribution_ok first).
