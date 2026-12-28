"""Unity import flow: plan and verify, tested here because C# cannot run here.

These tests are the specification the in-editor C# toolset mirrors; the static
contract checker (`tools/unity_contract_check.py`) fails if the two drift.
"""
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
from assetgraph.engine import unity  # noqa: E402
from assetgraph.protocol import RpcError  # noqa: E402

DATA = os.path.join(ROOT, "data")


class UnityPlanTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp(prefix="assetgraph-unity-")
        cls.db = os.path.join(cls.tmp, "catalog.sqlite")
        build(os.path.join(DATA, "blendkit-free-catalog.csv"),
              os.path.join(DATA, "schema.sql"), cls.db)
        cls.catalog = Catalog(cls.db)
        cls.vehicle = cls._slug("vehicle-hero", measured="fits")
        cls.unmeasured = cls._slug("vehicle-hero", measured=False)
        cls.nodegroup = cls._slug("vfx-fx", measured="nodegroup")
        cls.material = cls._slug("material-pbr", measured=None)

    @classmethod
    def tearDownClass(cls):
        cls.catalog.close()
        shutil.rmtree(cls.tmp, ignore_errors=True)

    @classmethod
    def _slug(cls, family, measured):
        sql = "SELECT id FROM asset WHERE family=? AND access='free'"
        if measured == "fits":
            sql += " AND tri_count BETWEEN 50000 AND 290000"
        elif measured == "nodegroup":
            sql += " AND type='nodegroup'"
        elif measured is False:
            sql += " AND tri_count IS NULL AND type='model'"
        sql += " ORDER BY name LIMIT 1"
        return cls.catalog.conn.execute(sql, (family,)).fetchone()["id"]

    # ------------------------------------------------------------------ plan
    def test_plan_carries_settings_gate_and_target(self):
        plan = unity.plan_import(self.catalog, self.vehicle, tri_budget=300000)
        self.assertEqual(plan["engine"], "unity")
        self.assertTrue(plan["importable"])
        self.assertEqual(plan["gate"]["verdict"], "pass")
        self.assertTrue(plan["target_path"].startswith("Assets/AssetGraph/vehicle-hero/"))
        settings = plan["settings"]
        self.assertEqual(settings["scale_factor"], 1.0)
        self.assertTrue(settings["convert_units"])
        self.assertTrue(settings["bake_axis_conversion"])
        self.assertFalse(settings["import_cameras"])
        self.assertFalse(settings["import_lights"])
        self.assertTrue(settings["is_readable"])          # vehicle override
        self.assertEqual(plan["source_format"], "gltf")
        self.assertEqual([s["order"] for s in plan["steps"]], [1, 2, 3, 4])

    def test_plan_respects_the_custom_folder(self):
        plan = unity.plan_import(self.catalog, self.vehicle, target_folder="Assets/Art/Proto/")
        self.assertTrue(plan["target_path"].startswith("Assets/Art/Proto/vehicle-hero/"))

    def test_folder_outside_assets_is_rejected(self):
        for bad in ("/etc", "Assets/../Secrets", "../Art", "Assets/.hidden", "Assets/a/b/c/d/e"):
            with self.assertRaises(RpcError, msg=bad):
                unity.plan_import(self.catalog, self.vehicle, target_folder=bad)

    def test_unmeasured_asset_warns_instead_of_passing(self):
        plan = unity.plan_import(self.catalog, self.unmeasured, tri_budget=50000)
        self.assertIn("no published face count", " ".join(plan["warnings"]))
        poly = [c for c in plan["gate"]["constraints"] if c["constraint"] == "poly_budget"][0]
        self.assertEqual(poly["status"], "unmeasured")
        self.assertEqual(plan["gate"]["verdict"], "unmeasured")

    def test_royalty_free_asset_is_not_importable_as_an_asset_pack(self):
        plan = unity.plan_import(self.catalog, self.vehicle, shipping="asset_pack")
        self.assertFalse(plan["importable"])
        self.assertEqual(plan["gate"]["verdict"], "block")
        self.assertIn("directly extractable", " ".join(plan["warnings"]))

    def test_node_group_is_planned_but_not_importable_as_geometry(self):
        plan = unity.plan_import(self.catalog, self.nodegroup)
        self.assertEqual(plan["source_format"], "none")
        self.assertIn("rebuild the effect", " ".join(plan["warnings"]))

    def test_material_plan_uses_glb_or_blend(self):
        plan = unity.plan_import(self.catalog, self.material)
        self.assertIn(plan["source_format"], ("glb", "blend"))
        self.assertEqual(plan["settings"]["material_import_mode"], "Standard")

    def test_hdri_does_not_claim_a_material_import(self):
        settings = unity.settings_for("hdri-sky", {"gltf": False, "blend": False})
        self.assertEqual(settings["material_import_mode"], "None")

    # ---------------------------------------------------------------- verify
    def test_verify_pass_warn_and_unmeasured(self):
        ok = unity.verify_budget({"tris": 50000, "textures": [[2048, 2048]]},
                                 tri_budget=150000, texture_limit=4096)
        self.assertEqual(ok["verdict"], "pass")

        heavy = unity.verify_budget({"tris": 400000, "textures": [[8192, 4096]]},
                                    tri_budget=150000, texture_limit=2048)
        self.assertEqual(heavy["verdict"], "warn")
        self.assertEqual([m["status"] for m in heavy["metrics"]], ["warn", "warn"])

        unknown = unity.verify_budget({"tris": None, "textures": []},
                                      tri_budget=150000, texture_limit=2048)
        self.assertEqual(unknown["verdict"], "unmeasured")

    def test_verify_without_limits_is_incomplete(self):
        result = unity.verify_budget({"tris": 1000, "textures": [[512, 512]]})
        self.assertEqual(result["verdict"], "incomplete")
        self.assertEqual(result["metrics"], [])

    def test_verify_rejects_nonsense(self):
        with self.assertRaises(RpcError):
            unity.verify_budget({"tris": -5}, tri_budget=1000)
        with self.assertRaises(RpcError):
            unity.verify_budget({"tris": 10, "textures": [["big", 2]]}, texture_limit=1024)
        with self.assertRaises(RpcError):
            unity.verify_budget("nope")

    def test_verify_reports_catalogue_drift(self):
        drift = unity.verify_budget({"tris": 900000, "textures": []},
                                    tri_budget=1000000, catalogue_tris=100000)
        self.assertIsNotNone(drift["catalogue_drift"])
        self.assertGreater(drift["catalogue_drift"]["ratio"], 1.15)
        self.assertIn("stale", drift["catalogue_drift"]["note"])

        clean = unity.verify_budget({"tris": 101000, "textures": []},
                                    tri_budget=1000000, catalogue_tris=100000)
        self.assertIsNone(clean["catalogue_drift"])

    def test_every_family_has_settings(self):
        families = [r["family"] for r in self.catalog.conn.execute(
            "SELECT DISTINCT family FROM asset")]
        for family in families:
            settings = unity.settings_for(family)
            self.assertIn("scale_factor", settings, family)
            for key, value in unity.BASE_SETTINGS.items():
                self.assertIn(key, settings, "%s missing %s" % (family, key))
                self.assertIsInstance(settings[key], type(value), "%s.%s" % (family, key))


if __name__ == "__main__":
    unittest.main()
