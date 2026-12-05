"""Tests for artifacts_core.palette and the off-template check: colors and fonts a mockup screen uses that the
project template never does."""

import json
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from artifacts_core import palette, store, templates  # noqa: E402
from tests.test_templates import TemplatesTestCase  # noqa: E402


class CanonicalTests(unittest.TestCase):
    def test_same_color_in_every_syntax(self):
        want = (255, 0, 0, 255)
        for v in ("#f00", "#FF0000", "#ff0000ff", "rgb(255,0,0)", "rgb(255 0 0)", "rgba(255, 0, 0, 1)",
                  "rgb(100% 0% 0%)", "hsl(0, 100%, 50%)", "hsl(0deg 100% 50% / 1)", "hsla(360, 100%, 50%, 1)"):
            self.assertEqual(palette.canonical(v), want, v)

    def test_alpha(self):
        self.assertEqual(palette.canonical("rgba(0,0,0,.5)"), (0, 0, 0, 128))
        self.assertEqual(palette.canonical("rgb(0 0 0 / 50%)"), (0, 0, 0, 128))
        self.assertEqual(palette.canonical("#0008"), (0, 0, 0, 136))

    def test_not_colors(self):
        for v in ("#ggg", "#12", "rgb(var(--x))", "rgb(1,2)", "hsl(a b c)", "red", "calc(1px)"):
            self.assertIsNone(palette.canonical(v), v)

    def test_trivial(self):
        for v in ("#000", "#fff", "#FFFFFF", "rgb(0,0,0)", "rgba(255,255,255,.3)", "rgba(10,20,30,0)"):
            self.assertTrue(palette.trivial_color(palette.canonical(v)), v)
        self.assertFalse(palette.trivial_color(palette.canonical("#111")))

    def test_colors_in_a_value(self):
        self.assertEqual(palette.colors_in("1px solid #ddd, 0 0 2px rgba(1,2,3,.5)"), ["rgba(1,2,3,.5)", "#ddd"])
        self.assertEqual(palette.colors_in("url(#abc) no-repeat"), [])
        self.assertEqual(palette.colors_in("url('img.png#fff')"), [])


class FontTests(unittest.TestCase):
    def test_font_family(self):
        self.assertEqual(palette.fonts_in("font-family", "'Inter', \"Segoe UI\", sans-serif !important"),
                         ["Inter", "Segoe UI", "sans-serif"])
        self.assertEqual(palette.fonts_in("font-family", "var(--font), serif"), ["serif"])

    def test_font_shorthand(self):
        self.assertEqual(palette.fonts_in("font", "italic 600 14px/1.4 \"Fira Code\", monospace"),
                         ["Fira Code", "monospace"])
        self.assertEqual(palette.fonts_in("font", "inherit"), [])
        self.assertEqual(palette.fonts_in("font", "caption"), [])
        self.assertEqual(palette.fonts_in("font", "var(--f)"), [])

    def test_system_stacks_are_trivial(self):
        for f in ("system-ui", "-apple-system", "BlinkMacSystemFont", "Segoe UI", "sans-serif", "Monospace"):
            self.assertTrue(palette.trivial_font(f), f)
        self.assertFalse(palette.trivial_font("Inter"))


class ScanTests(unittest.TestCase):
    def test_only_css_values_are_read(self):
        html = """<html><head><style>
            #fab, #add > .x { color: #123456; font-family: Inter, sans-serif }
            /* #abcdef in a comment */
            a:hover { background: hsl(200 50% 40%) }
        </style><link rel="stylesheet" href="assets/a.css"></head>
        <body><a href="#cafe">x</a><p style="border:1px solid rgb(1,2,3)">#bad text</p>
        <svg><rect fill="#00ff00" stroke="none"/></svg><font face="Courier, Papyrus">old</font></body></html>"""
        u, sheets = palette.scan_html(html)
        self.assertEqual(sheets, ["assets/a.css"])
        self.assertEqual(sorted(u.colors.values()), sorted(["#123456", "hsl(200 50% 40%)", "rgb(1,2,3)", "#00ff00"]))
        self.assertEqual(set(u.fonts), {"inter", "sans-serif", "courier", "papyrus"})

    def test_custom_properties_count(self):
        u = palette.Usage()
        u.add_css(":root{--brand:#1A73E8;--font-ui:'Inter'}")
        self.assertIn(palette.canonical("#1a73e8"), u.colors)

    def test_off_template_dedupes_and_skips_trivial(self):
        tpl = palette.Usage()
        tpl.add_css("x{color:#1a73e8;font-family:Inter}")
        page = palette.Usage()
        page.add_css("a{color:rgb(26,115,232);background:#e11d48;border-color:#E11D48;box-shadow:0 0 1px "
                     "rgba(0,0,0,.3);font-family:'Comic Neue', Inter, system-ui}")
        css = palette.Usage()
        css.add_css("b{color:#e11d48;outline-color:#7c3aed}")
        colors, fonts = palette.off_template([("1-a.html", page), ("assets/x.css", css)], tpl)
        self.assertEqual(colors, [("1-a.html", "#e11d48"), ("assets/x.css", "#7c3aed")])
        self.assertEqual(fonts, [("1-a.html", "Comic Neue")])


