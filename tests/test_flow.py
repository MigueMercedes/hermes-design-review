import os
import shutil
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from artifacts_core import flow  # noqa: E402

try:
    from tests import FIXTURES_DIR
except Exception:  # pragma: no cover
    FIXTURES_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fixtures")


def page(title="", tag=None, links=(), body=""):
    bar = ""
    if tag is not None:
        anchors = "".join(f'<a href="{h}">{t}</a>' for h, t in links)
        bar = f'<div class="mock"><b>MAQUETA</b><span class="tag">{tag}</span><span class="sp"></span>{anchors}<a href="index.html">Índice</a></div>'
    else:
        bar = "".join(f'<a href="{h}">{t}</a>' for h, t in links)
    return f"<!doctype html><html><head><title>{title}</title></head><body>{bar}{body}</body></html>"


class FlowTestCase(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()

    def tearDown(self):
        shutil.rmtree(self.dir, ignore_errors=True)

    def write(self, name, text):
        p = os.path.join(self.dir, name)
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, "w", encoding="utf-8") as fh:
            fh.write(text)

    def describe(self, manifest=None):
        return flow.describe(self.dir, manifest)

    @staticmethod
    def edges(result):
        return {(e["from"], e["to"]): e["kind"] for e in result["edges"]}


class MockBarTests(FlowTestCase):
    def setUp(self):
        super().setUp()
        self.write("1-lista.html", page("Paso 1 · Lista", "Paso 1 de 3", [("2-crear.html", "Siguiente →")],
                                        '<a href="2-crear.html" class="btn">Editar</a>'))
        self.write("2-crear.html", page("Paso 2 · Crear", "Paso 2 de 3",
                                        [("1-lista.html", "← Anterior"), ("3-vender.html", "Siguiente →")]))
        self.write("3-vender.html", page("Paso 3 · Vender", "Paso 3 de 3",
                                         [("2-crear.html", "← Anterior"), ("3b-falla.html", "Si falla →")]))
        self.write("3b-falla.html", page("Paso 3b · Falla", "Paso 3 · si falla", [("3-vender.html", "← Volver")]))
        self.write("8-otra.html", page("Variante · Otra", "Variante: otra", [("1-lista.html", "← Anterior")]))
        self.write("9-sola.html", page("Paso 9 · Sola", "Step 4 of 4", [("http://example.com/x.html", "Next →")]))

    def test_screens(self):
        r = self.describe()
        rows = [(s["key"], s["kind"], s["step"], s["label"], s["title"]) for s in r["screens"]]
        self.assertEqual(rows, [
            ("1-lista.html", "step", 1, "1", "Lista"),
            ("2-crear.html", "step", 2, "2", "Crear"),
            ("3-vender.html", "step", 3, "3", "Vender"),
            ("3b-falla.html", "variant", 3, "3b", "Falla"),
            ("8-otra.html", "variant", 8, "8", "Variante · Otra"),  # the tag decides the kind only
            ("9-sola.html", "step", 9, "9", "Sola"),  # the file prefix wins over "Step 4 of 4"
        ])
        for s in r["screens"]:
            self.assertIsNone(s["compare_with"])

    def test_edges(self):
        e = self.edges(self.describe())
        self.assertEqual(e[("1-lista.html", "2-crear.html")], "next")  # next wins over the "Editar" link
        self.assertEqual(e[("2-crear.html", "3-vender.html")], "next")
        self.assertEqual(e[("3-vender.html", "3b-falla.html")], "next")
        # back links are not edges ...
        self.assertNotIn(("2-crear.html", "1-lista.html"), e)
        # ... except for a variant without incoming edges: it hangs from the back target
        self.assertEqual(e[("1-lista.html", "8-otra.html")], "variant")
        self.assertNotIn(("3-vender.html", "3b-falla.html", "variant"), [(a, b, k) for (a, b), k in e.items() if k == "variant"])
        # external links, index.html and self links are ignored
        self.assertFalse(any("index.html" in pair for pair in e))
        self.assertFalse(any(a == b for a, b in e))
        self.assertEqual(len(e), len(self.describe()["edges"]))  # deduped


