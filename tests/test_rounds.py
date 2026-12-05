import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from artifacts_core import decisions, notify, rounds, server, store  # noqa: E402
from tests.test_store import StoreTestCase, html  # noqa: E402

DECISIONS = """# Decisions

---

### R1. Who pays?
- [ ] **Recommendation:** the client
- [ ] **Alternative:** the shop

**Write:**

---

### R2. Where is the text kept?
- [ ] **Recommendation:** in the account

**Write:**

---

### R3. Colour?
- [ ] **Recommendation:** green
- [ ] **Alternative:** blue

---
"""


class RoundsTestCase(StoreTestCase):
    def setUp(self):
        super().setUp()
        self.folder = self.mk("p/mock", {"1-a.html": html("A", "one"), "2-b.html": html("B", "two"),
                                         "decisions.md": DECISIONS})
        self.aid = store.adopt(self.folder)
        store.set_status(self.aid, "review")

    def answer(self, key, option=None, text=None):
        decisions.update(self.folder, key, option_index=option, checked=True if option is not None else None,
                         text_value=text)

    def revise(self):
        self.answer("R1", 0)
        self.answer("R2", text="Add a settings screen for the WhatsApp text")
        return store.set_review(self.aid, "revise", "go")


class RoundTests(RoundsTestCase):
    def test_revise_closes_answered_decisions_and_leaves_the_open_ones(self):
        self.revise()
        m = store.get(self.aid).manifest
        self.assertEqual(rounds.closed_map(m), {"R1": 1, "R2": 1})
        self.assertEqual(rounds.current_round(m), 2)
        dec = rounds.annotate(decisions.load(self.folder).to_json(), m)
        by = {i["key"]: i for i in dec["items"]}
        self.assertEqual((by["R1"]["round"], by["R2"]["round"], by["R3"]["round"]), (1, 1, None))
        self.assertEqual((dec["round"], dec["total"], dec["answered"], dec["all_total"]), (2, 1, 0, 3))
        self.assertEqual(dec["rounds"], [{"n": 1, "keys": ["R1", "R2"]}])

    def test_nothing_open_gives_an_empty_round(self):
        self.answer("R3", 0)
        self.revise()
        dec = rounds.annotate(decisions.load(self.folder).to_json(), store.get(self.aid).manifest)
        self.assertEqual((dec["total"], dec["answered"], dec["open_total"]), (0, 0, 0))

    def test_proceed_closes_the_round_and_approved_does_not(self):
        self.answer("R1", 0)
        store.set_review(self.aid, "proceed")
        self.assertEqual(rounds.closed_map(store.get(self.aid).manifest), {"R1": 1})
        store.set_status(self.aid, "review")
        self.answer("R3", 0)
        store.set_review(self.aid, "approved")
        self.assertEqual(rounds.closed_map(store.get(self.aid).manifest), {"R1": 1})

    def test_a_second_revise_closes_only_the_new_answers(self):
        self.revise()
        store.add_decision_reply(self.aid, "R2", "done", "Added screen 3")
        store.set_status(self.aid, "review")
        self.answer("R3", 1)
        store.set_review(self.aid, "revise")
        m = store.get(self.aid).manifest
        self.assertEqual(rounds.closed_map(m), {"R1": 1, "R2": 1, "R3": 2})
        self.assertEqual(rounds.current_round(m), 3)


class ReplyTests(RoundsTestCase):
    def test_every_write_needs_a_reply_before_review(self):
        self.revise()
        m = store.get(self.aid).manifest
        self.assertEqual(rounds.needs_reply(m), ["R2"])  # R1 was only ticked
        with self.assertRaises(store.InvalidValue) as cm:
            store.set_status(self.aid, "review")
        self.assertIn("R2", str(cm.exception))
        self.assertEqual(store.get(self.aid).status, "changes")
        store.add_decision_reply(self.aid, "R2", "no_fit", "A settings screen does not fit this round")
        self.assertEqual(rounds.needs_reply(store.get(self.aid).manifest), [])
        self.assertEqual(store.set_status(self.aid, "review").status, "review")

    def test_reply_rules(self):
        self.revise()
        with self.assertRaises(store.InvalidValue):
            store.add_decision_reply(self.aid, "R2", "maybe", "x")
        with self.assertRaises(store.InvalidValue):
            store.add_decision_reply(self.aid, "R2", "done", "   ")
        with self.assertRaises(store.InvalidValue):  # R3 is still open: nothing to answer yet
            store.add_decision_reply(self.aid, "R3", "done", "x")

    def test_reply_replaces_the_previous_one_of_the_same_round(self):
        self.revise()
        store.add_decision_reply(self.aid, "R2", "done", "first")
        store.add_decision_reply(self.aid, "R2", "not_done", "second")
        rs = rounds.replies(store.get(self.aid).manifest)
        self.assertEqual([(r["status"], r["text"]) for r in rs], [("not_done", "second")])


