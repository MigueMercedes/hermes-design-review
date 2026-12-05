import glob
import os
import random
import shutil
import sys
import tempfile
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from artifacts_core import decisions as d  # noqa: E402

try:
    from tests import FIXTURES, FIXTURES_DIR
except Exception:  # pragma: no cover
    FIXTURES = ""
    FIXTURES_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fixtures")

# Style 1: plain lines, no list markers, "Escribe:" without bold.
SAMPLE_PLAIN = """# Decisiones: combos de temporada

Marca `[x]` y escribe lo que quieras en **Escribe:**. Spec: `x.md`.

### C1. Un plan por combo
Un combo lleva como máximo 1 plan.
[ ] Recomendación: Máximo 1 plan por combo.
[ ] Alternativa: Permitir plan a RD$0.
Escribe:

### C2. Cómo se reparte el descuento
La oferta puede abaratar el plan.
[ ] Recomendación: Precio fijo por línea.
[ ] Alternativa: Un descuento total.
Escribe:
"""

# Style 2: list markers, bold labels, padded marks, answers on the next line, Hermes replies,
# "---" separators, non-matching headings, option continuation lines.
SAMPLE_LIST = """# Decisiones: día de pago fijo

> Cómo responder: marca `[x]` y escribe en **Escribe:**.

---

## 1. Contexto
Texto que no es una decisión.

### D2. Día de pago de un cliente nuevo
- [x ] **Recomendación:** el día en que se inscribe.
- [ ] **Alternativa:** preguntar siempre el día.

**Escribe:**

---

### D5. Fecha de ingreso
- [ x] **Recomendación:** guardar la fecha de la primera inscripción, aunque se
  reinscriba. Para los clientes antiguos, sacarla del sistema anterior.
- [ ] **Alternativa:** que la fecha se reinicie.

**Escribe:**
 toma en cuenta que Ana usa una cuenta compartida
segunda línea de la respuesta

> **Hermes:** Anotado. [x] ok

---

### A4. La ficha «0» aparece como cliente
- [ ] **Recomendación:** sacarla de los clientes.
- [ ] **Alternativa:** dejarla como está.
- [x] como respondiste abajo
**Escribe:**
dame contexto que no entendi

### Extra. Pagos recurrentes
- [x] **Recomendación:** no es un bloque (la clave no tiene número).

### M1. ✅ Renovar a un cliente atrasado: APROBADA (26-nov)
Solo texto, sin opciones.

### R3. Cuenta de Ana
- [] **Recomendación:** crearla ya.
- [  ] **Alternativa:** más adelante.

**Escribe:** (correo de Ana)
"""


def diff_region(old: str, new: str):
    """(start, old_middle, new_middle) of the single differing region."""
    p = 0
    while p < min(len(old), len(new)) and old[p] == new[p]:
        p += 1
    s = 0
    while s < min(len(old), len(new)) - p and old[len(old) - 1 - s] == new[len(new) - 1 - s]:
        s += 1
    return p, old[p:len(old) - s], new[p:len(new) - s]


def fixture_files():
    """The bundled decisions files, plus every one in the optional $ARTIFACTS_TEST_FIXTURES corpus."""
    files = sorted(glob.glob(os.path.join(FIXTURES_DIR, "**", "decision*.md"), recursive=True))
    if FIXTURES and os.path.isdir(FIXTURES):
        for pattern in ("decisiones*.md", "decisions*.md"):
            files += sorted(glob.glob(os.path.join(FIXTURES, "**", pattern), recursive=True))
    return [f for f in files if os.path.isfile(f)]