class DataNextTests(FlowTestCase):
    def setUp(self):
        super().setUp()
        self.write("1-lista.html", page("Lista", None, (), '<div><button data-next="2-modal.html">Nuevo <b>combo</b></button></div>'))
        self.write("2-modal.html", page("Modal", None, (), '<span><a href="3-fin.html" data-next="3-fin.html">Guardar</a></span>'))
        self.write("3-fin.html", page("Fin", None, (), "<p>listo</p>"))

    def test_screens_carry_next_and_previous(self):
        r = self.describe()
        by = {s["key"]: s for s in r["screens"]}
        self.assertEqual(by["1-lista.html"]["next_to"], "2-modal.html")
        self.assertEqual(by["1-lista.html"]["next_label"], "Nuevo combo")
        self.assertEqual(by["2-modal.html"]["prev_to"], "1-lista.html")
        self.assertEqual(by["2-modal.html"]["prev_label"], "Nuevo combo")
        self.assertEqual(by["3-fin.html"]["prev_label"], "Guardar")
        self.assertIsNone(by["3-fin.html"]["next_to"])
        self.assertIsNone(by["1-lista.html"]["prev_to"])

    def test_edges_follow_data_next(self):
        self.assertEqual(self.edges(self.describe()),
                         {("1-lista.html", "2-modal.html"): "next", ("2-modal.html", "3-fin.html"): "next"})

    def test_data_next_wins_over_the_numeric_chain(self):
        self.write("1-lista.html", page("Lista", None, (), '<button data-next="3-fin.html">Saltar</button>'))
        self.assertEqual(self.edges(self.describe())[("1-lista.html", "3-fin.html")], "next")
        self.assertNotIn(("1-lista.html", "2-modal.html"), self.edges(self.describe()))

    def test_unknown_target_or_old_artifacts_change_nothing(self):
        self.write("1-lista.html", page("Lista", None, (), '<button data-next="nope.html">x</button>'))
        by = {s["key"]: s for s in self.describe()["screens"]}
        self.assertIsNone(by["1-lista.html"]["next_to"])
        self.write("1-lista.html", page("Lista", None, (), "<button>x</button>"))
        self.write("2-modal.html", page("Modal", None, (), "<p>m</p>"))
        r = self.describe()
        self.assertTrue(all(s["next_to"] is None and s["prev_to"] is None for s in r["screens"]))

    def test_manifest_edges_still_win(self):
        r = self.describe({"edges": [{"from": "1-lista.html", "to": "3-fin.html"}]})
        self.assertEqual(self.edges(r), {("1-lista.html", "3-fin.html"): "next"})


class ClassifyTests(FlowTestCase):
    def test_prefix_decides_number_and_tag_decides_kind(self):
        self.write("06-x.html", page("X", "Variante: x"))
        self.write("4b-y.html", page("Y", "Paso 4 de 5"))
        self.write("z.html", page("Z", "Paso 2 · si falla"))
        self.write("w.html", page("W", "Variante: sin número"))
        self.write("v.html", page("V", "Step 7 of 9"))
        rows = {s["key"]: (s["kind"], s["step"], s["label"]) for s in self.describe()["screens"]}
        self.assertEqual(rows["06-x.html"], ("variant", 6, "6"))
        self.assertEqual(rows["4b-y.html"], ("step", 4, "4b"))
        self.assertEqual(rows["z.html"], ("variant", 2, "2"))  # no prefix: the tag gives the number
        self.assertEqual(rows["w.html"], ("variant", None, "V"))  # no number anywhere
        self.assertEqual(rows["v.html"], ("step", 7, "7"))


