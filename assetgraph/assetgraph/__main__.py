"""CLI entry point: `python -m assetgraph --catalog data/catalog.sqlite`."""
import argparse
import json
import os
import sys

from . import __version__


def default_catalog():
    env = os.environ.get("ASSETGRAPH_CATALOG")
    if env:
        return env
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    return os.path.join(root, "data", "catalog.sqlite")


def main(argv=None):
    parser = argparse.ArgumentParser(
        prog="assetgraph-mcp",
        description="MCP server over a local knowledge graph of free game assets.")
    parser.add_argument("--catalog", default=default_catalog(),
                        help="path to catalog.sqlite (default: $ASSETGRAPH_CATALOG or ./data/catalog.sqlite)")
    parser.add_argument("--version", action="store_true", help="print the version and exit")
    parser.add_argument("--selftest", action="store_true",
                        help="run a protocol smoke test against the catalogue and print a JSON report")
    parser.add_argument("--log-level", default="warn", choices=["debug", "info", "warn", "error"])
    args = parser.parse_args(argv)

    if args.version:
        print("assetgraph-mcp %s" % __version__)
        return 0

    from .catalog import Catalog
    from .server import Server

    try:
        catalog = Catalog(args.catalog)
    except (FileNotFoundError, ValueError) as exc:
        print("assetgraph: %s" % exc, file=sys.stderr)
        return 2

    server = Server(catalog)

    if args.selftest:
        report = {
            "initialize": server.dispatch("initialize", {"protocolVersion": "2025-06-18"}),
            "tools": [t["name"] for t in server.dispatch("tools/list", {})["tools"]],
            "prompts": [p["name"] for p in server.dispatch("prompts/list", {})["prompts"]],
            "templates": [t["uriTemplate"] for t in server.dispatch("resources/templates/list", {})["resourceTemplates"]],
            "status": catalog.status(),
            "sample_search": catalog.search(query="car", max_tris=300000, limit=3),
        }
        print(json.dumps(report, indent=2, ensure_ascii=False))
        catalog.close()
        return 0 if report["status"]["ok"] else 1

    count = server.run()
    if args.log_level == "debug":
        print("assetgraph: handled %d messages" % count, file=sys.stderr)
    catalog.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