class ParseTests(unittest.TestCase):
    def test_plain_style(self):
        doc = d.parse(SAMPLE_PLAIN)
        self.assertEqual(doc.title, "Decisiones: combos de temporada")
        self.assertIn("Marca `[x]`", doc.intro)
        self.assertEqual([b.key for b in doc.blocks], ["C1", "C2"])
        c1 = doc.block("C1")
        self.assertEqual(c1.title, "Un plan por combo")
        self.assertEqual(c1.context, "Un combo lleva como máximo 1 plan.")
        self.assertEqual([(o.label, o.text, o.checked) for o in c1.options], [
            ("Recomendación", "Máximo 1 plan por combo.", False),
            ("Alternativa", "Permitir plan a RD$0.", False),
        ])
        self.assertTrue(c1.has_text)
        self.assertEqual(c1.text, "")
        self.assertEqual((doc.total, doc.answered), (2, 0))

    def test_list_style(self):
        doc = d.parse(SAMPLE_LIST)
        keys = [b.key for b in doc.blocks]
        self.assertEqual(keys, ["D2", "D5", "A4", "M1", "R3"])  # "## 1." and "### Extra." are text
        d2 = doc.block("D2")
        self.assertTrue(d2.options[0].checked)  # "[x ]"
        self.assertEqual(d2.options[0].label, "Recomendación")
        self.assertEqual(d2.options[0].text, "el día en que se inscribe.")
        self.assertTrue(d2.answered)
        d5 = doc.block("D5")
        self.assertTrue(d5.options[0].checked)  # "[ x]"
        self.assertIn("reinscriba. Para los clientes", d5.options[0].text)  # continuation line
        self.assertEqual(d5.text, "toma en cuenta que Ana usa una cuenta compartida\nsegunda línea de la respuesta")
        self.assertIn("Hermes", d5.context)
        self.assertEqual(len(d5.options), 2)  # "[x] ok" inside the quote is not an option
        a4 = doc.block("A4")
        self.assertEqual(a4.options[2].label, "")
        self.assertEqual(a4.options[2].text, "como respondiste abajo")
        self.assertTrue(a4.options[2].checked)
        self.assertEqual(a4.text, "dame contexto que no entendi")
        m1 = doc.block("M1")
        self.assertEqual(m1.title, "✅ Renovar a un cliente atrasado: APROBADA (26-nov)")
        self.assertFalse(m1.answerable)
        r3 = doc.block("R3")
        self.assertFalse(r3.options[0].checked)  # "[]"
        self.assertFalse(r3.options[1].checked)  # "[  ]"
        self.assertEqual(r3.text, "(correo de Ana)")
        self.assertEqual(doc.total, 4)  # M1 has nothing to answer
        self.assertEqual(doc.answered, 4)

    def test_to_json_shape(self):
        j = d.parse(SAMPLE_PLAIN).to_json()
        self.assertEqual(set(j), {"exists", "file", "rev", "title", "intro", "intro_text", "total", "answered",
                                  "items"})
        item = j["items"][0]
        self.assertEqual(set(item), {"key", "title", "context", "answered", "options", "has_text", "text"})
        self.assertEqual(set(item["options"][0]), {"index", "label", "text", "checked"})

    def test_block_ends_at_same_level_heading_and_rule(self):
        text = "## A1. Uno\n[ ] a\n## Otra sección\n[ ] fuera\n### B1. Dos\n[ ] b\n---\n[ ] fuera\n"
        doc = d.parse(text)
        self.assertEqual(len(doc.block("A1").options), 1)
        self.assertEqual(len(doc.block("B1").options), 1)

    def test_duplicate_keys_are_addressable(self):
        doc = d.parse("### C1. Uno\n[ ] a\n### C1. Otra vez\n[ ] b\n")
        self.assertEqual([b.key for b in doc.blocks], ["C1", "C1~2"])

    def test_english_grammar(self):
        doc = d.parse("# Decisions\n\n## Q1. Pick one\n- [ ] **Recommendation:** yes\n- [X] Option B: no\nNotes: maybe\n")
        q1 = doc.block("Q1")
        self.assertEqual(q1.options[0].label, "Recommendation")
        self.assertEqual(q1.options[1].label, "Option B")
        self.assertTrue(q1.options[1].checked)
        self.assertEqual(q1.text, "maybe")