class ChangesTests(RoundsTestCase):
    def test_new_version_lists_touched_screens_with_their_cause(self):
        self.revise()
        store.add_decision_reply(self.aid, "R2", "done", "Screen 3 holds the text", ["3-settings.html", "2-b.html"])
        (self.folder / "2-b.html").write_text(html("B", "changed"), encoding="utf-8")
        (self.folder / "3-settings.html").write_text(html("S", "new"), encoding="utf-8")
        store.set_status(self.aid, "review")
        versions = store.versions(self.aid)
        ch = versions[-1]["changes"]
        files = {s["file"]: s for s in ch["screens"]}
        self.assertEqual(set(files), {"2-b.html", "3-settings.html"})  # 1-a.html did not change
        self.assertEqual(files["3-settings.html"]["kind"], "new")
        self.assertEqual(files["2-b.html"]["kind"], "changed")
        self.assertEqual(files["2-b.html"]["because"], [{"key": "R2", "status": "done"}])
        self.assertEqual(ch["replies"][0]["text"], "Screen 3 holds the text")
        # the reply is stamped: the next version does not repeat it
        store.snapshot(self.aid, "again")
        self.assertNotIn("changes", store.versions(self.aid)[-1])

    def test_a_reply_without_screens_still_reaches_the_summary(self):
        self.revise()
        store.add_decision_reply(self.aid, "R2", "no_fit", "Does not fit this round")
        store.set_status(self.aid, "review")
        ch = store.versions(self.aid)[-1]["changes"]
        self.assertEqual((ch["screens"], ch["replies"][0]["status"]), ([], "no_fit"))

    def test_first_version_has_no_changes(self):
        self.assertNotIn("changes", store.versions(self.aid)[0])


class DetailTests(RoundsTestCase):
    def test_changes_shown_for_the_version_in_review(self):
        m = {"status": "review", "versions": [{"n": 1}, {"n": 2, "changes": {"screens": [{"file": "a"}], "replies": []}}]}
        self.assertEqual(server.App.version_changes(m, None)["version"], 2)
        self.assertEqual(server.App.version_changes(m, 2)["screens"], [{"file": "a"}])
        self.assertIsNone(server.App.version_changes(m, 1))
        # Not in review: still the newest version's changes (the tab must not claim «first version»)
        self.assertEqual(server.App.version_changes({**m, "status": "changes"}, None)["version"], 2)
        self.assertEqual(server.App.version_changes({**m, "status": "approved"}, None)["version"], 2)
        # Several versions, newest without saved changes: None (UI says «no changes recorded», not «first»)
        self.assertIsNone(server.App.version_changes({"status": "approved", "versions": [{"n": 1}, {"n": 2}]}, None))


class SummaryAndNotifyTests(RoundsTestCase):
    def test_submission_lists_the_closed_round_and_the_missing_replies(self):
        self.revise()
        a = server.App(self.data, quiet=True)
        detail = a.detail(self.aid)
        self.assertEqual(detail["decisions"]["needs_reply"], ["R2"])
        sub = notify.build(detail, a.review_summary(detail), [])
        self.assertEqual((sub["decisions"]["answered"], sub["decisions"]["total"]), (2, 3))
        self.assertEqual(sub["decisions"]["needs_reply"], ["R2"])
        self.assertIn("reply-decision", sub["summary"])


