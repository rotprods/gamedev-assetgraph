#!/usr/bin/env python3
"""Headless end-to-end check of viz/graph.html.

Chromium loads the page from file://, the harness below drives the real UI
(switch mode, select a node, apply each filter) and writes what it observed into
a data attribute. The script then asserts those observations in Python.

Run: python3 tools/viz_selftest.py [--html viz/graph.html] [--screenshot shot.png]
"""
import argparse
import html
import json
import os
import re
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
CHROMIUM = os.environ.get("CHROMIUM", "/usr/bin/chromium")

HARNESS = """
<script>
setTimeout(function () {
  var out = {};
  try {
    out.ready = !!window.__ASSETGRAPH_READY__;
    out.totalNodes = nodes.length;
    out.totalLinks = links.length;
    out.fitsEdges = links.filter(function (l) { return l.rel === 'FITS_USECASE'; }).length;

    setMode('full');
    out.nodesInFull = nodes.filter(isVisible).length;
    out.assetsInFull = nodes.filter(function (n) { return n.type === 'asset' && isVisible(n); }).length;

    var target = nodes.filter(function (n) { return n.type === 'asset' && n.tris > 100000; })[0];
    state.selected = null;
    select(target);
    var body = document.getElementById('panel-body');
    out.panelShown = document.getElementById('panel').classList.contains('show');
    out.panelHasName = body.textContent.indexOf(target.label) !== -1;
    out.panelHasTris = body.textContent.indexOf('triángulos') !== -1;
    out.panelHasLicense = body.textContent.indexOf('licencia') !== -1;
    out.egoSize = egoSet(target).size;
    select(target);  // toggle off

    state.maxTris = 50000;
    out.assetsUnder50k = nodes.filter(function (n) { return n.type === 'asset' && isVisible(n); }).length;
    state.maxTris = Infinity;

    state.license = 'CC0-1.0';
    out.assetsCc0 = nodes.filter(function (n) { return n.type === 'asset' && isVisible(n); }).length;
    state.license = '';

    var sel = document.getElementById('f-usecase');
    sel.value = 'racing-level-kitbash';
    sel.dispatchEvent(new Event('change'));
    out.assetsRacing = nodes.filter(function (n) { return n.type === 'asset' && isVisible(n); }).length;
    out.stateUsecase = state.usecase;

    // --- the three filters added for phase 3 (start from a clean slate)
    document.getElementById('b-reset').click();
    var typeSel = document.getElementById('f-type');
    typeSel.value = 'model';
    typeSel.dispatchEvent(new Event('change'));
    draw();
    out.modelsInFull = nodes.filter(function (n) { return n.type === 'asset' && isVisible(n); }).length;
    typeSel.value = '';
    typeSel.dispatchEvent(new Event('change'));

    var imp = document.getElementById('f-import');
    imp.value = 'imported';
    imp.dispatchEvent(new Event('change'));
    draw();
    out.importedFilter = nodes.filter(function (n) { return n.type === 'asset' && isVisible(n); }).length;
    out.emptyShown = document.getElementById('empty').classList.contains('show');
    imp.value = 'unmeasured';
    imp.dispatchEvent(new Event('change'));
    out.unmeasuredFilter = nodes.filter(function (n) { return n.type === 'asset' && isVisible(n); }).length;
    imp.value = 'not_imported';
    imp.dispatchEvent(new Event('change'));
    out.notImportedFilter = nodes.filter(function (n) { return n.type === 'asset' && isVisible(n); }).length;
    imp.value = 'all';
    imp.dispatchEvent(new Event('change'));

    var lo = document.getElementById('f-min');
    var hi = document.getElementById('f-max');
    lo.value = 60;
    lo.dispatchEvent(new Event('input'));
    out.minTris = state.minTris;
    out.rangeCount = nodes.filter(function (n) { return n.type === 'asset' && isVisible(n); }).length;
    hi.value = 70;
    hi.dispatchEvent(new Event('input'));
    out.rangeCountNarrow = nodes.filter(function (n) { return n.type === 'asset' && isVisible(n); }).length;
    out.rangeLabel = document.getElementById('tris-label').textContent;

    document.getElementById('b-reset').click();
    out.afterReset = nodes.filter(function (n) { return n.type === 'asset' && isVisible(n); }).length;
    out.afterResetType = document.getElementById('f-type').value;
    out.afterResetRange = document.getElementById('tris-label').textContent;

    setMode('overview');
    out.assetsInOverview = nodes.filter(function (n) { return n.type === 'asset' && isVisible(n); }).length;
    out.hubsInOverview = nodes.filter(function (n) { return n.type !== 'asset' && isVisible(n); }).length;

    out.legendRows = document.getElementById('legend').querySelectorAll('.row').length;
    out.edgeLegend = document.getElementById('legend').querySelectorAll('.eline').length;
    showTip(target, 400, 300);
    out.tooltip = document.getElementById('tip').style.display;
    out.chips = document.getElementById('chips').textContent.replace(/\\s+/g, ' ').trim();
    out.canvasHasPixels = (function () {
      var c = document.getElementById('c');
      var ctx = c.getContext('2d');
      var d = ctx.getImageData(0, 0, c.width, c.height).data;
      var nonBg = 0;
      for (var i = 0; i < d.length; i += 4 * 7) {
        if (d[i] > 25 || d[i + 1] > 25 || d[i + 2] > 50) nonBg++;
      }
      return nonBg;
    })();
    out.canvasBox = [document.getElementById('c').width, document.getElementById('c').height];
  } catch (err) {
    out.error = String(err && err.stack || err);
  }
  document.body.setAttribute('data-selftest', JSON.stringify(out));
}, 1500);
</script>
"""