class OffTemplateCheckTests(TemplatesTestCase):
    def setUp(self):
        super().setUp()
        self.capture_two()
        tpl = store.get_template_path("shop")
        (tpl / "assets" / "brand.css").write_text(":root{--brand:#1a73e8;--ink:#1f2937}\n"
                                                  "body{font-family:'Inter', system-ui}\n", encoding="utf-8")
        self.target = templates.scaffold("lint", project="shop", title="Lint", dir=self.work)
        self.aid = store.find_by_path(self.target)
        (self.target / "decisions.md").write_text("# Decisions\n\n### D1. Pick\n- [ ] **A**\n- [ ] **B**\n")

    def page(self, extra_head="", body=""):
        text = (self.target / "1-orders.html").read_text()
        text = text.replace("</head>", extra_head + "</head>").replace("</body>", body + "</body>")
        (self.target / "1-orders.html").write_text(text, encoding="utf-8")

    def findings(self, code):
        return [i for i in templates.check(self.aid) if i["code"] == code]

    def test_template_values_and_trivial_ones_pass(self):
        self.page("<style>.x{color:rgb(26 115 232);border:1px solid #1F2937;background:#fff;"
                  "box-shadow:0 1px 2px rgba(0,0,0,.2);font:600 14px/1.2 Inter, sans-serif}</style>")
        self.assertEqual(templates.check(self.aid), [])

    def test_off_template_values_warn_with_file_and_value(self):
        (self.target / "assets" / "extra.css").write_text(".y{color:#7c3aed}", encoding="utf-8")
        self.page('<link rel="stylesheet" href="assets/extra.css">',
                  '<div data-new style="background:hsl(350 81% 50%);font-family:\'Comic Neue\'">new</div>'
                  '<p data-new style="color:#E11D48">x</p><p style="color:#e11d48">again</p>')
        colors = self.findings("off-template-color")
        self.assertEqual(len(colors), 1)
        self.assertEqual(colors[0]["level"], "warn")
        msg = colors[0]["message"]
        self.assertTrue(msg.startswith("1-orders.html:"), msg)
        self.assertIn("#7c3aed (assets/extra.css)", msg)
        self.assertIn("#E11D48", msg)
        self.assertEqual(msg.lower().count("#e11d48"), 1, msg)  # deduplicated
        fonts = self.findings("off-template-font")
        self.assertEqual(len(fonts), 1)
        self.assertIn("Comic Neue", fonts[0]["message"])

    def test_list_is_capped(self):
        styles = "".join(f".c{i}{{color:#10{i:02d}10}}" for i in range(10))
        self.page(f"<style>{styles}</style>")
        msg = self.findings("off-template-color")[0]["message"]
        self.assertIn("(+4 more)", msg)

    def test_opt_out_for_the_artifact_and_per_screen(self):
        self.page("<style>.x{color:#e11d48}</style>")
        m = json.loads((self.target / "artifact.json").read_text())
        m["off_template"] = "marketing page with its own palette"
        (self.target / "artifact.json").write_text(json.dumps(m))
        self.assertEqual(self.findings("off-template-color"), [])
        m["off_template"] = "  "
        m["screens"] = [{"key": "1-orders.html", "off_template": "campaign colors"}, {"key": "2-customer.html"}]
        (self.target / "artifact.json").write_text(json.dumps(m))
        self.assertEqual(self.findings("off-template-color"), [])
        (self.target / "2-customer.html").write_text(
            (self.target / "2-customer.html").read_text().replace("</head>", "<style>a{color:#e11d48}</style></head>"))
        self.assertEqual(len(self.findings("off-template-color")), 1)

    def test_no_template_is_silent(self):
        plain = self.work / "plain"
        plain.mkdir()
        (plain / "1-a.html").write_text("<html><head><style>a{color:#e11d48}</style></head><body>a</body></html>")
        aid = store.add(plain, project="elsewhere", title="Plain").id
        codes = [i["code"] for i in templates.check(aid)]
        self.assertNotIn("off-template-color", codes)

    def test_warning_never_blocks_review(self):
        self.page("<style>.x{color:#e11d48;font-family:Papyrus}</style>")
        self.assertTrue(self.findings("off-template-color"))
        self.assertEqual(store.set_status(self.aid, "review").status, "review")


if __name__ == "__main__":
    unittest.main()
