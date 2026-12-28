"""Taxonomy and refresh tests: one place decides families, and the CSV agrees."""
import csv
import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "tools"))

from assetgraph import handoff, taxonomy  # noqa: E402
import refresh_catalog  # noqa: E402

CSV_PATH = os.path.join(ROOT, "data", "blendkit-free-catalog.csv")


class TaxonomyTests(unittest.TestCase):
    def test_name_override_beats_the_uploader_category(self):
        family, basis = taxonomy.family_of("Train Tracks", "model", "cargo")
        self.assertEqual((family, basis), ("road-track", "override:name"))

        family, basis = taxonomy.family_of("Rural Highway Road Photoscan", "model", "vehicle")
        self.assertEqual(family, "road-track")
        self.assertEqual(basis, "override:name")

    def test_category_rule_for_a_normal_upload(self):
        self.assertEqual(taxonomy.family_of("BMW E30 Car", "model", "standard"),
                         ("vehicle-hero", "rule:category"))
        self.assertEqual(taxonomy.family_of("Glass", "material", "glass"),
                         ("material-pbr", "rule:category"))

    def test_unknown_category_falls_back_visibly(self):
        family, basis = taxonomy.family_of("Mystery Object", "model", "no-such-category")
        self.assertEqual(basis, "fallback")
        self.assertIn(family, taxonomy.FAMILY_USECASES)

    def test_every_family_has_use_cases_and_handoff(self):
        for family in sorted(taxonomy.FAMILY_USECASES):
            self.assertTrue(taxonomy.use_cases_for(family), family)
            self.assertIsNotNone(handoff.for_family(family), "no handoff for %s" % family)

    def test_csv_families_are_known_and_have_use_cases(self):
        with open(CSV_PATH, encoding="utf-8") as fh:
            rows = list(csv.DictReader(fh))
        self.assertEqual(len(rows), 114)
        for row in rows:
            self.assertIn(row["family"], taxonomy.FAMILY_USECASES, row["name"])
            self.assertTrue(row["use_cases"], row["name"])
            self.assertIn(row["family_basis"], ("rule:category", "override:name", "fallback"),
                          row["name"])

    def test_zero_face_count_becomes_unmeasured(self):
        record = {"name": "Train Tracks", "assetType": "model", "category": "cargo",
                  "dictParameters": {"faceCount": 0}, "files": [{"fileType": "blend"}],
                  "license": "royalty_free", "access": "free", "isFree": True}
        row = refresh_catalog.row_from_record("00000000-0000-0000-0000-000000000000", "model", record)
        self.assertEqual(row["face_count"], "")
        self.assertEqual(row["family"], "road-track")

    def test_positive_face_count_is_kept(self):
        record = {"name": "Car", "assetType": "model", "category": "car",
                  "dictParameters": {"faceCount": 12345, "dimensionX": 4.5},
                  "files": [{"fileType": "blend"}, {"fileType": "gltf_godot"}],
                  "license": "cc_zero", "access": "free", "isFree": True}
        row = refresh_catalog.row_from_record("11111111-1111-1111-1111-111111111111", "model", record)
        self.assertEqual(row["face_count"], 12345)
        self.assertEqual(row["dim_x"], 4.5)
        self.assertTrue(row["has_gltf_godot"])
        self.assertFalse(row["has_gltf"])


if __name__ == "__main__":
    unittest.main()
