"""JSON-RPC 2.0 over stdio: the transport half of MCP.

One JSON object per line on stdin, one per line on stdout, nothing else on stdout
ever (logs go to stderr). Two hard limits protect the process: a maximum line
length and no uncaught recursion from deeply nested JSON.
"""
import json
import sys

MAX_LINE_BYTES = 1 << 20          # 1 MiB: far above any legitimate MCP message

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


class ParseFailure:
    def __init__(self, detail):
        self.detail = detail


class Transport:
    """Reads newline-delimited JSON-RPC messages and writes replies."""

    def __init__(self, stdin=None, stdout=None, max_line_bytes=MAX_LINE_BYTES):
        self.stdin = stdin if stdin is not None else sys.stdin
        self.stdout = stdout if stdout is not None else sys.stdout
        self.max_line_bytes = max_line_bytes

    def read(self):
        """Yield parsed messages. A bad line becomes a ParseFailure, never an exception."""
        stream = getattr(self.stdin, "buffer", self.stdin)
        while True:
            try:
                raw = stream.readline(self.max_line_bytes + 1)
            except (ValueError, OSError):
                return
            if not raw:
                return
            if isinstance(raw, bytes):
                if len(raw) > self.max_line_bytes:
                    yield ParseFailure("message larger than %d bytes" % self.max_line_bytes)
                    # drain the rest of this oversized line so framing recovers
                    while raw and not raw.endswith(b"\n"):
                        raw = stream.readline(self.max_line_bytes + 1)
                    continue
                try:
                    text = raw.decode("utf-8")
                except UnicodeDecodeError as exc:
                    yield ParseFailure("invalid utf-8: %s" % exc)
                    continue
            else:
                text = raw
            text = text.strip()
            if not text:
                continue
            try:
                yield json.loads(text)
            except (json.JSONDecodeError, RecursionError, ValueError) as exc:
                yield ParseFailure(str(exc))

    def write(self, payload):
        try:
            line = json.dumps(payload, ensure_ascii=True, allow_nan=False,
                              separators=(",", ":"))
        except (TypeError, ValueError):
            line = json.dumps({"jsonrpc": "2.0", "id": None,
                               "error": {"code": INTERNAL_ERROR,
                                         "message": "Internal error"}})
        try:
            self.stdout.write(line + "\n")
            self.stdout.flush()
        except (BrokenPipeError, ValueError, OSError):
            raise SystemExit(0)


def success(msg_id, result):
    return {"jsonrpc": "2.0", "id": msg_id, "result": result}


def failure(msg_id, err):
    return {"jsonrpc": "2.0", "id": msg_id,
            "error": err.to_dict() if isinstance(err, RpcError) else err}


def serve(dispatch, transport=None, on_error=None):
    """Run the message loop. `dispatch(method, params)` returns a result or raises RpcError."""
    transport = transport or Transport()
    handled = 0
    try:
        messages = transport.read()
        for message in messages:
            if isinstance(message, ParseFailure):
                transport.write(failure(None, RpcError(PARSE_ERROR, "Parse error", message.detail)))
                handled += 1
                continue

            if (not isinstance(message, dict) or message.get("jsonrpc") != "2.0"
                    or not isinstance(message.get("method"), str)):
                transport.write(failure(
                    message.get("id") if isinstance(message, dict) else None,
                    RpcError(INVALID_REQUEST, "Invalid Request")))
                handled += 1
                continue

            params = message.get("params")
            if params is not None and not isinstance(params, dict):
                if "id" in message:
                    transport.write(failure(message["id"], RpcError(
                        INVALID_PARAMS, "params must be an object")))
                handled += 1
                continue

            msg_id = message.get("id")
            is_notification = "id" not in message
            try:
                result = dispatch(message["method"], params or {})
                if not is_notification:
                    transport.write(success(msg_id, result))
            except RpcError as err:
                if not is_notification:
                    transport.write(failure(msg_id, err))
            except Exception as exc:
                # detail goes to stderr only: an editor client must not see internals
                if on_error:
                    on_error(exc)
                if not is_notification:
                    transport.write(failure(msg_id, RpcError(
                        INTERNAL_ERROR, "Internal error", {"correlation": handled})))
            handled += 1
    except (RecursionError, MemoryError) as exc:
        if on_error:
            on_error(exc)
        transport.write(failure(None, RpcError(INTERNAL_ERROR, "Internal error")))
    return handled


def describe_error(exc):
    return "%s: %s" % (type(exc).__name__, exc)
