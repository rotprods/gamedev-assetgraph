"""Measurements coming back from the engine: they must outrank the catalogue claim.

The loop this closes: `assetgraph-verify-budget` measures 81234 triangles in Unity →
the record lands in the graph → the next gate answers with the measurement and says the
catalogue value is stale.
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
import record_measurements  # noqa: E402
from assetgraph.catalog import Catalog  # noqa: E402

DATA = os.path.join(ROOT, "data")


def run_tool(args):
    buffer = io.StringIO()
    with contextlib.redirect_stdout(buffer):
        code = record_measurements.main(args)
    return code, json.loads(buffer.getvalue() or "{}")


class MeasurementTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="assetgraph-measure-")
        self.db = os.path.join(self.tmp, "catalog.sqlite")
        build(os.path.join(DATA, "blendkit-free-catalog.csv"),
              os.path.join(DATA, "schema.sql"), self.db)
        con = sqlite3.connect(self.db)
        con.row_factory = sqlite3.Row
        self.row = con.execute(
            "SELECT id, name, tri_count FROM asset WHERE tri_count BETWEEN 50000 AND 290000 "
            "AND family = 'vehicle-hero' ORDER BY name LIMIT 1").fetchone()
        con.close()
        self.asset_id = self.row["id"]
        self.catalogue_tris = self.row["tri_count"]

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _file(self, records):
        path = os.path.join(self.tmp, "measurements.jsonl")
        with open(path, "w", encoding="utf-8") as fh:
            for record in records:
                fh.write(json.dumps(record) + "\n")
        return path

    def _record(self, **overrides):
        record = {"asset_id": self.asset_id, "engine": "unity", "tris": self.catalogue_tris - 1000,
                  "measured_at": "2026-12-28T21:40:00Z", "materials": 3, "meshes": 1,
                  "textures": [[2048, 2048]], "project": "TestGame",
                  "unity_version": "6000.0.23f1"}
        record.update(overrides)
        return record

    # ------------------------------------------------------------------ write
    def test_a_record_becomes_a_node_and_an_edge(self):
        code, report = run_tool(["--file", self._file([self._record()]), "--db", self.db])
        self.assertEqual(code, 0)
        self.assertEqual(report["written"], 1)
        con = sqlite3.connect(self.db)
        nodes = con.execute("SELECT count(*) FROM node WHERE type='measurement'").fetchone()[0]
        edges = con.execute("SELECT count(*) FROM edge WHERE rel='MEASURED_AS'").fetchone()[0]
        props = json.loads(con.execute(
            "SELECT props_json FROM edge WHERE rel='MEASURED_AS' LIMIT 1").fetchone()[0])
        con.close()
        self.assertEqual((nodes, edges), (1, 1))
        self.assertEqual(props["tris"], self.catalogue_tris - 1000)
        self.assertEqual(props["engine"], "unity")
        self.assertEqual(props["textures"], [[2048, 2048]])

    def test_re_running_the_same_file_is_a_no_op(self):
        path = self._file([self._record()])
        run_tool(["--file", path, "--db", self.db])
        run_tool(["--file", path, "--db", self.db])
        con = sqlite3.connect(self.db)
        edges = con.execute("SELECT count(*) FROM edge WHERE rel='MEASURED_AS'").fetchone()[0]
        con.close()
        self.assertEqual(edges, 1)

    def test_two_different_measurements_keep_history_and_the_newest_wins(self):
        older = self._record(tris=self.catalogue_tris, measured_at="2026-12-01T10:00:00Z")
        newer = self._record(tris=self.catalogue_tris - 2000, measured_at="2026-12-28T21:40:00Z")
        run_tool(["--file", self._file([older, newer]), "--db", self.db])
        catalog = Catalog(self.db)
        try:
            latest = catalog._latest_measurement(self.asset_id)
            self.assertEqual(int(latest["tris"]), self.catalogue_tris - 2000)
            self.assertEqual(latest["measured_at"], "2026-12-28T21:40:00Z")
        finally:
            catalog.close()

    def test_a_json_array_is_accepted_too(self):
        path = os.path.join(self.tmp, "array.json")
        with open(path, "w", encoding="utf-8") as fh:
            json.dump([self._record()], fh)
        code, report = run_tool(["--file", path, "--db", self.db])
        self.assertEqual(code, 0)
        self.assertEqual(report["written"], 1)

    # -------------------------------------------------------------- validate
    def test_zero_triangles_is_rejected_and_nothing_is_written(self):
        code, report = run_tool(["--file", self._file([self._record(tris=0)]), "--db", self.db])
        self.assertEqual(code, 2)
        self.assertIn("zero is not a measurement", " ".join(report["errors"]))
        con = sqlite3.connect(self.db)
        self.assertEqual(con.execute(
            "SELECT count(*) FROM edge WHERE rel='MEASURED_AS'").fetchone()[0], 0)
        con.close()

    def test_unknown_asset_is_rejected(self):
        code, report = run_tool(["--file", self._file([self._record(asset_id="asset:nope")]),
                                 "--db", self.db])
        self.assertEqual(code, 2)
        self.assertIn("unknown asset", " ".join(report["errors"]))

    def test_bad_timestamp_and_engine_are_rejected(self):
        for override in ({"measured_at": "yesterday"}, {"engine": "cryengine"}):
            code, report = run_tool(["--file", self._file([self._record(**override)]), "--db", self.db])
            self.assertEqual(code, 2, override)
            self.assertTrue(report["errors"])

    def test_dry_run_writes_nothing(self):
        code, report = run_tool(["--file", self._file([self._record()]), "--db", self.db, "--dry-run"])
        self.assertEqual(code, 0)
        self.assertTrue(report["dry_run"])
        con = sqlite3.connect(self.db)
        self.assertEqual(con.execute(
            "SELECT count(*) FROM edge WHERE rel='MEASURED_AS'").fetchone()[0], 0)
        con.close()

    # ------------------------------------------------------------ the payoff
    def test_the_gate_prefers_the_measured_value(self):
        measured = self.catalogue_tris - 40000
        budget = self.catalogue_tris - 20000     # over the measurement, under the claim
        catalog = Catalog(self.db)
        try:
            before = catalog.check_constraints(self.asset_id, tri_budget=budget)
            self.assertEqual(before["verdict"], "warn")
            self.assertIn("not measured", before["constraints"][-1]["note"])

            run_tool(["--file", self._file([self._record(tris=measured)]), "--db", self.db])
            after = catalog.check_constraints(self.asset_id, tri_budget=budget)
            poly = [c for c in after["constraints"] if c["constraint"] == "poly_budget"][0]
            self.assertEqual(poly["measured"], measured)
            self.assertEqual(poly["status"], "pass")
            self.assertIn("measured in unity", poly["note"])
            self.assertEqual(after["verdict"], "pass")
            self.assertEqual(after["asset"]["measured_tris"], measured)
        finally:
            catalog.close()

    def test_the_gate_says_the_catalogue_is_stale(self):
        measured = int(self.catalogue_tris * 1.5)
        run_tool(["--file", self._file([self._record(tris=measured)]), "--db", self.db])
        catalog = Catalog(self.db)
        try:
            result = catalog.check_constraints(self.asset_id, tri_budget=10 ** 7)
            poly = [c for c in result["constraints"] if c["constraint"] == "poly_budget"][0]
            self.assertIn("stale", poly["note"])
            resource = catalog.asset_resource(self.asset_id)
            self.assertIsNotNone(resource["measured"])
            self.assertEqual(resource["measured"]["tris"], measured)
            self.assertGreater(resource["measured"]["drift"], 1.15)
            status = catalog.status()
            self.assertEqual(status["counts"]["measurements"], 1)
            self.assertEqual(status["counts"]["measured_assets"], 1)
        finally:
            catalog.close()

    def test_a_measurement_rescues_an_unmeasured_asset(self):
        con = sqlite3.connect(self.db)
        row = con.execute("SELECT id FROM asset WHERE tri_count IS NULL AND type='model' LIMIT 1").fetchone()
        con.close()
        asset_id = row[0]
        catalog = Catalog(self.db)
        try:
            before = catalog.check_constraints(asset_id, tri_budget=200000)
            self.assertEqual([c for c in before["constraints"]
                              if c["constraint"] == "poly_budget"][0]["status"], "unmeasured")
            run_tool(["--file", self._file([self._record(asset_id=asset_id, tris=12345)]),
                      "--db", self.db])
            after = catalog.check_constraints(asset_id, tri_budget=200000)
            poly = [c for c in after["constraints"] if c["constraint"] == "poly_budget"][0]
            self.assertEqual((poly["status"], poly["measured"]), ("pass", 12345))
        finally:
            catalog.close()

    # ------------------------------------------------------------- migration
    def test_a_v1_catalogue_is_refused_with_a_clear_message(self):
        con = sqlite3.connect(self.db)
        con.execute("UPDATE meta SET value='1' WHERE key='schema_version'")
        con.commit()
        con.close()
        with self.assertRaises(ValueError) as ctx:
            Catalog(self.db)
        self.assertIn("not supported", str(ctx.exception))
        with self.assertRaises(SystemExit):
            record_measurements.main(["--file", self._file([self._record()]), "--db", self.db])


if __name__ == "__main__":
    unittest.main()
