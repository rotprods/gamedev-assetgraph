# AssetGraph — everyday commands. No dependency to install.
PY ?= python3

.PHONY: help catalog test viz viz-test selftest refresh check unity-data unity-check measure clean

help:
	@echo "make catalog    build data/catalog.sqlite from the CSV + schema"
	@echo "make test       run the unittest suite (protocol, tools, prompts, stdio e2e)"
	@echo "make viz        regenerate viz/graph.html from the catalogue"
	@echo "make viz-test   drive viz/graph.html in headless Chromium (20 checks)"
	@echo "make selftest   MCP smoke test, prints a JSON report"
	@echo "make refresh    re-verify every asset id against the Blendkit API"
	@echo "make unity-data generate the C# catalogue for the Unity package"
	@echo "make unity-check check the Unity toolset against the Python specification"
	@echo "make measure    ingest measurements from the editor, e.g. MEASUREMENTS=/path/file.jsonl"
	@echo "make check      catalog + test + viz + viz-test"

catalog:
	$(PY) tools/build_catalog.py

test:
	$(PY) -m unittest discover -s tests

viz:
	$(PY) tools/build_viz.py

viz-test:
	$(PY) tools/viz_selftest.py --screenshot viz/shot.png

selftest:
	$(PY) -m assetgraph --selftest

refresh:
	$(PY) tools/refresh_catalog.py

unity-data:
	$(PY) tools/export_unity_catalog.py

unity-check:
	$(PY) tools/export_unity_catalog.py --check
	$(PY) tools/unity_contract_check.py

measure:
	@test -n "$(MEASUREMENTS)" || (echo "usage: make measure MEASUREMENTS=/path/measurements.jsonl"; exit 2)
	$(PY) tools/record_measurements.py --file "$(MEASUREMENTS)"

check: catalog test viz viz-test unity-check

clean:
	find . -name '__pycache__' -type d -prune -exec rm -rf {} +
	rm -f data/catalog.sqlite-wal data/catalog.sqlite-shm
