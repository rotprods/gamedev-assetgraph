"""Resources: stable, addressable, read-only JSON.

Two concrete resources are listed; the per-asset and per-use-case ones are
parameterised templates so `resources/list` never returns 114 URIs.
"""
from .protocol import RpcError, RESOURCE_NOT_FOUND

MIME = "application/json"

STATIC_RESOURCES = [
    {
        "uri": "graph://schema",
        "name": "graph-schema",
        "title": "Graph schema",
        "description": "Node and edge types with live counts, the family list and the integrity invariants.",
        "mimeType": MIME,
    },
    {
        "uri": "catalog://stats",
        "name": "catalog-stats",
        "title": "Catalogue statistics",
        "description": "Assets per family, per licence and per type, format coverage, triangle-count spread, health.",
        "mimeType": MIME,
    },
]

TEMPLATES = [
    {
        "uriTemplate": "asset://{slug}",
        "name": "asset",
        "title": "One asset",
        "description": "Name, family, tris, dimensions, formats, licence, engine handoff, use-case scores.",
        "mimeType": MIME,
    },
    {
        "uriTemplate": "asset://{slug}/license",
        "name": "asset-license",
        "title": "Asset licence",
        "description": "Licence id and flags, the shipping rules that follow from it, and the licence edge.",
        "mimeType": MIME,
    },
    {
        "uriTemplate": "asset://{slug}/provenance",
        "name": "asset-provenance",
        "title": "Asset provenance",
        "description": "Source id, snapshot hash, fetch time, parser version and the version log.",
        "mimeType": MIME,
    },
    {
        "uriTemplate": "usecase://{slug}",
        "name": "use-case",
        "title": "One use case",
        "description": "Goal, tri budget, formats and the ranked members of the use case.",
        "mimeType": MIME,
    },
]


def read(catalog, uri):
    """Resolve a resource URI. Unknown URIs raise -32002, never a 500."""
    if uri == "graph://schema":
        return catalog.graph_schema()
    if uri == "catalog://stats":
        return catalog.stats_resource()

    if uri.startswith("asset://"):
        rest = uri[len("asset://"):].strip("/")
        if not rest:
            raise RpcError(RESOURCE_NOT_FOUND, "empty asset URI")
        if rest.endswith("/license"):
            return catalog.license_resource(rest[: -len("/license")])
        if rest.endswith("/provenance"):
            return catalog.provenance_resource(rest[: -len("/provenance")])
        return catalog.asset_resource(rest)

    if uri.startswith("usecase://"):
        return catalog.usecase_resource(uri[len("usecase://"):].strip("/"))

    raise RpcError(RESOURCE_NOT_FOUND, "unknown resource: %s" % uri,
                   {"templates": [t["uriTemplate"] for t in TEMPLATES]})