class RoundTripTests(unittest.TestCase):
    def assert_round_trip(self, text):
        doc = d.parse(text)
        for b in doc.blocks:
            self.assertEqual(d.apply(text, b.key), text)
            for o in b.options:
                self.assertEqual(d.apply(text, b.key, option_index=o.index), text)  # no change requested
            if b.has_text:
                self.assertEqual(d.apply(text, b.key, text_value=b.text), text)

    def test_inline_samples(self):
        for sample in (SAMPLE_PLAIN, SAMPLE_LIST):
            self.assert_round_trip(sample)
            self.assert_round_trip(sample.replace("\n", "\r\n"))
            self.assert_round_trip(sample.rstrip("\n"))
            self.assert_round_trip("\ufeff" + sample)

    def test_fixture_files_byte_for_byte(self):
        files = fixture_files()
        self.assertGreaterEqual(len(files), 3)  # the bundled ones always run
        with tempfile.TemporaryDirectory() as tmp:
            for i, src in enumerate(files):
                folder = os.path.join(tmp, f"a{i}")
                os.makedirs(folder)
                dst = os.path.join(folder, "decisiones.md")
                shutil.copyfile(src, dst)
                with open(dst, "rb") as fh:
                    original = fh.read()
                text = original.decode("utf-8")
                self.assert_round_trip(text)
                # every unchecked option: check then uncheck (non-exclusive) restores the original
                doc = d.parse(text)
                for b in doc.blocks:
                    for o in b.options:
                        if o.checked:
                            continue
                        on = d.apply(text, b.key, option_index=o.index, checked=True, exclusive=False)
                        s, e = o.mark_span
                        self.assertEqual(on, text[:s] + "x" + text[e:])
                        off = d.apply(on, b.key, option_index=o.index, checked=False, exclusive=False)
                        if text[o.mark_span[0]:o.mark_span[1]] == " ":
                            self.assertEqual(off, text, f"{src} {b.key} option {o.index}")
                # load()/save() through the folder keeps the bytes
                loaded = d.load(folder)
                self.assertEqual(loaded.file, "decisiones.md")
                d.save(folder, loaded.text, loaded.rev, data=os.path.join(tmp, "data"))
                with open(dst, "rb") as fh:
                    self.assertEqual(fh.read(), original)

    def test_fixture_files_edits_touch_only_one_region(self):
        for src in fixture_files():
            with open(src, "rb") as fh:
                text = fh.read().decode("utf-8")
            doc = d.parse(text)
            for b in doc.blocks:
                if not b.has_text:
                    continue
                new = d.apply(text, b.key, text_value="respuesta nueva\ncon dos líneas")
                start, old_mid, new_mid = diff_region(text, new)
                self.assertGreaterEqual(start, b.text_span[0])
                self.assertLessEqual(start + len(old_mid), b.text_span[1])
                again = d.parse(new).block(b.key)
                self.assertEqual(again.text, "respuesta nueva\ncon dos líneas")
                # everything else parses the same
                self.assertEqual([x.key for x in d.parse(new).blocks], [x.key for x in doc.blocks])


class FixtureParseTests(unittest.TestCase):
    def test_bundled_fixtures(self):
        def load(rel):
            with open(os.path.join(FIXTURES_DIR, rel), encoding="utf-8") as fh:
                return d.parse(fh.read())

        es = load("acme-briefs/shop/maquetas/combos/decisiones.md")
        self.assertEqual(([b.key for b in es.blocks], es.total, es.answered), (["C1", "C2", "C3"], 3, 0))
        self.assertEqual(es.block("C1").options[0].label, "Recomendación")
        en = load("acme-briefs/shop/maquetas/renew/decisions.md")
        self.assertEqual(([b.key for b in en.blocks], en.total, en.answered), (["D1", "D2", "D3"], 2, 1))
        self.assertEqual(en.block("D2").text, "keep the receipt short\nsecond line of the answer")
        self.assertEqual(en.block("D2").options[0].label, "Recommendation")
        lst = load("decisiones-lista.md")
        self.assertEqual([b.key for b in lst.blocks], ["D2", "D5", "M1"])  # the fenced Z9 is not a block
        d5 = lst.block("D5")
        self.assertEqual(len(d5.options), 2)  # the fenced "- [x]" is not an option
        self.assertIn("```", d5.context)
        self.assertEqual(d5.text, "toma en cuenta que Ana usa una cuenta compartida\nsegunda línea de la respuesta")


