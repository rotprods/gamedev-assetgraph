"""The static contract check must fail when the C# drifts, not just pass when it does not.

Each test mutates a copy of the Unity package and expects a specific failure, so the
checker itself is tested rather than trusted.
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PKG = os.path.join(ROOT, "unity", "Packages", "com.ivanmurzak.unity.mcp.assetgraph")
CHECKER = os.path.join(ROOT, "tools", "unity_contract_check.py")


def run_checker(pkg):
    proc = subprocess.run([sys.executable, CHECKER, "--pkg", pkg],
                          capture_output=True, text=True, timeout=120)
    try:
        report = json.loads(proc.stdout)
    except json.JSONDecodeError:
        report = {"failures": ["checker crashed: %s" % proc.stderr[-500:]]}
    return proc.returncode, report


class UnityContractTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp(prefix="assetgraph-contract-")

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def _copy(self, name):
        target = os.path.join(self.tmp, name)
        shutil.copytree(PKG, target)
        return target

    def test_the_shipped_package_passes(self):
        code, report = run_checker(PKG)
        self.assertEqual(code, 0, report["failures"])
        self.assertEqual(report["failures"], [])

    def test_a_wrong_tool_id_is_caught(self):
        pkg = self._copy("bad-id")
        path = os.path.join(pkg, "Editor", "Scripts", "Tool_AssetGraph.cs")
        with open(path, encoding="utf-8") as fh:
            text = fh.read()
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(text.replace('"assetgraph-candidates"', '"assetgraph-candidates-broken"'))
        code, report = run_checker(pkg)
        self.assertEqual(code, 1)
        self.assertTrue(any("tool ids are" in f for f in report["failures"]), report["failures"])

    def test_stale_generated_data_is_caught(self):
        pkg = self._copy("stale")
        path = os.path.join(pkg, "Runtime", "Generated", "AssetGraphCatalog.g.cs")
        with open(path, "a", encoding="utf-8") as fh:
            fh.write("\n// someone edited this by hand\n")
        code, report = run_checker(pkg)
        self.assertEqual(code, 1)
        self.assertTrue(any("stale" in f for f in report["failures"]), report["failures"])

    def test_settings_drift_is_caught(self):
        pkg = self._copy("settings")
        path = os.path.join(pkg, "Runtime", "Generated", "AssetGraphSettings.g.cs")
        with open(path, encoding="utf-8") as fh:
            text = fh.read()
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(text.replace("ConvertUnits = true,", "ConvertUnits = false,", 1))
        code, report = run_checker(pkg)
        self.assertEqual(code, 1)
        self.assertTrue(any("convert_units" in f for f in report["failures"]), report["failures"])

    def test_a_collision_with_the_stdio_server_is_caught(self):
        pkg = self._copy("collision")
        path = os.path.join(pkg, "Editor", "Scripts", "Tool_AssetGraph.cs")
        with open(path, encoding="utf-8") as fh:
            text = fh.read()
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(text.replace('"assetgraph-candidates"', '"assetgraph-search"'))
        code, report = run_checker(pkg)
        self.assertEqual(code, 1)
        self.assertTrue(any("collide" in f for f in report["failures"]), report["failures"])


if __name__ == "__main__":
    unittest.main()
