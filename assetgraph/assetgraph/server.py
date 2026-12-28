"""Wires the transport, the tools, the resources and the prompts into one server."""
import json
import sys

from . import PROTOCOL_VERSION, SERVER_NAME, SUPPORTED_PROTOCOL_VERSIONS, __version__
from . import prompts as prompts_mod
from . import resources as resources_mod
from . import tools as tools_mod
from .protocol import RpcError, METHOD_NOT_FOUND, INVALID_PARAMS, RESOURCE_NOT_FOUND, serve
from .catalog import Catalog

INSTRUCTIONS = (
    "This server answers which free game asset fits a scene, and how it may be used. It is read-only: it "
    "never imports, downloads or edits anything. Six tools: assetgraph-search (ranked search), "
    "assetgraph-fits-usecase (candidates for a use case, with exclusions and reasons), "
    "assetgraph-neighbors (graph walk), assetgraph-similar (swap candidates), "
    "assetgraph-check-constraints (gate before import: pass, warn, unmeasured, block or incomplete), "
    "assetgraph-status (health and invariants). Resources: asset://<slug>, asset://<slug>/license, "
    "asset://<slug>/provenance, usecase://<name>, graph://schema, catalog://stats. Prompts: "
    "assetgraph-prototype-racing-level, assetgraph-fps-kitbash, assetgraph-license-audit. Asset ids come "
    "from the graph only, never from memory. `unmeasured` means the source publishes no number: report it "
    "as unknown instead of assuming it fits. `incomplete` means you supplied no constraint to check."
)


class Server:
    def __init__(self, catalog):
        self.catalog = catalog

    # ------------------------------------------------------------- dispatch
    def dispatch(self, method, params):
        if method == "initialize":
            return self.initialize(params)
        if method in ("notifications/initialized", "initialized"):
            return {}          # notification: the transport never writes a reply
        if method == "ping":
            return {}
        if method == "tools/list":
            return {"tools": tools_mod.TOOLS}
        if method == "tools/call":
            return self.tools_call(params)
        if method == "resources/list":
            return {"resources": resources_mod.STATIC_RESOURCES}
        if method == "resources/templates/list":
            return {"resourceTemplates": resources_mod.TEMPLATES}
        if method == "resources/read":
            return self.resources_read(params)
        if method == "prompts/list":
            return {"prompts": prompts_mod.PROMPTS}
        if method == "prompts/get":
            return self.prompts_get(params)
        raise RpcError(METHOD_NOT_FOUND, "method not found: %s" % method)

    # -------------------------------------------------------------- handlers
    def initialize(self, params):
        requested = (params or {}).get("protocolVersion")
        # The server implements exactly one revision; a client asking for another gets
        # the supported one back and may disconnect if it cannot use it.
        return {
            "protocolVersion": PROTOCOL_VERSION,
            "capabilities": {
                "tools": {"listChanged": False},
                "resources": {"subscribe": False, "listChanged": False},
                "prompts": {"listChanged": False},
            },
            "serverInfo": {"name": SERVER_NAME, "version": __version__},
            "instructions": INSTRUCTIONS,
        }

    def tools_call(self, params):
        name = (params or {}).get("name")
        if not isinstance(name, str) or not name:
            raise RpcError(INVALID_PARAMS, "tools/call requires a name")
        args = params.get("arguments")
        if args is None:
            args = {}
        try:
            payload = tools_mod.call(self.catalog, name, args)
        except RpcError as err:
            if err.code == INVALID_PARAMS:
                raise                      # the request itself is wrong: protocol error
            return self._tool_error(err)   # business failure: in-band, so the model can correct
        except (LookupError, ValueError, TypeError) as exc:
            return self._tool_error(RpcError(RESOURCE_NOT_FOUND, str(exc)))
        text = json.dumps(payload, ensure_ascii=True, separators=(",", ":"))
        return {"content": [{"type": "text", "text": text}],
                "structuredContent": payload, "isError": False}

    def _tool_error(self, err):
        return {"content": [{"type": "text", "text": err.message}],
                "structuredContent": {"error": err.message, "data": err.data},
                "isError": True}

    def resources_read(self, params):
        uri = (params or {}).get("uri")
        if not isinstance(uri, str) or not uri:
            raise RpcError(INVALID_PARAMS, "resources/read requires a uri")
        canonical, payload = resources_mod.read(self.catalog, uri)
        return {"contents": [{
            "uri": canonical,
            "mimeType": resources_mod.MIME,
            "text": json.dumps(payload, ensure_ascii=True, separators=(",", ":")),
        }]}

    def prompts_get(self, params):
        name = (params or {}).get("name")
        if not isinstance(name, str) or not name:
            raise RpcError(INVALID_PARAMS, "prompts/get requires a name")
        return prompts_mod.get(self.catalog, name, params.get("arguments") or {})

    # ------------------------------------------------------------------ run
    def run(self, transport=None):
        from .protocol import Transport
        return serve(self.dispatch, transport or Transport(),
                     on_error=lambda exc: print("assetgraph: %s" % type(exc).__name__, file=sys.stderr))
