"""Gallery helpers (web/groups.js): date groups, newest-first order, date filter, pending decisions.

The helpers have no DOM, so node runs them directly; the test is skipped when node is not installed.
"""

import json
import shutil
import subprocess
import unittest
from pathlib import Path

from tests import PLUGIN_ROOT

GROUPS = Path(PLUGIN_ROOT) / "web" / "groups.js"
NODE = shutil.which("node")

SCRIPT = """
const G = require(process.argv[1]);
const now = new Date(2026, 10, 28, 15, 0); // 28 Nov 2026, 15:00 local
const out = {
  today: G.bucket('2026-11-28', now),
  todayTime: G.bucket(new Date(2026, 10, 28, 0, 5).toISOString(), now),
  future: G.bucket('2026-12-02', now),
  yesterday: G.bucket('2026-11-27', now),
  week: G.bucket('2026-11-22', now),
  sevenAgo: G.bucket('2026-11-21', now),
  month: G.bucket('2026-10-31', now),
  lastYear: G.bucket('2025-12-01', now),
  none: [G.bucket('', now), G.bucket(null, now), G.bucket('nonsense', now)],
  order: [
    { id: 'old', updated: '2026-11-10' },
    { id: 'none' },
    { id: 'new', updated: '2026-11-28T09:00:00-04:00' },
    { id: 'mid', created: '2026-11-20' },
  ].sort(G.newestFirst).map((a) => a.id),
  ranges: ['all', 'today', '7d', '30d'].map((r) => [
    G.inRange('2026-11-28', r, now), G.inRange('2026-11-22', r, now), G.inRange('2026-11-01', r, now),
    G.inRange(null, r, now),
  ]),
  pending: [
    G.pending({ decisions: { total: 3, answered: 1 } }), G.pending({ decisions: { total: 2, answered: 2 } }),
    G.pending({ decisions: { total: 0, answered: 0 } }), G.pending({}), G.pending({ decisions: { total: 1, answered: 5 } }),
  ],
};
const scr = (key, o) => Object.assign({ key, kind: 'step' }, o);
const flow = [
  scr('1', { step: 1 }), scr('1b', { kind: 'variant', step: 1 }),
  scr('2', { step: 2 }), scr('2r', { kind: 'reference', compare_with: '2' }),
  scr('3', { step: 3 }), scr('3b', { kind: 'variant' }), scr('3c', { kind: 'variant' }),
];
out.compare = G.compareGroups(flow, [{ from: '3', to: '3b', kind: 'variant' }, { from: '3b', to: '3c', kind: 'variant' }]);
out.compareLoneVariant = G.compareGroups([scr('a'), scr('b'), scr('v', { kind: 'variant' })], []);
out.compareOnlyRefs = G.compareGroups([scr('r', { kind: 'reference' })], []);
console.log(JSON.stringify(out));
"""


@unittest.skipUnless(NODE, "node is not installed")
class GalleryGroupsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        run = subprocess.run([NODE, "-e", SCRIPT, str(GROUPS)], capture_output=True, text=True, timeout=30)
        assert run.returncode == 0, run.stderr
        cls.out = json.loads(run.stdout)

    def test_date_groups(self):
        o = self.out
        self.assertEqual((o["today"], o["todayTime"], o["future"]), ("today", "today", "today"))
        self.assertEqual((o["yesterday"], o["week"]), ("yesterday", "week"))
        self.assertEqual((o["sevenAgo"], o["month"], o["lastYear"]), ("2026-11", "2026-10", "2025-12"))
        self.assertEqual(o["none"], ["none"] * 3)

    def test_newest_first_and_undated_last(self):
        self.assertEqual(self.out["order"], ["new", "mid", "old", "none"])

    def test_date_filter(self):
        # columns: today, 6 days ago, 27 days ago, no date
        self.assertEqual(self.out["ranges"], [
            [True, True, True, True],
            [True, False, False, False],
            [True, True, False, False],
            [True, True, True, False],
        ])

    def test_pending_decisions(self):
        self.assertEqual(self.out["pending"], [2, 0, 0, 0, 0])

    def test_compare_groups_hold_today_screen_and_all_variants(self):
        # a variant that continues another variant (3c after 3b) stays in the group of screen 3
        self.assertEqual(self.out["compare"], [["1", "1b"], ["2r", "2"], ["3", "3b", "3c"]])

    def test_compare_groups_edge_cases(self):
        self.assertEqual(self.out["compareLoneVariant"], [["a"], ["b", "v"]])  # no edge: nearest main before it
        self.assertEqual(self.out["compareOnlyRefs"], [["r"]])

    def test_index_loads_helpers_before_gallery(self):
        html = (Path(PLUGIN_ROOT) / "web" / "index.html").read_text()
        self.assertLess(html.index("/static/groups.js"), html.index("/static/gallery.js"))


if __name__ == "__main__":
    unittest.main()