class CodeFenceTests(unittest.TestCase):
    TEXT = ("### C1. Formato\nEjemplo:\n```md\n- [x] Recomendación: ejemplo\n---\n### Z9. Falso\n"
            "- [ ] dentro\n```\n- [ ] Si\n- [ ] No\nEscribe:\n\n### C2. Otra\n~~~~\n# no es título\n~~~~\n"
            "- [ ] a\n")

    def test_fenced_lines_are_plain_text(self):
        doc = d.parse(self.TEXT)
        self.assertEqual([b.key for b in doc.blocks], ["C1", "C2"])
        c1 = doc.block("C1")
        self.assertEqual([o.text for o in c1.options], ["Si", "No"])
        self.assertTrue(c1.has_text)
        self.assertIn("### Z9. Falso", c1.context)
        self.assertEqual(len(doc.block("C2").options), 1)
        self.assertEqual(doc.total, 2)

    def test_edits_never_touch_bytes_inside_a_fence(self):
        out = d.apply(self.TEXT, "C1", option_index=0, checked=True)  # exclusive, as the viewer does
        self.assertIn("```md\n- [x] Recomendación: ejemplo\n", out)
        self.assertIn("- [x] Si\n", out)
        start, old_mid, new_mid = diff_region(self.TEXT, out)
        self.assertEqual((old_mid, new_mid), (" ", "x"))

    def test_fence_in_the_intro_hides_title_and_blocks(self):
        doc = d.parse("```\n# no\n### Q1. no\n- [ ] no\n```\n# Real\n### Q2. Yes\n- [ ] ok\n")
        self.assertEqual((doc.title, [b.key for b in doc.blocks]), ("Real", ["Q2"]))


class AnswerSafetyTests(unittest.TestCase):
    BLOCK = "### C4. Algo\n- [ ] Si\n- [ ] No\nEscribe:\n\n### C5. Otra\n[ ] a\nNotes:\n"

    def test_answer_lines_that_look_like_options_or_fields_stay_inside(self):
        value = "De acuerdo\n- [ ] revisar con Ana\nNotas: llamar el lunes\n[x] hecho\n```\n**Write:** x"
        out = d.apply(self.BLOCK, "C4", text_value=value)
        doc = d.parse(out)
        self.assertEqual(len(doc.block("C4").options), 2)
        self.assertEqual(doc.block("C4").text, value)
        self.assertEqual([b.key for b in doc.blocks], ["C4", "C5"])
        self.assertEqual(d.apply(out, "C4", text_value=value), out)  # idempotent
        again = d.apply(out, "C4", text_value="Otra respuesta")
        self.assertEqual(again, self.BLOCK.replace("Escribe:\n", "Escribe: Otra respuesta\n"))  # no leftovers

    def test_backslashes_read_back_exactly(self):
        for value in ("a\n\\[x] b", "a\n\\\\[ ] b", "a\nNotas\\: x", "a\n\\```", "a\n\\[abc]"):
            out = d.apply(self.BLOCK, "C4", text_value=value)
            self.assertEqual(d.parse(out).block("C4").text, value, value)

    def test_random_answers_keep_the_structure(self):
        rng = random.Random(7)
        pieces = ["ok", "- [ ] x", "[x] y", "* [X] z", "Notas: n", "**Escribe:** e", "Write: w", "```", "~~~",
                  "  - [ ] i", "\\[x] e", "## h", "---", "### C9. fake", "texto [x] en medio", "Comment : c"]
        base = d.parse(self.BLOCK)
        for _ in range(300):
            value = "\n".join(rng.choice(pieces) for _ in range(rng.randint(1, 5)))
            out = d.apply(self.BLOCK, "C4", text_value=value)
            doc = d.parse(out)
            self.assertEqual([(b.key, len(b.options), b.has_text) for b in doc.blocks],
                             [(b.key, len(b.options), b.has_text) for b in base.blocks], value)
            self.assertEqual(d.apply(out, "C4", text_value=value), out, value)
            self.assertEqual(d.apply(d.apply(out, "C4", text_value="v2"), "C4", text_value=""),
                             self.BLOCK, value)

    def test_lone_surrogates_are_refused(self):
        for bad in ("ok \udcff", "x\ud800"):
            with self.assertRaises(d.DecisionsError):
                d.apply(self.BLOCK, "C4", text_value=bad)


