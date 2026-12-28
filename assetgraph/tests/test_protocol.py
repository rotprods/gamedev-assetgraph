"""Protocol-level tests: framing, error codes, notifications, no reply leaks."""
import io
import json
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from assetgraph.protocol import Transport, serve, RpcError  # noqa: E402


class ProtocolTests(unittest.TestCase):
    def _run(self, lines, handler):
        stdin = io.StringIO("\n".join(lines) + "\n")
        stdout = io.StringIO()
        transport = Transport(stdin=stdin, stdout=stdout)
        handled = serve(handler, transport)
        out = [json.loads(l) for l in stdout.getvalue().splitlines() if l.strip()]
        return handled, out

    def test_success_echoes_id(self):
        handled, out = self._run(['{"jsonrpc":"2.0","id":7,"method":"ping"}'],
                                 lambda m, p: {"ok": True})
        self.assertEqual(handled, 1)
        self.assertEqual(out, [{"jsonrpc": "2.0", "id": 7, "result": {"ok": True}}])

    def test_parse_error_is_32700_with_null_id(self):
        _, out = self._run(['{"jsonrpc": "2.0", "id": 1, oops'], lambda m, p: {})
        self.assertEqual(out[0]["error"]["code"], -32700)
        self.assertIsNone(out[0]["id"])

    def test_notification_gets_no_reply(self):
        handled, out = self._run(['{"jsonrpc":"2.0","method":"notifications/initialized"}'],
                                 lambda m, p: {})
        self.assertEqual(handled, 1)
        self.assertEqual(out, [])

    def test_unknown_method_maps_to_rpc_error(self):
        def handler(method, params):
            raise RpcError(-32601, "method not found: %s" % method)
        _, out = self._run(['{"jsonrpc":"2.0","id":2,"method":"nope"}'], handler)
        self.assertEqual(out[0]["error"]["code"], -32601)

    def test_handler_exception_does_not_leak_a_traceback(self):
        def handler(method, params):
            raise ValueError("boom")
        _, out = self._run(['{"jsonrpc":"2.0","id":3,"method":"x"}'], handler)
        self.assertEqual(out[0]["error"]["code"], -32603)
        self.assertNotIn("Traceback", json.dumps(out[0]))

    def test_invalid_request_without_jsonrpc(self):
        _, out = self._run(['{"id":4,"method":"ping"}'], lambda m, p: {})
        self.assertEqual(out[0]["error"]["code"], -32600)

    def test_multiple_messages_in_order(self):
        _, out = self._run([
            '{"jsonrpc":"2.0","id":1,"method":"a"}',
            '{"jsonrpc":"2.0","id":2,"method":"b"}',
        ], lambda m, p: {"m": m})
        self.assertEqual([o["id"] for o in out], [1, 2])
        self.assertEqual([o["result"]["m"] for o in out], ["a", "b"])

    def test_blank_lines_are_ignored(self):
        handled, out = self._run(["\n", '{"jsonrpc":"2.0","id":9,"method":"ping"}', "  "],
                                 lambda m, p: {})
        self.assertEqual(handled, 1)
        self.assertEqual(len(out), 1)


if __name__ == "__main__":
    unittest.main()
