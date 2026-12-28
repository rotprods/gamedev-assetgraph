"""Tool, resource and prompt tests against a catalogue built from the shipped CSV."""
import json
import os
import shutil
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "tools"))

from build_catalog import build  # noqa: E402
from assetgraph.catalog import Catalog  # noqa: E402
from assetgraph import handoff, prompts, resources, tools  # noqa: E402
from assetgraph.protocol import RpcError  # noqa: E402

DATA = os.path.join(ROOT, "data")


class CatalogTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp(prefix="assetgraph-test-")
        cls.db = os.path.join(cls.tmp, "catalog.sqlite")
        cls.counts, cls.invariants = build(
            os.path.join(DATA, "blendkit-free-catalog.csv"),
            os.path.join(DATA, "schema.sql"), cls.db)
        cls.catalog = Catalog(cls.db)

    @classmethod
    def tearDownClass(cls):
        cls.catalog.close()
        shutil.rmtree(cls.tmp, ignore_errors=True)

    # ---------------------------------------------------------- fixture sanity
    def test_catalogue_is_the_expected_size(self):
        self.assertEqual(self.counts["assets"], 114)
        self.assertEqual(self.counts["fts"], 114)
        self.assertTrue(all(v == 0 for v in self.invariants.values()), self.invariants)

    def test_no_asset_reports_zero_triangles(self):
        # Blendkit answers faceCount 0 for Geometry-Nodes models; a zero would pass every
        # budget check, so the ingester records it as unmeasured instead.
        rows = self.catalog.conn.execute(
            "SELECT name, tri_count FROM asset WHERE tri_count IS NOT NULL AND tri_count <= 0").fetchall()
        self.assertEqual([dict(r) for r in rows], [])

    def test_measured_counts_match_the_source(self):
        total = self.catalog.conn.execute("SELECT count(*) FROM asset").fetchone()[0]
        measured = self.catalog.conn.execute(
            "SELECT count(*) FROM asset WHERE tri_count IS NOT NULL").fetchone()[0]
        self.assertEqual(total, 114)
        self.assertEqual(measured, 89)

    def test_geometry_nodes_assets_are_unmeasured_not_zero(self):
        names = ("Train Tracks", "Magic Circle", "Ammunition")
        rows = self.catalog.conn.execute(
            "SELECT name, tri_count FROM asset WHERE name LIKE '%Train Tracks%' OR name LIKE '%Magic Circle%' "
            "OR name LIKE '%Ammo chain%'").fetchall()
        self.assertTrue(rows)
        for r in rows:
            self.assertIsNone(r["tri_count"], r["name"])

    def test_every_family_has_engine_handoff(self):
        rows = self.catalog.conn.execute("SELECT DISTINCT family FROM asset").fetchall()
        missing = [r["family"] for r in rows if not handoff.for_family(r["family"])]
        self.assertEqual(missing, [], "families without handoff data: %s" % missing)

    # ------------------------------------------------------------------ search
    def test_search_by_keyword_ranks_and_explains(self):
        result = self.catalog.search(query="car", limit=3)
        self.assertTrue(result["items"])
        self.assertLessEqual(len(result["items"]), 3)
        first = result["items"][0]
        self.assertIn("why", first)
        self.assertIn("family", first)
        self.assertTrue(first["id"].startswith("asset:"))

    def test_search_max_tris_keeps_unmeasured_assets(self):
        result = self.catalog.search(query="car", max_tris=100000, limit=50)
        for item in result["items"]:
            if item["tris"] is not None:
                self.assertLessEqual(item["tris"], 100000, item)

    def test_search_license_ok_returns_only_redistributable(self):
        result = self.catalog.search(query="rock", license_ok=True, limit=50)
        self.assertTrue(all(i["redistributable"] for i in result["items"]))

    def test_search_engine_godot_requires_a_godot_importable_file(self):
        result = self.catalog.search(family="vehicle-hero", engine="godot", limit=50)
        self.assertTrue(result["items"])
        for item in result["items"]:
            row = self.catalog.conn.execute(
                "SELECT has_gltf, has_gltf_godot, type FROM asset WHERE id=?", (item["id"],)).fetchone()
            if row["type"] in ("model", "scene"):
                self.assertTrue(row["has_gltf"] or row["has_gltf_godot"], item["name"])

    def test_search_engine_is_not_applied_to_non_mesh_types(self):
        # an HDRI has no glTF and Godot imports .hdr fine: it must not be filtered out
        result = self.catalog.search(type="hdr", engine="godot", limit=50)
        self.assertTrue(result["items"])

    def test_search_rejects_unknown_engine(self):
        with self.assertRaises(RpcError):
            self.catalog.search(engine="cryengine")

    def test_search_without_query_lists_by_size(self):
        result = self.catalog.search(family="weapon-firearm", limit=5)
        self.assertTrue(result["items"])
        measured = [i["tris"] for i in result["items"] if i["tris"] is not None]
        self.assertEqual(measured, sorted(measured))

    # ------------------------------------------------------------- use cases
    def test_fits_usecase_returns_budget_and_exclusions(self):
        result = self.catalog.fits_usecase("racing-level-kitbash", engine="godot",
                                           max_tris=80000, limit=50)
        self.assertEqual(result["use_case"]["name"], "racing-level-kitbash")
        self.assertTrue(result["use_case"]["goal"])
        self.assertTrue(result["excluded"])
        for item in result["items"]:
            if item["tris"] is not None:
                self.assertLessEqual(item["tris"], 80000)
            self.assertEqual(item["format_for_engine"], "gltf")

    def test_fits_usecase_unknown_lists_alternatives(self):
        with self.assertRaises(RpcError) as ctx:
            self.catalog.fits_usecase("make-a-game")
        self.assertIn("available", ctx.exception.data)
        self.assertIn("racing-level-kitbash", ctx.exception.data["available"])

    # ---------------------------------------------------------------- graph
    def test_neighbors_walks_use_case_members(self):
        result = self.catalog.neighbors("use_case:racing-level-kitbash", depth=1)
        self.assertGreater(len(result["nodes"]), 10)
        self.assertTrue(any(n["type"] == "asset" for n in result["nodes"]))
        self.assertTrue(all(e["rel"] for e in result["edges"]))

    def test_neighbors_unknown_node_raises_not_found(self):
        with self.assertRaises(RpcError) as ctx:
            self.catalog.neighbors("asset:does-not-exist")
        self.assertEqual(ctx.exception.code, -32002)

    def test_similar_stays_in_family(self):
        row = self.catalog.conn.execute(
            "SELECT id, family FROM asset WHERE family='weapon-firearm' LIMIT 1").fetchone()
        result = self.catalog.similar(row["id"], k=3)
        self.assertEqual(result["asset"]["family"], "weapon-firearm")
        for item in result["items"]:
            self.assertEqual(item["family"], "weapon-firearm")
            self.assertIn("basis", item)

    # ----------------------------------------------------------- constraints
    def test_constraint_licence_blocks_asset_pack(self):
        row = self.catalog.conn.execute(
            "SELECT a.id FROM asset a JOIN license l ON l.id=a.license_id "
            "WHERE l.redistribution_ok=0 LIMIT 1").fetchone()
        result = self.catalog.check_constraints(row["id"], shipping="asset_pack")
        self.assertEqual(result["verdict"], "block")
        self.assertTrue(any(c["constraint"] == "license" and c["status"] == "block"
                            for c in result["constraints"]))

    def test_constraint_cc0_passes_asset_pack(self):
        row = self.catalog.conn.execute(
            "SELECT a.id FROM asset a JOIN license l ON l.id=a.license_id "
            "WHERE l.redistribution_ok=1 LIMIT 1").fetchone()
        result = self.catalog.check_constraints(row["id"], shipping="asset_pack")
        licence = [c for c in result["constraints"] if c["constraint"] == "license"][0]
        self.assertEqual(licence["status"], "pass")

    def test_constraint_budget_warns_and_unmeasured_is_honest(self):
        heavy = self.catalog.conn.execute(
            "SELECT id, tri_count FROM asset WHERE tri_count > 1000000 LIMIT 1").fetchone()
        result = self.catalog.check_constraints(heavy["id"], tri_budget=1000)
        poly = [c for c in result["constraints"] if c["constraint"] == "poly_budget"][0]
        self.assertEqual(poly["status"], "warn")
        self.assertEqual(poly["measured"], heavy["tri_count"])

        material = self.catalog.conn.execute(
            "SELECT id FROM asset WHERE type='material' AND tri_count IS NULL LIMIT 1").fetchone()
        result = self.catalog.check_constraints(material["id"], tri_budget=1000)
        poly = [c for c in result["constraints"] if c["constraint"] == "poly_budget"][0]
        self.assertEqual(poly["status"], "unmeasured")
        self.assertIsNone(poly["measured"])

    def test_constraint_godot_blend_only_warns_with_the_real_reason(self):
        row = self.catalog.conn.execute(
            "SELECT id FROM asset WHERE has_gltf_godot=0 AND has_gltf=0 AND has_blend=1 "
            "AND type='model' LIMIT 1").fetchone()
        if row is None:
            self.skipTest("no blend-only model in the catalogue")
        result = self.catalog.check_constraints(row["id"], engine="godot")
        fmt = [c for c in result["constraints"] if c["constraint"] == "format"][0]
        self.assertEqual(fmt["status"], "warn")
        self.assertIn("Blender", fmt["note"])

    def test_constraint_hdri_is_not_blocked_by_godot(self):
        row = self.catalog.conn.execute(
            "SELECT id FROM asset WHERE type='hdr' LIMIT 1").fetchone()
        result = self.catalog.check_constraints(row["id"], engine="godot")
        fmt = [c for c in result["constraints"] if c["constraint"] == "format"][0]
        self.assertEqual(fmt["status"], "pass")
        self.assertNotIn("Blender", fmt["note"])

    def test_constraint_without_any_limit_is_incomplete_not_pass(self):
        row = self.catalog.conn.execute("SELECT id FROM asset LIMIT 1").fetchone()
        result = self.catalog.check_constraints(row["id"])
        self.assertEqual(result["verdict"], "incomplete")
        self.assertEqual(result["evaluated"], 0)

    # --------------------------------------------------------------- status
    def test_status_reports_health(self):
        status = self.catalog.status()
        self.assertTrue(status["ok"])
        self.assertEqual(status["counts"]["assets"], 114)
        self.assertEqual(sum(status["invariants"].values()), 0)
        self.assertEqual(status["handoff_families"]["missing_handoff"], [])
        self.assertIn("foreign_key_violations", status["invariants"])
        self.assertIn("v_invariant_asset_without_node", status["invariants"])

    def test_non_ascii_query_is_rejected_not_ignored(self):
        with self.assertRaises(RpcError) as ctx:
            self.catalog.search(query="日本語")
        self.assertEqual(ctx.exception.code, -32602)

    def test_ambiguous_reference_lists_candidates(self):
        with self.assertRaises(RpcError) as ctx:
            self.catalog._resolve("car")
        self.assertIn("candidates", ctx.exception.data)

    def test_wildcards_do_not_match_everything(self):
        with self.assertRaises(RpcError):
            self.catalog._resolve("%")

    # ------------------------------------------------------------ resources
    def test_resources_read_every_template(self):
        slug = self.catalog.conn.execute("SELECT id FROM asset LIMIT 1").fetchone()["id"].split(":")[1]
        for uri in ("asset://" + slug, "asset://" + slug + "/license",
                    "asset://" + slug + "/provenance", "usecase://racing-level-kitbash",
                    "graph://schema", "catalog://stats"):
            canonical, payload = resources.read(self.catalog, uri)
            self.assertIsInstance(payload, dict, uri)
            self.assertTrue(canonical.startswith(("asset://", "usecase://", "graph://", "catalog://")))

    def test_unknown_resource_is_32002(self):
        with self.assertRaises(RpcError) as ctx:
            resources.read(self.catalog, "asset://nope")
        self.assertEqual(ctx.exception.code, -32002)

    def test_license_resource_states_shipping_rules(self):
        row = self.catalog.conn.execute(
            "SELECT a.id FROM asset a JOIN license l ON l.id=a.license_id "
            "WHERE l.redistribution_ok=0 LIMIT 1").fetchone()
        slug = row["id"].split(":")[1]
        _, payload = resources.read(self.catalog, "asset://" + slug + "/license")
        self.assertEqual(payload["license"]["redistribution_ok"], False)
        self.assertIn("forbidden", payload["shipping_rules"]["asset_pack_resale"])

    # -------------------------------------------------------------- prompts
    def test_three_prompts_build_messages(self):
        self.assertEqual(len(prompts.PROMPTS), 3)
        for meta in prompts.PROMPTS:
            args = {"engine": "unity"} if any(a["name"] == "engine" for a in meta["arguments"]) else {}
            payload = prompts.get(self.catalog, meta["name"], args)
            self.assertEqual(len(payload["messages"]), 1)
            text = payload["messages"][0]["content"]["text"]
            self.assertIn("assetgraph-check-constraints", text, meta["name"])
            self.assertGreater(len(text), 400)

    def test_prompt_embeds_requested_budget(self):
        payload = prompts.get(self.catalog, "assetgraph-prototype-racing-level",
                              {"engine": "godot", "tri_budget": 123456})
        self.assertIn("123456", payload["messages"][0]["content"]["text"])
        self.assertIn("godot", payload["messages"][0]["content"]["text"])

    def test_unknown_prompt_raises(self):
        with self.assertRaises(RpcError):
            prompts.get(self.catalog, "nope", {})

    # ---------------------------------------------------------------- tools
    def test_tool_contract(self):
        self.assertEqual(len(tools.TOOLS), 6)
        for tool in tools.TOOLS:
            self.assertTrue(tool["name"].startswith("assetgraph-"), tool["name"])
            self.assertRegex(tool["name"], r"^assetgraph-[a-z0-9-]+$")
            self.assertTrue(tool["description"])
            self.assertEqual(tool["inputSchema"]["type"], "object")
            self.assertEqual(tool["annotations"]["readOnlyHint"], True)

    def test_missing_required_argument_is_invalid_params(self):
        with self.assertRaises(RpcError) as ctx:
            tools.call(self.catalog, "assetgraph-fits-usecase", {})
        self.assertEqual(ctx.exception.code, -32602)

    def test_unknown_argument_is_rejected(self):
        with self.assertRaises(RpcError):
            tools.call(self.catalog, "assetgraph-search", {"queery": "typo"})

    def test_every_tool_returns_a_dict(self):
        slug = self.catalog.conn.execute("SELECT id FROM asset LIMIT 1").fetchone()["id"].split(":")[1]
        calls = {
            "assetgraph-search": {"query": "car"},
            "assetgraph-fits-usecase": {"usecase": "greybox-level"},
            "assetgraph-neighbors": {"node_id": "asset:" + slug},
            "assetgraph-similar": {"asset_id": slug},
            "assetgraph-check-constraints": {"asset_id": slug},
            "assetgraph-status": {},
        }
        for name, args in calls.items():
            payload = tools.call(self.catalog, name, args)
            self.assertIsInstance(payload, dict, name)
            json.dumps(payload)  # must be JSON-serialisable


if __name__ == "__main__":
    unittest.main()