class IntroTextTests(unittest.TestCase):
    def test_intro_text_strips_markdown_noise(self):
        doc = d.parse("# T\n\n> Cómo responder: marca `[x]`\n> y escribe.\n\n---\n\n### C1. A\n[ ] b\n")
        j = doc.to_json()
        self.assertIn("> Cómo", j["intro"])  # raw stays raw
        self.assertEqual(j["intro_text"], "Cómo responder: marca [x] y escribe.")
        self.assertEqual(d.empty_json()["intro_text"], "")


class ApplyTests(unittest.TestCase):
    def test_check_writes_x_and_exclusive_unchecks_others(self):
        out = d.apply(SAMPLE_PLAIN, "C1", option_index=1, checked=True)
        self.assertIn("[x] Alternativa: Permitir", out)
        out2 = d.apply(out, "C1", option_index=0, checked=True)
        self.assertIn("[x] Recomendación: Máximo", out2)
        self.assertIn("[ ] Alternativa: Permitir", out2)
        # C2 untouched
        self.assertEqual(out2.split("### C2")[1], SAMPLE_PLAIN.split("### C2")[1])

    def test_exclusive_resets_padded_marks(self):
        out = d.apply(SAMPLE_LIST, "D2", option_index=1, checked=True)
        self.assertIn("- [ ] **Recomendación:** el día", out)
        self.assertIn("- [x] **Alternativa:** preguntar", out)
        start, old_mid, new_mid = diff_region(SAMPLE_LIST, out)
        self.assertLess(len(old_mid), 80)  # only the two brackets region changed

    def test_non_exclusive_keeps_others(self):
        out = d.apply(SAMPLE_LIST, "D2", option_index=1, checked=True, exclusive=False)
        doc = d.parse(out)
        self.assertEqual([o.checked for o in doc.block("D2").options], [True, True])

    def test_uncheck(self):
        out = d.apply(SAMPLE_LIST, "D5", option_index=0, checked=False)
        self.assertIn("- [ ] **Recomendación:** guardar", out)

    def test_text_on_empty_answer(self):
        out = d.apply(SAMPLE_PLAIN, "C1", text_value="Me gusta así")
        self.assertIn("Escribe: Me gusta así\n\n### C2", out)
        self.assertEqual(d.parse(out).block("C1").text, "Me gusta así")
        self.assertTrue(d.parse(out).block("C1").answered)

    def test_multiline_answer_replaces_continuation_lines(self):
        out = d.apply(SAMPLE_LIST, "D5", text_value="nueva\nrespuesta larga")
        self.assertIn("**Escribe:** nueva\nrespuesta larga\n\n> **Hermes:** Anotado.", out)
        self.assertNotIn("toma en cuenta", out)
        self.assertEqual(d.parse(out).block("D5").text, "nueva\nrespuesta larga")

    def test_multiline_answer_blank_lines_and_headings_are_kept_inside(self):
        out = d.apply(SAMPLE_PLAIN, "C1", text_value="uno\n\n## dos\n---\ntres")
        b = d.parse(out).block("C1")
        self.assertIn("uno", b.text)
        self.assertIn("tres", b.text)
        self.assertEqual([x.key for x in d.parse(out).blocks], ["C1", "C2"])

    def test_clear_answer(self):
        out = d.apply(SAMPLE_LIST, "A4", text_value="")
        self.assertIn("- [x] como respondiste abajo\n**Escribe:**\n\n### Extra.", out)
        self.assertEqual(d.parse(out).block("A4").text, "")

    def test_crlf_preserved(self):
        crlf = SAMPLE_LIST.replace("\n", "\r\n")
        out = d.apply(crlf, "D5", text_value="a\nb")
        out = d.apply(out, "D2", option_index=1, checked=True)
        self.assertNotIn("\n", out.replace("\r\n", ""))
        self.assertIn("**Escribe:** a\r\nb\r\n", out)
        self.assertEqual(d.parse(out).block("D5").text, "a\nb")

    def test_no_trailing_newline(self):
        text = "### C1. Uno\n[ ] a\n[ ] b\nEscribe:"
        out = d.apply(text, "C1", text_value="hola\nmundo")
        self.assertEqual(out, "### C1. Uno\n[ ] a\n[ ] b\nEscribe: hola\nmundo")
        out2 = d.apply(out, "C1", option_index=1, checked=True)
        self.assertEqual(out2, "### C1. Uno\n[ ] a\n[x] b\nEscribe: hola\nmundo")
        self.assertFalse(out2.endswith("\n"))

    def test_errors(self):
        with self.assertRaises(d.UnknownDecision):
            d.apply(SAMPLE_PLAIN, "Z9", option_index=0, checked=True)
        with self.assertRaises(d.DecisionsError):
            d.apply(SAMPLE_PLAIN, "C1", option_index=5, checked=True)
        with self.assertRaises(d.DecisionsError):
            d.apply(SAMPLE_LIST, "M1", text_value="x")


class FileTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.data = os.path.join(self.tmp, "data")
        self.folder = os.path.join(self.tmp, "art")
        os.makedirs(self.folder)
        self.path = os.path.join(self.folder, "decisiones.md")
        with open(self.path, "w", encoding="utf-8", newline="") as fh:
            fh.write(SAMPLE_PLAIN)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_lookup_order_and_missing(self):
        self.assertFalse(d.load(self.tmp).exists)
        en = os.path.join(self.folder, "decisions.md")
        with open(en, "w") as fh:
            fh.write("# x\n")
        self.assertEqual(d.load(self.folder).file, "decisiones.md")
        os.unlink(self.path)
        self.assertEqual(d.load(self.folder).file, "decisions.md")

    def test_update_and_rev(self):
        doc = d.load(self.folder)
        self.assertEqual(doc.rev, str(os.stat(self.path).st_mtime_ns))
        new = d.update(self.folder, "C1", option_index=0, checked=True, expected_rev=doc.rev, data=self.data)
        self.assertNotEqual(new.rev, doc.rev)
        self.assertTrue(new.block("C1").options[0].checked)

    def test_stale_rev_conflict(self):
        doc = d.load(self.folder)
        time.sleep(0.01)
        with open(self.path, "a", encoding="utf-8") as fh:  # someone else edits the file
            fh.write("\n### C3. Nueva\n[ ] x\n")
        with self.assertRaises(d.Conflict) as ctx:
            d.update(self.folder, "C1", option_index=0, checked=True, expected_rev=doc.rev, data=self.data)
        self.assertIn("C3", [b.key for b in ctx.exception.doc.blocks])
        with self.assertRaises(d.Conflict):
            d.save(self.folder, "x", doc.rev, data=self.data)
        with open(self.path, encoding="utf-8") as fh:
            self.assertIn("### C3. Nueva", fh.read())

    def test_rev_changes_even_with_same_mtime(self):
        doc = d.load(self.folder)
        st = os.stat(self.path)
        new = d.update(self.folder, "C1", text_value="a", expected_rev=doc.rev, data=self.data)
        os.utime(self.path, ns=(st.st_atime_ns, st.st_mtime_ns))  # pretend a coarse clock
        again = d.update(self.folder, "C1", text_value="b", expected_rev=str(st.st_mtime_ns), data=self.data)
        self.assertNotEqual(again.rev, str(st.st_mtime_ns))
        self.assertNotEqual(new.rev, doc.rev)


if __name__ == "__main__":
    unittest.main()