class IndexOrderTests(FlowTestCase):
    def test_index_card_order_and_query_keys(self):
        for name in ("a.html", "b.html", "c.html", "d.html", "_parcial.html", ".oculta.html"):
            self.write(name, page(name.split(".")[0].upper()))
        self.write("index.html", page("Índice", body=(
            '<a class="card" href="c.html">C</a><a class="card" href="./a.html">A</a>'
            '<iframe src="b.html?s=uno"></iframe><iframe src="b.html?s=dos#x"></iframe>'
            '<a href="c.html">otra vez C</a><a href="https://example.com/z.html">fuera</a>'
            '<a href="../spec.md">spec</a><iframe src="${q}.html?s=${s}"></iframe>'
            '<a href="sub/e.html">sub</a><a href="#">nada</a>'
        )))
        keys = [s["key"] for s in self.describe()["screens"]]
        self.assertEqual(keys, ["c.html", "a.html", "b.html?s=uno", "b.html?s=dos#x", "d.html"])

    def test_index_built_in_js_gives_the_order(self):
        names = ["pide-acceso", "superadmin", "correo", "activar", "banner", "terminado"]
        for name in names:
            self.write(f"{name}.html", page(name.title()))
        rows = ",".join(f"['{n}','{i + 1} · {n}']" for i, n in enumerate(names))
        self.write("index.html", "<title>Índice</title><div id=g></div><script>"
                   f"const screens=[{rows}];const x='nada';"
                   "g.innerHTML=screens.map(([f,t])=>`<a href=\"${f}.html\">${t}</a>`).join('')</script>")
        r = self.describe()
        self.assertEqual([s["key"] for s in r["screens"]], [f"{n}.html" for n in names])
        self.assertEqual([s["label"] for s in r["screens"]], ["1", "2", "3", "4", "5", "6"])
        self.assertEqual(r["edges"], [])  # nothing numbered by name or "Step N of M": no invented chain

    def test_unnumbered_alternatives_are_not_chained(self):
        self.write("a.html", page("Opción A"))
        self.write("b.html", page("Opción B"))
        self.write("index.html", "<script>for (const f of ['a','b']) load(f + '.html?s=efectivo')</script>")
        self.assertEqual(self.describe()["edges"], [])

    def test_query_keyed_screens_share_the_file(self):
        self.write("a.html", page("Paso 1 · Cobro", links=[("a.html?s=ok", "Siguiente")]))
        self.write("index.html", '<iframe src="a.html?s=nuevo"></iframe><iframe src="a.html?s=ok"></iframe>')
        r = self.describe()
        self.assertEqual([s["title"] for s in r["screens"]], ["Cobro", "Cobro"])
        self.assertEqual(self.edges(r), {("a.html?s=nuevo", "a.html?s=ok"): "next"})


class NoIndexTests(FlowTestCase):
    def test_natural_order_and_chain(self):
        for name in ("10-final.html", "2-segundo.html", "4b-alterno.html", "4-cuarto.html", "1-primero.html"):
            self.write(name, "<html><body>sin título</body></html>")
        r = self.describe()
        keys = [s["key"] for s in r["screens"]]
        self.assertEqual(keys, ["1-primero.html", "2-segundo.html", "4-cuarto.html", "4b-alterno.html", "10-final.html"])
        self.assertEqual([s["title"] for s in r["screens"]][:2], ["Primero", "Segundo"])
        self.assertEqual(r["screens"][3]["kind"], "variant")
        self.assertEqual(r["screens"][3]["label"], "4b")
        # no "next" anchors at all: the steps are chained in order (variants left out)
        self.assertEqual(r["edges"], [
            {"from": "1-primero.html", "to": "2-segundo.html", "kind": "next"},
            {"from": "2-segundo.html", "to": "4-cuarto.html", "kind": "next"},
            {"from": "4-cuarto.html", "to": "10-final.html", "kind": "next"},
        ])

    def test_unnumbered_screens_are_steps_in_order(self):
        for name in ("pide-acceso.html", "activar.html", "correo.html"):
            self.write(name, page(name))
        r = self.describe()
        self.assertEqual([(s["key"], s["step"], s["label"]) for s in r["screens"]],
                         [("activar.html", 1, "1"), ("correo.html", 2, "2"), ("pide-acceso.html", 3, "3")])
        self.assertEqual(r["edges"], [])  # their order is only alphabetical: no "next" chain

    def test_tag_numbered_screens_are_chained(self):
        self.write("x.html", page("X", "Paso 1 de 2"))
        self.write("y.html", page("Y", "Paso 2 de 2"))
        self.assertEqual(self.edges(self.describe()), {("x.html", "y.html"): "next"})

    def test_non_utf8_file_names_are_skipped(self):
        bad = os.path.join(os.fsencode(self.dir), b"2-caf\xe9.html")
        with open(bad, "wb") as fh:
            fh.write(b"<title>x</title>")
        self.write("1-ok.html", page("Ok"))
        r = self.describe()
        self.assertEqual([s["key"] for s in r["screens"]], ["1-ok.html"])
        import json
        json.dumps(r).encode("utf-8")

    def test_links_and_broken_html(self):
        self.write("1-a.html", "<html><title>Uno</title><body><a href='2-b.html'><span>Ver <b>detalle</a><div><a href=3-c.html>x")
        self.write("2-b.html", "<<<>>> <a href=\"1-a.html\" aria-label=\"Volver\"></a> &broken; <script>if(a<b)</script>")
        self.write("3-c.html", "")
        r = self.describe()
        e = self.edges(r)
        self.assertEqual(e[("1-a.html", "3-c.html")], "link")
        self.assertNotIn(("2-b.html", "1-a.html"), e)  # aria-label "Volver" = back link
        # no "next" anchor anywhere: steps chained, which upgrades the 1 -> 2 link
        self.assertEqual(e[("1-a.html", "2-b.html")], "next")
        self.assertEqual(e[("2-b.html", "3-c.html")], "next")
        self.assertEqual(r["screens"][0]["title"], "Uno")

    def test_only_first_64k_is_read(self):
        self.write("1-a.html", "<title>A</title>" + ("x" * (70 * 1024)) + '<a href="2-b.html">Siguiente</a>')
        self.write("2-b.html", "<title>B</title>")
        r = self.describe()
        self.assertEqual(r["edges"], [{"from": "1-a.html", "to": "2-b.html", "kind": "next"}])  # chained, not parsed

    def test_natural_key(self):
        names = ["10-x", "2-x", "4b-a", "4-a"]
        self.assertEqual(sorted(names, key=flow.natural_key), ["2-x", "4-a", "4b-a", "10-x"])


