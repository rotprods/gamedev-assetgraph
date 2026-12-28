"""Wires the transport, the tools, the resources and the prompts into one server."""
import json
import sys

from . import PROTOCOL_VERSION, SERVER_NAME, SUPPORTED_PROTOCOL_VERSIONS, __version__
from . import prompts as prompts_mod
from . import resources as resources_mod
from . import tools as tools_mod
from .protocol import RpcError, METHOD_NOT_FOUND, INVALID_PARAMS, serve
from .catalog import Catalog

INSTRUCTIONS = (
    "This server answers which free game asset fits a scene, and how it may be used. It is read-only: it "
    "never imports, downloads or edits anything. Six tools: assetgraph-search (ranked search), "
    "assetgraph-fits-usecase (candidates for a use case, with exclusions and reasons), "
    "assetgraph-neighbors (graph walk), assetgraph-similar (swap candidates), "
    "assetgraph-check-constraints (poly/format/licence/texture gate before import), assetgraph-status "
    "(health and invariants). Resources: asset://<slug>, asset://<slug>/license, asset://<slug>/provenance, "
    "usecase://<slug>, graph://schema, catalog://stats. Prompts: assetgraph-prototype-racing-level, "
    "assetgraph-fps-kitbash, assetgraph-license-audit. Asset ids come from the graph only, never from "
    "memory; a NULL triangle count means the source publishes none, so report it as unmeasured instead of "
    "assuming it fits a budget."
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
        if method == "logging/setLevel":
            return {}          # accepted and ignored: logs are stderr-local
        raise RpcError(METHOD_NOT_FOUND, "method not found: %s" % method)

    # -------------------------------------------------------------- handlers
    def initialize(self, params):
        requested = (params or {}).get("protocolVersion")
        version = requested if requested in SUPPORTED_PROTOCOL_VERSIONS else PROTOCOL_VERSION
        return {
            "protocolVersion": version,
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
        if not name:
            raise RpcError(INVALID_PARAMS, "tools/call requires a name")
        args = params.get("arguments") or {}
        payload = tools_mod.call(self.catalog, name, args)
        text = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
        return {
            "content": [{"type": "text", "text": text}],
            "structuredContent": payload,
            "isError": False,
        }

    def resources_read(self, params):
        uri = (params or {}).get("uri")
        if not uri:
            raise RpcError(INVALID_PARAMS, "resources/read requires a uri")
        payload = resources_mod.read(self.catalog, uri)
        return {"contents": [{
            "uri": uri,
            "mimeType": resources_mod.MIME,
            "text": json.dumps(payload, ensure_ascii=False, separators=(",", ":")),
        }]}

    def prompts_get(self, params):
        name = (params or {}).get("name")
        if not name:
            raise RpcError(INVALID_PARAMS, "prompts/get requires a name")
        return prompts_mod.get(self.catalog, name, params.get("arguments") or {})

    # ------------------------------------------------------------------ run
    def run(self, transport=None):
        return serve(self.dispatch, transport,
                     on_error=lambda exc: print("assetgraph: %s" % exc, file=sys.stderr))
