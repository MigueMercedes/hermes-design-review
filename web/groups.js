/* Artifacts viewer — pure helpers for the gallery: which date group an artifact belongs to, and the date filter.
 * No DOM here, so tests/test_web.py can run it with node. */
(function (root, factory) {
  const api = factory();
  if (typeof module === 'object' && module.exports) module.exports = api;
  else root.AVGroups = api;
})(typeof window !== 'undefined' ? window : globalThis, function () {
  'use strict';

  const RANGES = ['all', 'today', '7d', '30d'];

  /** A "2026-11-26" day is read as a local day, not UTC midnight; anything else goes through Date. */
  function parse(v) {
    if (!v) return null;
    const m = /^(\d{4})-(\d\d)-(\d\d)$/.exec(v);
    const d = m ? new Date(+m[1], +m[2] - 1, +m[3]) : new Date(v);
    return isNaN(d) ? null : d;
  }

  function dayStart(d) {
    return new Date(d.getFullYear(), d.getMonth(), d.getDate());
  }

  /** Whole local days between `d` and `now` (0 = today). Uses UTC arithmetic so a DST change can't skew it. */
  function daysAgo(d, now) {
    const a = dayStart(d);
    const b = dayStart(now);
    return Math.round(
      (Date.UTC(b.getFullYear(), b.getMonth(), b.getDate()) - Date.UTC(a.getFullYear(), a.getMonth(), a.getDate())) /
        864e5
    );
  }

  /**
   * The group of a date: `today`, `yesterday`, `week` (2-6 days ago), then one group per month (`2026-10`);
   * `none` when the artifact has no date. Future dates count as today.
   */
  function bucket(v, now) {
    const d = parse(v);
    if (!d) return 'none';
    const n = daysAgo(d, now || new Date());
    if (n <= 0) return 'today';
    if (n === 1) return 'yesterday';
    if (n < 7) return 'week';
    return d.getFullYear() + '-' + String(d.getMonth() + 1).padStart(2, '0');
  }

  /** Newest first (the first date wins; artifacts without one go last). */
  function newestFirst(a, b) {
    const x = parse(a.updated || a.created);
    const y = parse(b.updated || b.created);
    return (y ? y.getTime() : -Infinity) - (x ? x.getTime() : -Infinity) || 0;
  }

  /** Does the date fall in the range (`all`, `today`, last `7d`, last `30d`)? */
  function inRange(v, range, now) {
    if (!range || range === 'all') return true;
    const d = parse(v);
    if (!d) return false;
    const n = daysAgo(d, now || new Date());
    if (range === 'today') return n <= 0;
    if (range === '7d') return n < 7;
    if (range === '30d') return n < 30;
    return true;
  }

  /** Decisions still waiting for an answer. */
  function pending(a) {
    const d = (a && a.decisions) || {};
    return Math.max(0, (d.total || 0) - (d.answered || 0));
  }

  /**
   * Compare view: every screen with the screens it is compared with, as one group. A group lists, in reading
   * order, the "today" references of a screen, the screen itself and all its variants. Groups follow the flow.
   * A variant belongs to the screen a `variant` edge comes from (through other variants), else to the main
   * screen with the same step, else to the nearest main screen before it.
   */
  function compareGroups(screens, edges) {
    const byKey = new Map(screens.map(s => [s.key, s]));
    const isRef = s =>
      s.kind === 'reference' && s.compare_with && s.compare_with !== s.key && byKey.has(s.compare_with);
    const mains = screens.filter(s => s.kind !== 'variant' && !isRef(s));
    const groups = new Map(mains.map(m => [m.key, { refs: [], main: m.key, variants: [] }]));
    if (!mains.length) return screens.map(s => [s.key]);
    const owner = (s, seen) => {
      if (groups.has(s.key)) return s.key;
      if (seen.has(s.key)) return null;
      seen.add(s.key);
      const via = (edges || []).find(e => e.to === s.key && e.kind === 'variant' && byKey.has(e.from));
      if (via) {
        const o = owner(byKey.get(via.from), seen);
        if (o) return o;
      }
      const same = s.step != null ? mains.find(m => m.step === s.step) : null;
      if (same) return same.key;
      let prev = null;
      for (const o of screens) {
        if (o.key === s.key) break;
        if (groups.has(o.key)) prev = o.key;
      }
      return prev || mains[0].key;
    };
    for (const s of screens) {
      if (groups.has(s.key)) continue;
      if (isRef(s)) groups.get(owner(byKey.get(s.compare_with), new Set())).refs.push(s.key);
      else groups.get(owner(s, new Set())).variants.push(s.key);
    }
    return mains.map(m => {
      const g = groups.get(m.key);
      return [...g.refs, g.main, ...g.variants];
    });
  }

  return { RANGES, parse, bucket, newestFirst, inRange, pending, compareGroups };
});