class FallbackDeliveryTests(RoundsTestCase):
    def test_no_card_falls_back_to_the_default_board_for_the_creator(self):
        art = store.get(self.aid)
        calls = []

        def fake_run(argv, stdin=None):
            calls.append(argv)
            return (argv[argv.index("--board") + 1] == "default", "boom")

        with mock.patch.object(notify, "_run", fake_run), \
                mock.patch.object(notify, "project_board", lambda a, settings=None: "nope"), \
                mock.patch.dict(os.environ, {"HERMES_PROFILE": "default"}):
            res = notify.deliver_kanban({"title": "T", "outcome": "revise", "summary": "s"}, art, "hermes",
                                        create=True)  # card creation is opt-in (notify kanban)
        self.assertTrue(res["ok"])
        self.assertEqual([c[c.index("--board") + 1] for c in calls], ["nope", "default"])
        self.assertIn("fallback", res["detail"])



class ResolvedTests(RoundsTestCase):
    def text(self):
        return (self.folder / "decisions.md").read_text()

    def test_revise_writes_the_resolved_section_at_the_end(self):
        self.revise()
        t = self.text()
        self.assertIn("## Resolved\n" + decisions.RESOLVED_MARK, t)
        self.assertTrue(t.rstrip().splitlines()[-1].startswith("- **R2"))
        self.assertIn("- **R1 · Who pays?** — Answer: Recommendation: the client. What was done: still to apply", t)
        self.assertNotIn("**R3 ·", t.split(decisions.RESOLVED_MARK)[1])  # R3 is still open
        # the file still parses: the section adds no decision and R3 stays open
        doc = decisions.load(self.folder)
        self.assertEqual([b.key for b in doc.blocks], ["R1", "R2", "R3"])

    def test_spanish_file_gets_resueltas(self):
        (self.folder / "decisions.md").write_text(DECISIONS.replace("Write", "Escribe").replace("Recommendation", "Recomendación"))
        self.revise()
        self.assertIn("## Resueltas\n" + decisions.RESOLVED_MARK, self.text())
        self.assertIn("Qué se hizo: pendiente de aplicar", self.text())

    def test_reply_and_next_version_fill_what_was_done_and_rewrite_not_append(self):
        self.revise()
        store.add_decision_reply(self.aid, "R2", "done", "Added screen 3", ["2-b.html"])
        self.assertIn("What was done: Added screen 3", self.text())
        store.set_status(self.aid, "review")
        v = store.get(self.aid).manifest["versions"][-1]
        self.assertEqual(self.text().count(decisions.RESOLVED_MARK), 1)
        self.assertEqual(self.text().count("- **R1 ·"), 1)
        res = {r["key"]: r for r in v.get("changes", {}).get("resolved", [])}
        self.assertEqual(sorted(res), ["R1", "R2"])
        self.assertEqual(res["R2"]["text"], "Added screen 3")
        self.assertIn("applied in v", self.text())

    def test_hand_written_resolved_heading_is_left_alone(self):
        (self.folder / "decisions.md").write_text(DECISIONS + "\n## Resolved\nmine\n")
        self.revise()
        self.assertNotIn(decisions.RESOLVED_MARK, self.text())
        self.assertIn("mine", self.text())

    def test_a_decision_added_after_the_section_survives_the_rewrite(self):
        self.revise()
        with open(self.folder / "decisions.md", "a") as f:
            f.write("\n### R4. Extra?\n- [ ] **Recommendation:** yes\n\n---\n")
        store.add_decision_reply(self.aid, "R2", "done", "Added screen 3")
        t = self.text()
        self.assertIn("### R4. Extra?", t)
        self.assertEqual(t.count(decisions.RESOLVED_MARK), 1)
        self.assertIn("What was done: Added screen 3", t)
        self.assertEqual([b.key for b in decisions.load(self.folder).blocks], ["R1", "R2", "R3", "R4"])

    def test_second_round_lists_only_the_new_resolved_in_its_version(self):
        self.revise()
        store.add_decision_reply(self.aid, "R2", "done", "Added screen 3")
        store.set_status(self.aid, "review")
        self.answer("R3", 1)
        store.set_review(self.aid, "revise")
        store.set_status(self.aid, "review")
        v = store.get(self.aid).manifest["versions"][-1]
        self.assertEqual([r["key"] for r in v.get("changes", {}).get("resolved", [])], ["R3"])
        self.assertEqual(self.text().count("- **R"), 3)


if __name__ == "__main__":
    unittest.main()