class ManifestOverrideTests(FlowTestCase):
    def test_manifest_screens_and_edges_win(self):
        self.write("1-hoy.html", page("Hoy"))
        self.write("2-nuevo.html", page("Nuevo"))
        manifest = {
            "screens": [
                {"key": "2-nuevo.html", "title": "Pantalla nueva"},
                {"key": "1-hoy.html", "kind": "reference", "compare_with": "2-nuevo.html", "label": "R"},
            ],
            "edges": [{"from": "1-hoy.html", "to": "2-nuevo.html", "kind": "link"}],
        }
        r = self.describe(manifest)
        self.assertEqual([s["key"] for s in r["screens"]], ["2-nuevo.html", "1-hoy.html"])
        self.assertEqual(r["screens"][0]["title"], "Pantalla nueva")
        self.assertEqual(r["screens"][0]["step"], 2)
        self.assertEqual(r["screens"][1]["kind"], "reference")
        self.assertEqual(r["screens"][1]["compare_with"], "2-nuevo.html")
        self.assertEqual(r["edges"], [{"from": "1-hoy.html", "to": "2-nuevo.html", "kind": "link"}])

    def test_manifest_screens_only_infers_edges(self):
        self.write("1-a.html", page("A", links=[("2-b.html", "Continuar")]))
        self.write("2-b.html", page("B"))
        r = self.describe({"screens": [{"key": "1-a.html"}, {"key": "2-b.html"}]})
        self.assertEqual(self.edges(r), {("1-a.html", "2-b.html"): "next"})


class FixtureSmokeTests(unittest.TestCase):
    """The bundled synthetic flows in tests/fixtures (read only)."""

    def folder(self, name):
        return os.path.join(FIXTURES_DIR, "acme-briefs/shop/maquetas", name)

    def test_spanish_flow(self):
        r = flow.describe(self.folder("combos"))
        self.assertEqual(len(r["screens"]), 7)
        keys = [s["key"] for s in r["screens"]]
        self.assertEqual(keys[0], "1-lista.html")
        steps = [s for s in r["screens"] if s["kind"] == "step"]
        self.assertEqual([s["step"] for s in steps], [1, 2, 3, 4, 5])
        self.assertEqual([(s["kind"], s["label"]) for s in r["screens"][5:]], [("variant", "6"), ("variant", "7")])
        nexts = {(e["from"], e["to"]) for e in r["edges"] if e["kind"] == "next"}
        for a, b in zip(keys[:4], keys[1:5]):
            self.assertIn((a, b), nexts)
        self.assertEqual(r["screens"][0]["title"], "Lista de combos")

    def test_english_flow(self):
        r = flow.describe(self.folder("renew"))
        self.assertEqual(len(r["screens"]), 7)
        by_key = {s["key"]: s for s in r["screens"]}
        self.assertEqual((by_key["4b-receipt-balance.html"]["kind"], by_key["4b-receipt-balance.html"]["step"],
                          by_key["4b-receipt-balance.html"]["label"]), ("variant", 4, "4b"))
        self.assertEqual((by_key["5-on-time.html"]["kind"], by_key["5-on-time.html"]["label"]), ("variant", "5"))
        self.assertEqual(by_key["5b-on-time-receipt.html"]["label"], "5b")
        self.assertEqual(by_key["1-overdue.html"]["title"], "Customer is overdue")
        nexts = {(e["from"], e["to"]) for e in r["edges"] if e["kind"] == "next"}
        self.assertIn(("1-overdue.html", "2-invoice.html"), nexts)
        self.assertIn(("3-partial.html", "4-receipt.html"), nexts)
        self.assertIn(("4-receipt.html", "4b-receipt-balance.html"), nexts)


if __name__ == "__main__":
    unittest.main()
