"""The page must show measurements when the graph has them.

The shipped catalogue has none yet, so the browser selftest can only prove the empty
state; this test builds a graph with two measurements and checks the payload the page
is rendered from.
"""
import contextlib
import io
import json
import os
import shutil
import sqlite3
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "tools"))

from build_catalog import build  # noqa: E402
import build_viz  # noqa: E402
import record_measurements  # noqa: E402

DATA = os.path.join(ROOT, "data")


class VizPayloadTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="assetgraph-viz-")
        self.db = os.path.join(self.tmp, "catalog.sqlite")
        build(os.path.join(DATA, "blendkit-free-catalog.csv"),
              os.path.join(DATA, "schema.sql"), self.db)
        con = sqlite3.connect(self.db)
        con.row_factory = sqlite3.Row
        rows = con.execute(
            "SELECT id, tri_count FROM asset WHERE tri_count BETWEEN 60000 AND 200000 "
            "ORDER BY name LIMIT 2").fetchall()
        con.close()
        self.clean = rows[0]
        self.drifted = rows[1]

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _record(self):
        path = os.path.join(self.tmp, "m.jsonl")
        records = [
            {"asset_id": self.clean["id"], "engine": "unity", "tris": self.clean["tri_count"] - 500,
             "measured_at": "2026-12-28T22:00:00Z", "textures": [[1024, 1024]], "meshes": 1,
             "materials": 2},
            {"asset_id": self.drifted["id"], "engine": "unity",
             "tris": int(self.drifted["tri_count"] * 1.8),
             "measured_at": "2026-12-28T22:05:00Z", "textures": [[2048, 2048]], "meshes": 1,
             "materials": 3},
        ]
        with open(path, "w", encoding="utf-8") as fh:
            for record in records:
                fh.write(json.dumps(record) + "\n")
        with contextlib.redirect_stdout(io.StringIO()):
            record_measurements.main(["--file", path, "--db", self.db])
        return path

    def test_stats_and_nodes_reflect_the_measurements(self):
        self._record()
        payload = build_viz.build_payload(self.db)
        stats = payload["stats"]
        self.assertEqual(stats["assets"], 114)
        self.assertEqual(stats["imported"], 2)
        self.assertEqual(stats["unmeasured"], 25)
        self.assertEqual(stats["not_imported"], 87)
        self.assertEqual(stats["drifted"], 1)

        by_id = {n["id"]: n for n in payload["nodes"] if n["type"] == "asset"}
        clean = by_id[self.clean["id"]]
        self.assertEqual(clean["import_state"], "imported")
        self.assertEqual(clean["measured_tris"], self.clean["tri_count"] - 500)
        self.assertEqual(clean["measured_engine"], "unity")
        self.assertAlmostEqual(clean["drift"], 1.0, places=2)

        drifted = by_id[self.drifted["id"]]
        self.assertEqual(drifted["import_state"], "imported")
        self.assertGreater(drifted["drift"], 1.15)

        unmeasured = [n for n in payload["nodes"]
                      if n["type"] == "asset" and n["import_state"] == "unmeasured"]
        self.assertEqual(len(unmeasured), 25)

    def test_render_inlines_the_payload_and_leaves_no_placeholder(self):
        self._record()
        payload = build_viz.build_payload(self.db)
        html = build_viz.render(payload)
        self.assertNotIn("__ASSETGRAPH_DATA__", html)
        self.assertIn('"imported":2', html.replace(" ", ""))
        self.assertIn("import_state", html)

    def test_without_measurements_every_asset_is_unimported(self):
        payload = build_viz.build_payload(self.db)
        self.assertEqual(payload["stats"]["imported"], 0)
        self.assertEqual(payload["stats"]["not_imported"], 89)
        self.assertEqual(payload["stats"]["drifted"], 0)


if __name__ == "__main__":
    unittest.main()