LONG_Q = "### L1. " + " ".join(["word"] * 25) + "?\n- [ ] **Recommendation:** short\n\n**Write:**\n\n---\n"
LONG_CTX = ("### L2. Short question?\n" + " ".join(["context"] * 45) + "\n- [ ] **Recommendation:** short\n\n"
            "---\n")
LONG_OPT = "### L3. Short question?\n- [ ] **Recommendation:** " + " ".join(["opt"] * 30) + "\n\n---\n"


class DecisionLengthTests(StoreTestCase):
    def mk_art(self, text):
        folder = self.mk("p/long", {"1-a.html": html("A", "one"), "decisions.md": "# Decisions\n\n---\n\n" + text})
        return folder, store.adopt(folder)

    def test_too_long_names_each_part(self):
        doc = decisions.parse("# D\n\n---\n\n" + LONG_Q + "\n" + LONG_CTX + "\n" + LONG_OPT)
        long = decisions.long_open_blocks(doc)
        self.assertEqual(sorted(long), ["L1", "L2", "L3"])
        self.assertIn("question has 25 words", long["L1"][0])
        self.assertIn("context has 45 words", long["L2"][0])
        self.assertIn("option Recommendation has 30 words", long["L3"][0])

    def test_short_decisions_pass(self):
        self.assertEqual(decisions.long_open_blocks(decisions.parse(DECISIONS)), {})

    def test_review_is_refused_until_open_decisions_fit(self):
        folder, aid = self.mk_art(LONG_Q)
        with self.assertRaises(store.InvalidValue) as cm:
            store.set_status(aid, "review")
        self.assertIn("L1", str(cm.exception))
        self.assertEqual(store.get(aid).status, "draft")
        from artifacts_core import templates
        self.assertIn("long-decision", [i["code"] for i in templates.check(aid)])

    def test_answered_long_decision_is_history(self):
        folder, aid = self.mk_art(LONG_Q)
        decisions.update(folder, "L1", option_index=0, checked=True)
        store.set_status(aid, "review")
        self.assertEqual(store.get(aid).status, "review")


class ExplainedReplyTests(RoundsTestCase):
    def test_explained_answers_a_doubt(self):
        self.answer("R2", text="No entiendo la pregunta")
        store.set_review(self.aid, "revise", "")
        self.assertEqual(rounds.needs_reply(store.get(self.aid).manifest), ["R2"])
        store.add_decision_reply(self.aid, "R2", "explained", "Where the WhatsApp text is saved; asked again as R4")
        self.assertEqual(rounds.needs_reply(store.get(self.aid).manifest), [])


class HandoffTests(StoreTestCase):
    def test_review_records_the_session_that_handed_it_over(self):
        folder = self.mk("p/h", {"1-a.html": html("A", "one")})
        aid = store.adopt(folder)
        env = {k: "" for k in store.HANDOFF_ENV}
        env.update({"CLAUDE_CODE_SESSION_ID": "sess-1", "HERDR_PANE_ID": "w1:p2"})
        with mock.patch.dict(os.environ, env):
            for k in store.HANDOFF_ENV:
                if not env[k]:
                    os.environ.pop(k, None)
            store.set_status(aid, "review")
        h = store.get(aid).manifest["handoff"]
        self.assertEqual(h["env"], {"CLAUDE_CODE_SESSION_ID": "sess-1", "HERDR_PANE_ID": "w1:p2"})
        self.assertTrue(h["cwd"])
        store.set_status(aid, "draft")
        with mock.patch.dict(os.environ, {}, clear=False):
            for k in store.HANDOFF_ENV:
                os.environ.pop(k, None)
            store.set_status(aid, "review")  # handed over from nowhere known: the old session is forgotten
        self.assertNotIn("handoff", store.get(aid).manifest)


class IntroLengthTests(unittest.TestCase):
    def test_long_intro_counts_only_while_something_is_open(self):
        intro = "# D\n\n" + " ".join(["intro"] * 60) + "\n\n---\n\n"
        doc = decisions.parse(intro + "### A1. Short?\n- [ ] **Recommendation:** yes\n\n---\n")
        self.assertIn("intro has 60 words", decisions.long_open_blocks(doc)["intro"][0])
        done = decisions.parse(intro + "### A1. Short?\n- [x] **Recommendation:** yes\n\n---\n")
        self.assertEqual(decisions.long_open_blocks(done), {})
