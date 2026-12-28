"""End-to-end: spawn the real process, speak MCP over stdio, read the real answers.

This is the test that proves the server works as an MCP server and not just as a
library: nothing is imported in-process except json for parsing the replies.
"""
import json
import os
import subprocess
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DB = os.path.join(ROOT, "data", "catalog.sqlite")


class E2ETests(unittest.TestCase):
    def _session(self, requests, timeout=90):
        payload = "\n".join(json.dumps(r) for r in requests) + "\n"
        proc = subprocess.run(
            [sys.executable, "-m", "assetgraph", "--catalog", DB],
            cwd=ROOT, input=payload, capture_output=True, text=True, timeout=timeout)
        self.assertEqual(proc.returncode, 0, proc.stderr[-2000:])
        lines = [l for l in proc.stdout.splitlines() if l.strip()]
        replies = []
        for line in lines:
            try:
                replies.append(json.loads(line))
            except json.JSONDecodeError:
                self.fail("non-JSON on stdout (MCP stream purity): %r" % line[:200])
        return proc, replies

    def test_full_handshake_and_every_primitive(self):
        requests = [
            {"jsonrpc": "2.0", "id": 1, "method": "initialize",
             "params": {"protocolVersion": "2025-06-18", "clientInfo": {"name": "e2e", "version": "0"},
                        "capabilities": {}}},
            {"jsonrpc": "2.0", "method": "notifications/initialized"},
            {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
            {"jsonrpc": "2.0", "id": 3, "method": "tools/call",
             "params": {"name": "assetgraph-fits-usecase",
                        "arguments": {"usecase": "racing-level-kitbash", "engine": "godot", "limit": 2}}},
            {"jsonrpc": "2.0", "id": 4, "method": "resources/templates/list"},
            {"jsonrpc": "2.0", "id": 5, "method": "resources/read", "params": {"uri": "catalog://stats"}},
            {"jsonrpc": "2.0", "id": 6, "method": "prompts/list"},
            {"jsonrpc": "2.0", "id": 7, "method": "prompts/get",
             "params": {"name": "assetgraph-license-audit", "arguments": {"shipping": "asset_pack"}}},
            {"jsonrpc": "2.0", "id": 8, "method": "ping"},
        ]
        proc, replies = self._session(requests)
        by_id = {r.get("id"): r for r in replies if r.get("id") is not None}

        self.assertEqual(by_id[1]["result"]["protocolVersion"], "2025-06-18")
        self.assertEqual(by_id[1]["result"]["serverInfo"]["name"], "assetgraph-mcp")
        self.assertIn("instructions", by_id[1]["result"])

        tools = [t["name"] for t in by_id[2]["result"]["tools"]]
        self.assertEqual(len(tools), 6)
        self.assertIn("assetgraph-check-constraints", tools)

        structured = by_id[3]["result"]["structuredContent"]
        self.assertEqual(by_id[3]["result"]["isError"], False)
        self.assertTrue(structured["items"])
        self.assertIn("use_case", structured)
        self.assertEqual(by_id[3]["result"]["content"][0]["type"], "text")

        templates = [t["uriTemplate"] for t in by_id[4]["result"]["resourceTemplates"]]
        self.assertIn("asset://{slug}", templates)

        stats = json.loads(by_id[5]["result"]["contents"][0]["text"])
        self.assertEqual(stats["status"]["counts"]["assets"], 114)

        self.assertEqual(len(by_id[6]["result"]["prompts"]), 3)
        audit = by_id[7]["result"]["messages"][0]["content"]["text"]
        self.assertIn("asset_pack", audit)
        self.assertIn("trademark", audit.lower())

        self.assertEqual(by_id[8]["result"], {})
        # the initialized notification must not produce a reply
        self.assertEqual(len([r for r in replies if r.get("id") is None]), 0)
        self.assertEqual(len(replies), 8)

    def test_tool_error_is_a_jsonrpc_error_not_a_crash(self):
        requests = [
            {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}},
            {"jsonrpc": "2.0", "id": 2, "method": "tools/call",
             "params": {"name": "assetgraph-fits-usecase", "arguments": {"usecase": "no-such-thing"}}},
            {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "nope", "arguments": {}}},
            {"jsonrpc": "2.0", "id": 4, "method": "ping"},
        ]
        proc, replies = self._session(requests)
        by_id = {r.get("id"): r for r in replies}
        self.assertEqual(by_id[2]["error"]["code"], -32602)
        self.assertIn("available", by_id[2]["error"]["data"])
        self.assertEqual(by_id[3]["error"]["code"], -32602)
        self.assertIn("result", by_id[4])   # the server is still alive after two errors

    def test_selftest_cli_exits_zero(self):
        proc = subprocess.run([sys.executable, "-m", "assetgraph", "--catalog", DB, "--selftest"],
                              cwd=ROOT, capture_output=True, text=True, timeout=90)
        self.assertEqual(proc.returncode, 0, proc.stderr[-1000:])
        report = json.loads(proc.stdout)
        self.assertTrue(report["status"]["ok"])
        self.assertEqual(len(report["tools"]), 6)
        self.assertTrue(report["sample_search"]["items"])

    def test_missing_catalogue_fails_with_a_clear_message(self):
        proc = subprocess.run([sys.executable, "-m", "assetgraph", "--catalog", "/nonexistent/x.sqlite"],
                              cwd=ROOT, input="", capture_output=True, text=True, timeout=60)
        self.assertEqual(proc.returncode, 2)
        self.assertIn("catalog not found", proc.stderr)


if __name__ == "__main__":
    unittest.main()
