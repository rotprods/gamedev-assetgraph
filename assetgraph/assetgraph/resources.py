"""Resources: stable, addressable, read-only JSON.

Two concrete resources are listed; the per-asset and per-use-case ones are
parameterised templates so `resources/list` never returns 114 URIs.

`read()` returns `(canonical_uri, payload)` — the canonical form is what a client
caches on, so `asset://Bmw-E30-Car-abc/` and `asset://bmw-e30-car-abc` collapse to
one key.
"""
import urllib.parse

from .protocol import RpcError, RESOURCE_NOT_FOUND

MIME = "application/json"

STATIC_RESOURCES = [
    {
        "uri": "graph://schema", "name": "graph-schema", "title": "Graph schema",
        "description": "Node and edge types with live counts, the family list, verdict ranks and invariants.",
        "mimeType": MIME,
    },
    {
        "uri": "catalog://stats", "name": "catalog-stats", "title": "Catalogue statistics",
        "description": "Assets per family, per licence and per type, format coverage, triangle spread, health.",
        "mimeType": MIME,
    },
]

TEMPLATES = [
    {
        "uriTemplate": "asset://{slug}", "name": "asset", "title": "One asset",
        "description": "Name, family, tris, dimensions, formats, licence, access, engine handoff, "
                       "use-case scores.",
        "mimeType": MIME,
    },
    {
        "uriTemplate": "asset://{slug}/license", "name": "asset-license", "title": "Asset licence",
        "description": "Licence id and flags, the shipping rules that follow from it, and the licence edge.",
        "mimeType": MIME,
    },
    {
        "uriTemplate": "asset://{slug}/provenance", "name": "asset-provenance", "title": "Asset provenance",
        "description": "Source id, page, snapshot hash, fetch time, parser version, version log.",
        "mimeType": MIME,
    },
    {
        "uriTemplate": "usecase://{slug}", "name": "use-case", "title": "One use case",
        "description": "Goal, tri budget, formats and the ranked members of the use case.",
        "mimeType": MIME,
    },
]


def _clean(raw):
    return urllib.parse.unquote(raw or "").strip().strip("/")


def read(catalog, uri):
    """Resolve a resource URI to (canonical_uri, payload)."""
    if not isinstance(uri, str) or not uri:
        raise RpcError(RESOURCE_NOT_FOUND, "empty resource URI")

    if uri == "graph://schema":
        return uri, catalog.graph_schema()
    if uri == "catalog://stats":
        return uri, catalog.stats_resource()

    if uri.startswith("asset://"):
        rest = _clean(uri[len("asset://"):])
        if not rest:
            raise RpcError(RESOURCE_NOT_FOUND, "empty asset URI")
        if rest.lower().endswith("/license"):
            row = catalog._resolve(_clean(rest[: -len("/license")]))
            slug = row["id"].split(":", 1)[-1]
            return "asset://%s/license" % slug, catalog.license_resource(row["id"])
        if rest.lower().endswith("/provenance"):
            row = catalog._resolve(_clean(rest[: -len("/provenance")]))
            slug = row["id"].split(":", 1)[-1]
            return "asset://%s/provenance" % slug, catalog.provenance_resource(row["id"])
        row = catalog._resolve(rest)
        slug = row["id"].split(":", 1)[-1]
        return "asset://%s" % slug, catalog.asset_resource(row["id"])

    if uri.startswith("usecase://"):
        name = _clean(uri[len("usecase://"):])
        if not name:
            raise RpcError(RESOURCE_NOT_FOUND, "empty use case URI")
        payload = catalog.usecase_resource(name)
        return "usecase://%s" % payload["name"], payload

    raise RpcError(RESOURCE_NOT_FOUND, "unknown resource: %s" % uri[:80],
                   {"templates": [t["uriTemplate"] for t in TEMPLATES]})
