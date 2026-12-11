"""Browser check of the route planner against a RUNNING server (installed Edge via Playwright).

    .\\.venv\\Scripts\\python scripts\\navigate_smoke.py [--base http://127.0.0.1:5000] [--headed]

Opens /navigate with demo data, clicks A and B on either side of an active demo
pothole, and checks that routes are drawn, the recommended route avoids it, and
there are no JavaScript errors. Screenshot: instance/browser_smoke/navigate.png
"""
from __future__ import annotations

import argparse
import json
import sys
import urllib.request
from pathlib import Path

from playwright.sync_api import sync_playwright

OUT = Path(__file__).resolve().parent.parent / "instance" / "browser_smoke"


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", default="http://127.0.0.1:5000")
    ap.add_argument("--headed", action="store_true")
    args = ap.parse_args()
    base = args.base.rstrip("/")
    OUT.mkdir(parents=True, exist_ok=True)

    feats = json.load(urllib.request.urlopen(base + "/api/reports?data=demo"))["features"]
    potholes = [f["properties"] for f in feats if f["properties"]["type"] == "pothole" and f["properties"]["affects_routing"]]
    if not potholes:
        print("FAIL no active demo potholes on roads (run seed-demo and sync-routing)")
        return 1
    # Find a pothole whose shortest route actually passes it, so the avoidance is visible.
    pick = None
    for p in sorted(potholes, key=lambda x: -(x.get("severity") or 0)):
        la, lo = p["latitude"], p["longitude"]
        pairs = []
        for d in (0.002, 0.003, 0.004):
            pairs += [((la - d, lo), (la + d, lo)), ((la, lo - d), (la, lo + d)),
                      ((la - d, lo - d), (la + d, lo + d)), ((la - d, lo + d), (la + d, lo - d))]
        for (fa, fb) in pairs:
            d = json.load(urllib.request.urlopen(
                f"{base}/api/route?from={fa[0]},{fa[1]}&to={fb[0]},{fb[1]}&data=demo"))
            if d.get("avoided"):
                pick = (fa, fb, d)
                break
        if pick:
            break
    ok = True
    with sync_playwright() as pw:
        browser = pw.chromium.launch(channel="msedge", headless=not args.headed)
        page = browser.new_page(viewport={"width": 1366, "height": 900})
        errors = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.goto(base + "/navigate?data=demo")
        page.wait_for_timeout(2500)
        markers = page.locator("#route-map .leaflet-marker-icon").count()
        print(("PASS" if markers else "FAIL"), f"report markers on map: {markers}")
        ok &= markers > 0
        if pick:
            fa, fb, d = pick
            page.click("summary:has-text('Enter coordinates')")
            page.fill("#a-input", f"{fa[0]}, {fa[1]}")
            page.fill("#b-input", f"{fb[0]}, {fb[1]}")
            page.click("#apply-inputs")
            page.wait_for_timeout(2500)
            status = page.inner_text("#status")
            lines = page.locator("#route-map path.leaflet-interactive").count()
            print(("PASS" if "avoids" in status else "FAIL"), f"status: {status!r}")
            print(("PASS" if lines >= 2 else "FAIL"), f"route lines drawn: {lines}")
            print("     avoided:", d["avoided"])
            ok &= "avoids" in status and lines >= 2
        else:
            print("WARN no A/B pair found whose shortest route passes a demo pothole")
        page.screenshot(path=str(OUT / "navigate.png"))
        print(("PASS" if not errors else "FAIL"), "no JavaScript errors", errors[:3])
        ok &= not errors
        for path in ("/map", "/"):
            page.goto(base + path)
            page.wait_for_timeout(1500)
        print(("PASS" if not errors else "FAIL"), "map and home pages without JS errors", errors[:3])
        ok &= not errors
        browser.close()
    print("Screenshot:", OUT / "navigate.png")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
