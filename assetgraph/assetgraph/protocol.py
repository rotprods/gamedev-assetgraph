"""JSON-RPC 2.0 over stdio: the transport half of MCP.

One JSON object per line on stdin, one per line on stdout, nothing else on stdout
ever (logs go to stderr). No batch support: the MCP stdio transport does not need
it and a batch adds failure modes for one-in-flight CLI clients.
"""
import json
import sys
import traceback

# JSON-RPC error codes used by this server.
PARSE_ERROR = -32700
INVALID_REQUEST = -32600
METHOD_NOT_FOUND = -32601
INVALID_PARAMS = -32602
INTERNAL_ERROR = -32603
RESOURCE_NOT_FOUND = -32002


class RpcError(Exception):
    """Raised by a handler to answer with a JSON-RPC error object."""

    def __init__(self, code, message, data=None):
        super().__init__(message)
        self.code = code
        self.message = message
        self.data = data

    def to_dict(self):
        err = {"code": self.code, "message": self.message}
        if self.data is not None:
            err["data"] = self.data
        return err


class Transport:
    """Reads newline-delimited JSON-RPC messages and writes replies."""

    def __init__(self, stdin=None, stdout=None):
        self.stdin = stdin if stdin is not None else sys.stdin
        self.stdout = stdout if stdout is not None else sys.stdout

    def read(self):
        """Yield parsed messages, skipping blank lines. Raises nothing: bad JSON
        is yielded as a `ParseFailure` so the loop can answer -32700."""
        for line in self.stdin:
            line = line.strip()
            if not line:
                continue
            try:
                yield json.loads(line)
            except json.JSONDecodeError as exc:
                yield ParseFailure(str(exc))

    def write(self, payload):
        self.stdout.write(json.dumps(payload, ensure_ascii=False, separators=(",", ":")) + "\n")
        self.stdout.flush()


class ParseFailure:
    def __init__(self, detail):
        self.detail = detail


def success(msg_id, result):
    return {"jsonrpc": "2.0", "id": msg_id, "result": result}


def failure(msg_id, err):
    return {"jsonrpc": "2.0", "id": msg_id, "error": err.to_dict() if isinstance(err, RpcError) else err}


def serve(dispatch, transport=None, on_error=None):
    """Run the message loop. `dispatch(method, params)` returns a result dict or
    raises RpcError. Returns the number of messages handled (used by tests)."""
    transport = transport or Transport()
    handled = 0
    for message in transport.read():
        if isinstance(message, ParseFailure):
            transport.write(failure(None, RpcError(PARSE_ERROR, "Parse error", message.detail)))
            handled += 1
            continue
        if not isinstance(message, dict) or message.get("jsonrpc") != "2.0":
            transport.write(failure(None, RpcError(INVALID_REQUEST, "Invalid Request")))
            handled += 1
            continue

        method = message.get("method")
        msg_id = message.get("id")
        is_notification = "id" not in message

        if not isinstance(method, str):
            if not is_notification:
                transport.write(failure(msg_id, RpcError(INVALID_REQUEST, "Missing method")))
            handled += 1
            continue

        try:
            result = dispatch(method, message.get("params") or {})
            if not is_notification:
                transport.write(success(msg_id, result))
        except RpcError as err:
            if not is_notification:
                transport.write(failure(msg_id, err))
        except Exception as exc:  # never leak a stack trace to the client
            if on_error:
                on_error(exc)
            if not is_notification:
                transport.write(failure(msg_id, RpcError(
                    INTERNAL_ERROR, "Internal error", "%s: %s" % (type(exc).__name__, exc))))
        handled += 1
    return handled


def describe_error(exc):
    return "".join(traceback.format_exception_only(type(exc), exc)).strip()