def run(html_path, screenshot=None, timeout=90):
    with open(html_path, encoding="utf-8") as fh:
        page = fh.read()
    if "</body>" not in page:
        raise SystemExit("malformed page: no </body>")
    harnessed = page.replace("</body>", HARNESS + "</body>")
    tmp = tempfile.NamedTemporaryFile("w", suffix=".html", delete=False, encoding="utf-8")
    tmp.write(harnessed)
    tmp.close()
    cmd = [CHROMIUM, "--headless=new", "--disable-gpu", "--no-sandbox", "--hide-scrollbars",
           "--window-size=1600,1000", "--virtual-time-budget=6000", "--dump-dom", "file://" + tmp.name]
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    dom = proc.stdout
    os.unlink(tmp.name)
    match = re.search(r'data-selftest="([^"]*)"', dom)
    if not match:
        return None, dom, proc.stderr
    return json.loads(html.unescape(match.group(1))), dom, proc.stderr


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--html", default=os.path.join(ROOT, "viz", "graph.html"))
    ap.add_argument("--screenshot", default="")
    ap.add_argument("--expect-assets", type=int, default=114)
    args = ap.parse_args(argv)

    if not os.path.exists(CHROMIUM):
        print("chromium not found at %s; skipping" % CHROMIUM)
        return 77

    result, dom, stderr = run(args.html)
    if result is None:
        print("FAIL: harness did not report (JS error?). stderr tail:")
        print(stderr[-1500:])
        return 1

    failures = []
    def check(name, condition, detail=""):
        if not condition:
            failures.append("%s %s" % (name, detail))

    check("ready", result.get("ready") is True)
    check("no-js-error", "error" not in result, result.get("error", ""))
    check("nodes", result.get("totalNodes", 0) >= 151, result.get("totalNodes"))
    check("fits-edges", result.get("fitsEdges", 0) == 254, result.get("fitsEdges"))
    check("all-assets-in-full", result.get("assetsInFull") == args.expect_assets, result.get("assetsInFull"))
    check("panel-opens", result.get("panelShown") is True)
    check("panel-name", result.get("panelHasName") is True)
    check("panel-tris", result.get("panelHasTris") is True)
    check("panel-license", result.get("panelHasLicense") is True)
    check("ego", result.get("egoSize", 0) >= 4, result.get("egoSize"))
    check("filter-tris", 0 < result.get("assetsUnder50k", 0) < args.expect_assets, result.get("assetsUnder50k"))
    check("filter-license", result.get("assetsCc0") == 6, result.get("assetsCc0"))
    check("filter-usecase", result.get("assetsRacing") == 37, result.get("assetsRacing"))
    check("filter-usecase-applied", result.get("stateUsecase") == "racing-level-kitbash", result.get("stateUsecase"))
    check("type-filter", result.get("modelsInFull") == 89, result.get("modelsInFull"))
    check("import-filter-empty", result.get("importedFilter") == 0, result.get("importedFilter"))
    check("import-filter-empty-state", result.get("emptyShown") is True, result.get("emptyShown"))
    check("unmeasured-filter", result.get("unmeasuredFilter") == 25, result.get("unmeasuredFilter"))
    check("not-imported-filter", result.get("notImportedFilter") == 89, result.get("notImportedFilter"))
    check("tris-min", (result.get("minTris") or 0) > 0, result.get("minTris"))
    check("tris-range", 0 < result.get("rangeCount", 0) < args.expect_assets, result.get("rangeCount"))
    check("tris-range-narrow", result.get("rangeCountNarrow", 0) <= result.get("rangeCount", 0),
          result.get("rangeCountNarrow"))
    check("tris-label", "–" in (result.get("rangeLabel") or ""), result.get("rangeLabel"))
    check("reset", result.get("afterReset") == args.expect_assets, result.get("afterReset"))
    check("reset-controls", result.get("afterResetType") == "" and
          result.get("afterResetRange") == "sin rango", result.get("afterResetRange"))
    check("overview-hides-assets", result.get("assetsInOverview") == 0, result.get("assetsInOverview"))
    check("overview-keeps-hubs", result.get("hubsInOverview", 0) >= 30, result.get("hubsInOverview"))
    check("legend", result.get("legendRows") == 6, result.get("legendRows"))
    check("edge-legend", result.get("edgeLegend") == 3, result.get("edgeLegend"))
    check("tooltip", result.get("tooltip") == "block", result.get("tooltip"))
    check("canvas-painted", result.get("canvasHasPixels", 0) > 500, result.get("canvasHasPixels"))

    print(json.dumps(result, indent=2, ensure_ascii=False))
    if args.screenshot:
        abs_html = "file://" + os.path.abspath(args.html)
        for url, out in ((abs_html, args.screenshot),
                         (abs_html + "#full", args.screenshot.replace(".png", "-full.png"))):
            subprocess.run([CHROMIUM, "--headless=new", "--disable-gpu", "--no-sandbox", "--hide-scrollbars",
                            "--window-size=1600,1000", "--virtual-time-budget=8000",
                            "--screenshot=" + out, url],
                           capture_output=True, text=True, timeout=120)
            print("screenshot:", out, os.path.getsize(out) if os.path.exists(out) else "missing", "bytes")
    if failures:
        print("FAILED:")
        for f in failures:
            print(" -", f)
        return 1
    print("VIZ OK: 30 checks passed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
