"""Probe the HTML prototype with a real headless browser (Edge/Chromium).

The static HTML is the design source; this script uses Playwright + the installed
Microsoft Edge (``channel="msedge"``, no browser download) to:

* render every view at 2x device scale (2880x1800 screenshots),
* crop the components we need to port (rail, KPI row, table, upload card, settings),
* dump the real CSS animation/transition inventory (name, duration, easing, target),
* capture the page-enter rise at a few timestamps.

Playwright needs a writable temp directory; this host's ``%TEMP%`` is blocked for
the browser's mkdtemp, so the script redirects TEMP/TMP to ``publisher/.tmp``.

Usage::

    .venv\\Scripts\\python.exe scripts\\prototype_probe.py
    .venv\\Scripts\\python.exe scripts\\prototype_probe.py --scale 3 --view upload
"""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PROTOTYPE = ROOT / "prototype" / "index.html"
TMP = ROOT / ".tmp" / "playwright"
OUT = ROOT / "docs" / "design" / "prototype@2x"

VIEWS = ("overview", "entries", "upload", "sources", "settings")

CROPS: dict[str, str] = {
    "rail": ".rail",
    "chrome": ".chrome",
    "sheet-head": ".sheet__head",
    "overview-kpi": "[data-view='overview'] .gauges",
    "overview-sources": "[data-view='overview'] .source-strip",
    "entries-table": "[data-view='entries'] .table-wrap",
    "entries-banner": "#conflict-banner",
    "upload-queue": "[data-view='upload'] .queue",
    "settings-grid": "[data-view='settings'] .settings",
    "settings-preview": "[data-view='settings'] .toml",
}

ANIMATION_JS = r"""
() => {
  const animations = document.getAnimations().map((a) => {
    const timing = a.effect && a.effect.getTiming ? a.effect.getTiming() : {};
    const cs = a.effect && a.effect.target ? getComputedStyle(a.effect.target) : null;
    return {
      name: a.animationName || null,
      transition: a.transitionProperty || null,
      playState: a.playState,
      duration: timing.duration,
      delay: timing.delay,
      iterations: timing.iterations,
      easing: timing.easing,
      target: a.effect && a.effect.target
        ? (a.effect.target.id || a.effect.target.className || a.effect.target.tagName)
        : null,
      background: cs ? cs.backgroundImage : null,
    };
  });
  const keyframes = [];
  for (const sheet of Array.from(document.styleSheets)) {
    let rules;
    try { rules = sheet.cssRules; } catch (e) { continue; }
    for (const rule of Array.from(rules)) {
      if (rule.type === CSSRule.KEYFRAMES_RULE) {
        keyframes.push({
          name: rule.name,
          frames: Array.from(rule.cssRules).map((k) => ({ key: k.keyText, css: k.style.cssText })),
        });
      }
    }
  }
  const transitions = [];
  const seen = new Set();
  for (const el of Array.from(document.querySelectorAll('*'))) {
    const cs = getComputedStyle(el);
    if (cs.transitionDuration && cs.transitionDuration !== '0s') {
      const key = cs.transitionProperty + '|' + cs.transitionDuration + '|' + cs.transitionTimingFunction;
      if (!seen.has(key)) {
        seen.add(key);
        transitions.push({
          target: el.id || el.className || el.tagName,
          property: cs.transitionProperty,
          duration: cs.transitionDuration,
          easing: cs.transitionTimingFunction,
        });
      }
    }
  }
  return { animations, keyframes, transitions };
}
"""


def _url(view: str) -> str:
    return PROTOTYPE.as_uri() + f"#{view}"


def _crop(page, selector: str, target: Path) -> bool:
    locator = page.locator(selector).first
    if locator.count() == 0:
        return False
    box = locator.bounding_box()
    if not box or box["width"] < 4 or box["height"] < 4:
        return False
    page.screenshot(path=str(target), clip=box)
    return True


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--scale", type=float, default=2.0)
    parser.add_argument("--view", choices=VIEWS, default=None)
    parser.add_argument("--out", default=str(OUT))
    args = parser.parse_args(argv)

    TMP.mkdir(parents=True, exist_ok=True)
    os.environ["TEMP"] = str(TMP.resolve())
    os.environ["TMP"] = str(TMP.resolve())

    from playwright.sync_api import sync_playwright

    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    views = (args.view,) if args.view else VIEWS
    inventory: dict[str, object] = {}

    with sync_playwright() as p:
        browser = p.chromium.launch(channel="msedge", headless=True)
        context = browser.new_context(
            viewport={"width": 1440, "height": 900},
            device_scale_factor=args.scale,
            reduced_motion="no-preference",
        )
        page = context.new_page()
        for view in views:
            page.goto(_url(view))
            page.wait_for_timeout(900)
            page.screenshot(path=str(out / f"{view}.png"))
            inventory[view] = page.evaluate(ANIMATION_JS)
            for name, selector in CROPS.items():
                if not name.startswith(view) and name not in {"rail", "chrome", "sheet-head"}:
                    continue
                _crop(page, selector, out / f"{name}.png")
            # Page-enter rise: reload and grab the first 500 ms.
            page.goto(_url(view))
            for delay in (40, 180, 420):
                page.wait_for_timeout(delay)
                page.screenshot(path=str(out / f"{view}-rise-{delay}ms.png"))
        # Hover/focus states on the overview quick actions and rail.
        page.goto(_url("overview"))
        page.wait_for_timeout(700)
        for selector, name in (
            (".rail .nav__item:nth-child(2)", "rail-hover"),
            ("[data-view='overview'] .quick-card, [data-view='overview'] .action-card", "quick-hover"),
        ):
            locator = page.locator(selector).first
            if locator.count():
                locator.hover()
                page.wait_for_timeout(250)
                page.screenshot(path=str(out / f"{name}.png"))
        browser.close()

    report = out / "animations.json"
    report.write_text(json.dumps(inventory, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"prototype screenshots: {out}")
    print(f"animation inventory: {report}")
    for view, data in inventory.items():
        names = sorted({a["name"] for a in data["animations"] if a.get("name")})
        print(f"  {view}: {len(data['animations'])} running animations, keyframes={names}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
