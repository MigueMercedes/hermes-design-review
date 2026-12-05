"""Headless check of «All screens» interaction (Playwright, not part of the unittest run).

    python3 tests/e2e/canvas_interact.py --url http://127.0.0.1:8899/a/<id> --out DIR [--chrome PATH]

Needs ``pip install playwright`` and a Chromium. Against a registered artifact with a screen that scrolls an
inner ``main`` pane and a screen with a ``main button`` (a copy of ``tests/e2e/app-pane``, since registering
writes ``artifact.json`` into the folder, registered in a temp data dir and served by ``serve.py --data-dir <tmp>``) it checks, at 50 % and 100 % zoom: the wheel over an inactive screen moves the canvas;
a click activates the screen; the wheel then scrolls the screen and not the canvas; a ``data-next`` button leads to
the next screen; Esc leaves. Screenshots go to DIR. Exit code 1 when a check fails.
"""

import argparse
import sys

from playwright.sync_api import sync_playwright

CAPTURE = """() => {
  const P = AV.Canvas.prototype, ap = P.apply;
  P.apply = function () { window.__cv = this; return ap.apply(this, arguments); };
  if (window.__cv) return true;
  return false;
}"""


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", required=True, help="artifact page, e.g. http://127.0.0.1:8899/a/<id>")
    ap.add_argument("--out", required=True)
    ap.add_argument("--chrome", default=None)
    ap.add_argument("--long-title", action="store_true", help="also capture a long screen title in two lines")
    a = ap.parse_args()
    fails = []

    def check(name, ok, info=""):
        print(("PASS " if ok else "FAIL ") + name + (f"  {info}" if info else ""))
        if not ok:
            fails.append(name)

    with sync_playwright() as p:
        b = p.chromium.launch(executable_path=a.chrome, headless=True)
        pg = b.new_page(viewport={"width": 1500, "height": 950})
        pg.add_init_script("""
          Object.defineProperty(window, 'AV', { configurable: true, set(v) { this.__AV = v;
            const t = setInterval(() => { if (v.Canvas && !v.Canvas.__w) { v.Canvas.__w = 1;
              const ap = v.Canvas.prototype.apply;
              v.Canvas.prototype.apply = function () { window.__cv = this; return ap.apply(this, arguments); };
              clearInterval(t); } }, 0); }, get() { return this.__AV; } });
        """)
        pg.goto(a.url)
        pg.wait_for_selector(".fr.is-loaded", timeout=20000)
        pg.wait_for_timeout(1500)
        # the canvas instance (captured on its first apply)
        pg.evaluate("() => { const c = window.__cv; c.deactivate && c.deactivate(); }")

        pg.evaluate("() => { const c = window.__cv; for (const f of c.frames.values()) c.loadFrame(f); }")
        pg.wait_for_function("() => [...window.__cv.frames.values()].every((f) => f.loaded)", timeout=30000)
        pg.wait_for_timeout(1000)
        # A screen that scrolls an inner pane (app-like) and a button that leads to another screen. The
        # mockup has no data-next yet, so one is put on the live DOM (what the viewer sees), as a screen author would.
        def doc(key):
            """The Playwright frame of a screen: screens are sandboxed (opaque origin), so the page cannot reach in."""
            el = pg.evaluate_handle("(k) => window.__cv.frames.get(k).iframe", key).as_element()
            return el.content_frame()

        keys = pg.evaluate("() => [...window.__cv.frames.keys()]")
        scroll_key = next((k for k in keys if doc(k).evaluate(
            "() => { const m = document.querySelector('main'); return !!m && m.scrollHeight > m.clientHeight + 200; }")), None)
        next_key = next(k for k in keys if k != scroll_key and doc(k).evaluate("() => !!document.querySelector('main button')"))
        next_to = next(k for k in keys if k != next_key)
        doc(next_key).evaluate("(to) => { const b = document.querySelector('main button'); b.setAttribute('data-next', to); b.id = 'go-next'; }",
                               next_to)
        info = {"scroll": scroll_key, "next": [next_key, next_to]}
        print("screens:", info)

        def put(key, z):
            """Show a screen's frame at zoom z, near the top left of the canvas (no animation)."""
            pg.evaluate("""([key, z]) => { const c = window.__cv; const f = c.frames.get(key);
              c.stopTween(); c.fitted = false; c.z = z; c.tx = 60 - f.x * z; c.ty = 80 - f.y * z; c.apply(); }""", [key, z])
            pg.wait_for_timeout(400)

        def centre(key):
            return pg.evaluate("""(key) => { const r = window.__cv.frames.get(key).iframe.getBoundingClientRect();
              return [r.left + r.width / 2, r.top + r.height / 2]; }""", key)

        def state(key):
            out = pg.evaluate("""(key) => { const c = window.__cv; const f = c.frames.get(key);
              return { tx: c.tx, ty: c.ty, z: c.z, active: c.active, cls: f.el.classList.contains('is-active') }; }""", key)
            out["sy"] = doc(key).evaluate("() => { const m = document.querySelector('main'); return m ? m.scrollTop : scrollY; }")
            return out

        for z, tag in ((1.0, "100"), (0.5, "50")):
            put(scroll_key, z)
            x, y = centre(scroll_key)
            pg.mouse.move(x, y)
            s0 = state(scroll_key)
            pg.mouse.wheel(0, 300)
            pg.wait_for_timeout(300)
            s1 = state(scroll_key)
            check(f"{tag}% wheel on an inactive screen moves the canvas", s1["ty"] < s0["ty"] and s1["sy"] == s0["sy"],
                  f"ty {s0['ty']}->{s1['ty']} scrollY {s0['sy']}->{s1['sy']}")
            put(scroll_key, z)
            x, y = centre(scroll_key)
            pg.mouse.click(x, y)
            pg.wait_for_timeout(300)
            s = state(scroll_key)
            check(f"{tag}% click activates the screen", s["active"] == scroll_key and s["cls"])
            check(f"{tag}% label shown", pg.is_visible(".fr.is-active .fr-live"))
            pg.screenshot(path=f"{a.out}/{tag}-1-activa.png")
            s0 = state(scroll_key)
            pg.mouse.move(x, y)
            pg.mouse.wheel(0, 300)
            pg.wait_for_timeout(400)
            s1 = state(scroll_key)
            check(f"{tag}% wheel on the active screen scrolls it, not the canvas",
                  s1["sy"] > s0["sy"] and s1["ty"] == s0["ty"], f"scrollY {s0['sy']}->{s1['sy']} ty {s0['ty']}->{s1['ty']}")
            pg.screenshot(path=f"{a.out}/{tag}-2-scroll.png")
            # a wheel outside any screen still moves the canvas
            pg.mouse.move(900, 66)
            t0 = state(scroll_key)["ty"]
            pg.mouse.wheel(0, 120)
            pg.wait_for_timeout(300)
            check(f"{tag}% wheel outside the screen moves the canvas", state(scroll_key)["ty"] < t0)
            pg.keyboard.press("Escape")
            pg.wait_for_timeout(200)
            check(f"{tag}% Esc leaves", state(scroll_key)["active"] is None)
            put(scroll_key, z)
            x, y = centre(scroll_key)
            pg.mouse.click(x, y)
            pg.wait_for_timeout(200)
            pg.mouse.click(900, 66)
            pg.wait_for_timeout(200)
            check(f"{tag}% a click outside leaves", state(scroll_key)["active"] is None)

            # the data-next button
            put(next_key, z)
            x, y = centre(next_key)
            pg.mouse.click(x, y)
            pg.wait_for_timeout(300)
            r = doc(next_key).evaluate("""() => { const m = document.querySelector('main'); if (m) m.scrollTop = 0;
              const el = document.querySelector('[data-next]'); el.scrollIntoView({block: 'center'});
              const r = el.getBoundingClientRect(); return [r.left + r.width / 2, r.top + r.height / 2]; }""")
            pos = pg.evaluate("""([key, r]) => { const c = window.__cv; const fr = c.frames.get(key).iframe.getBoundingClientRect();
              return [fr.left + r[0] * c.z, fr.top + r[1] * c.z]; }""", [next_key, r])
            pg.mouse.click(*pos)
            pg.wait_for_timeout(1200)
            act = state(next_key)["active"]
            here = doc(next_key).evaluate("(to) => new URL(to, location.href).href", next_to)
            want = pg.evaluate("(u) => window.__cv.view.resolveUrl(u).key", here)
            check(f"{tag}% a data-next button leads to its screen", act == want and want is not None, f"active={act} want={want}")
            pg.screenshot(path=f"{a.out}/{tag}-3-data-next.png")
            pg.keyboard.press("Escape")

        if a.long_title:
            # real screen titles of this artifact, at a zoom where the label has to share the row with its tag
            pg.evaluate("""() => { const c = window.__cv; c.stopTween(); c.fitted = false; c.z = 0.3;
              const f = c.frames.get('1b-opcion-a.html'); c.tx = 30 - f.x * 0.3 + 150; c.ty = 110 - f.y * 0.3; c.apply(); }""")
            pg.wait_for_timeout(400)
            pg.screenshot(path=f"{a.out}/titulo-largo.png")
        b.close()
    print("FAILED: " + ", ".join(fails) if fails else "ALL PASS")
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
