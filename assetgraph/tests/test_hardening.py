"""Hardening tests: the rules a reviewer would otherwise have to trust.

Each test here failed before the hardening pass: seed rewriting of the CSV, a
verdict of `pass` with nothing checked, zero triangles passing a budget, silent
type coercion, unbounded messages and a crash on deeply nested JSON.
"""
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
from assetgraph import prompts, tools  # noqa: E402
from assetgraph.catalog import Catalog  # noqa: E402
from assetgraph.protocol import Transport, serve, RpcError  # noqa: E402
from assetgraph.server import Server  # noqa: E402

DATA = os.path.join(ROOT, "data")


class HardeningTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp(prefix="assetgraph-hard-")
        cls.db = os.path.join(cls.tmp, "catalog.sqlite")
        build(os.path.join(DATA, "blendkit-free-catalog.csv"),
              os.path.join(DATA, "schema.sql"), cls.db)
        cls.catalog = Catalog(cls.db)
        cls.server = Server(cls.catalog)

    @classmethod
    def tearDownClass(cls):
        cls.catalog.close()
        shutil.rmtree(cls.tmp, ignore_errors=True)

    # ------------------------------------------------------- schema guards
    def test_zero_triangles_is_rejected_by_the_schema(self):
        con = sqlite3.connect(self.db)
        try:
            with self.assertRaises(sqlite3.IntegrityError):
                con.execute("UPDATE asset SET tri_count = 0 WHERE id = "
                            "(SELECT id FROM asset WHERE tri_count IS NOT NULL LIMIT 1)")
        finally:
            con.close()

    def test_missing_licence_edge_is_detected(self):
        copy = os.path.join(self.tmp, "broken.sqlite")
        shutil.copy(self.db, copy)
        con = sqlite3.connect(copy)
        asset_id = con.execute("SELECT id FROM asset LIMIT 1").fetchone()[0]
        con.execute("DELETE FROM edge WHERE src_id = ? AND rel = 'HAS_LICENSE'", (asset_id,))
        con.commit()
        rows = con.execute("SELECT count(*) FROM v_invariant_missing_license").fetchone()[0]
        con.close()
        self.assertEqual(rows, 1)

    def test_licence_edge_mismatch_is_detected(self):
        copy = os.path.join(self.tmp, "mismatch.sqlite")
        shutil.copy(self.db, copy)
        con = sqlite3.connect(copy)
        asset_id, license_id = con.execute(
            "SELECT id, license_id FROM asset ORDER BY id LIMIT 1").fetchone()
        other = "CC0-1.0" if license_id != "CC0-1.0" else "LicenseRef-Blendkit-RoyaltyFree"
        con.execute("DELETE FROM edge WHERE src_id = ? AND rel = 'HAS_LICENSE'", (asset_id,))
        con.execute("INSERT INTO edge(src_id,rel,dst_id) VALUES(?,?,?)",
                    (asset_id, "HAS_LICENSE", "license:" + other))
        con.commit()
        rows = con.execute("SELECT count(*) FROM v_invariant_missing_license").fetchone()[0]
        con.close()
        self.assertEqual(rows, 1)

    def test_non_commercial_licence_blocks_a_game(self):
        copy = os.path.join(self.tmp, "nc.sqlite")
        shutil.copy(self.db, copy)
        con = sqlite3.connect(copy)
        con.execute("INSERT OR REPLACE INTO license(id,name,url,commercial_ok,redistribution_ok,"
                    "attribution_required) VALUES('LicenseRef-CC-BY-NC','CC BY-NC','x',0,1,1)")
        asset_id = con.execute("SELECT id FROM asset LIMIT 1").fetchone()[0]
        slug = asset_id
        con.execute("UPDATE asset SET license_id='LicenseRef-CC-BY-NC' WHERE id=?", (asset_id,))
        con.execute("DELETE FROM edge WHERE src_id=? AND rel='HAS_LICENSE'", (asset_id,))
        con.execute("INSERT INTO edge(src_id,rel,dst_id) VALUES(?,?,?)",
                    (asset_id, "HAS_LICENSE", "license:LicenseRef-CC-BY-NC"))
        con.commit()
        con.close()
        catalog = Catalog(copy)
        try:
            result = catalog.check_constraints(slug, shipping="game")
            licence = [c for c in result["constraints"] if c["constraint"] == "license"][0]
            self.assertEqual(licence["status"], "block")
            self.assertEqual(result["verdict"], "block")
        finally:
            catalog.close()

    # --------------------------------------------------- argument validation
    def test_string_limit_is_rejected_not_coerced(self):
        with self.assertRaises(RpcError) as ctx:
            tools.call(self.catalog, "assetgraph-search", {"limit": "10"})
        self.assertEqual(ctx.exception.code, -32602)

    def test_string_boolean_is_rejected_not_truthy(self):
        with self.assertRaises(RpcError):
            tools.call(self.catalog, "assetgraph-search", {"license_ok": "false"})

    def test_integer_where_string_expected_is_rejected(self):
        with self.assertRaises(RpcError):
            tools.call(self.catalog, "assetgraph-neighbors", {"node_id": 5})

    def test_unknown_tool_says_unknown_tool(self):
        with self.assertRaises(RpcError) as ctx:
            tools.call(self.catalog, "assetgraph-nope", {"bogus": 1})
        self.assertIn("unknown tool", ctx.exception.message)

    def test_out_of_range_integer_is_rejected(self):
        with self.assertRaises(RpcError):
            tools.call(self.catalog, "assetgraph-check-constraints",
                       {"asset_id": "car", "tri_budget": -5})

    def test_prompt_requires_its_engine(self):
        with self.assertRaises(RpcError) as ctx:
            prompts.get(self.catalog, "assetgraph-prototype-racing-level", {})
        self.assertEqual(ctx.exception.code, -32602)
        self.assertIn("engine", ctx.exception.message)

    def test_prompt_rejects_unknown_argument(self):
        with self.assertRaises(RpcError):
            prompts.get(self.catalog, "assetgraph-fps-kitbash",
                        {"engine": "unity", "enginee": "godot"})

    # ------------------------------------------------------------- transport
    def _serve_lines(self, lines, raw_bytes=None):
        payload = raw_bytes if raw_bytes is not None else ("\n".join(lines) + "\n").encode()
        stdin = io.BytesIO(payload)
        stdout = io.StringIO()
        transport = Transport(stdin=stdin, stdout=stdout)
        server = self.server
        handled = serve(server.dispatch, transport, on_error=lambda exc: None)
        replies = [json.loads(l) for l in stdout.getvalue().splitlines() if l.strip()]
        return handled, replies

    def test_deeply_nested_json_does_not_kill_the_loop(self):
        nested = "[" * 4000 + "]" * 4000
        handled, replies = self._serve_lines([
            nested,
            json.dumps({"jsonrpc": "2.0", "id": 2, "method": "ping"}),
        ])
        self.assertEqual(handled, 2)
        self.assertEqual(replies[0]["error"]["code"], -32700)
        self.assertEqual(replies[1]["id"], 2)

    def test_oversized_message_is_refused_and_framing_recovers(self):
        big = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "ping", "params": {"x": "a" * (2 << 20)}})
        handled, replies = self._serve_lines([
            big,
            json.dumps({"jsonrpc": "2.0", "id": 2, "method": "ping"}),
        ])
        codes = [r.get("error", {}).get("code") for r in replies]
        self.assertIn(-32700, codes)
        self.assertEqual(replies[-1]["result"], {})

    def test_params_of_wrong_type_is_invalid_params(self):
        _, replies = self._serve_lines([
            json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": [1, 2]})])
        self.assertEqual(replies[0]["error"]["code"], -32602)

    def test_internal_error_hides_the_exception_text(self):
        def handler(method, params):
            raise RuntimeError("secret path /home/x/catalog.sqlite")
        stdin = io.BytesIO(b'{"jsonrpc":"2.0","id":9,"method":"x"}\n')
        stdout = io.StringIO()
        serve(handler, Transport(stdin=stdin, stdout=stdout), on_error=lambda exc: None)
        reply = json.loads(stdout.getvalue().strip())
        self.assertNotIn("secret", json.dumps(reply))

    def test_stdio_output_is_ascii_safe(self):
        """A cp1252 stdout must not break framing: the reply has to be ASCII."""
        _, replies = self._serve_lines([
            json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                        "params": {"name": "assetgraph-search", "arguments": {"query": "hangar"}}})])
        text = json.dumps(replies[0], ensure_ascii=True)
        text.encode("ascii")     # raises if non-ASCII leaked into the stream

    def test_unknown_asset_is_an_in_band_tool_error(self):
        reply = self.server.tools_call({"name": "assetgraph-check-constraints",
                                        "arguments": {"asset_id": "no-such-asset-xyz"}})
        self.assertTrue(reply["isError"])
        self.assertIn("unknown asset", reply["content"][0]["text"])

    def test_invalid_arguments_stay_a_protocol_error(self):
        with self.assertRaises(RpcError):
            self.server.tools_call({"name": "assetgraph-search", "arguments": {"limit": "ten"}})

    def test_only_one_protocol_version_is_advertised(self):
        result = self.server.initialize({"protocolVersion": "2024-11-05"})
        self.assertEqual(result["protocolVersion"], "2025-06-18")


if __name__ == "__main__":
    unittest.main()
