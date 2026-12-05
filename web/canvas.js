/* Artifacts viewer — the canvas: live frames on one transformed layer, flow arrows, pan/zoom. */
(function () {
  'use strict';

  const AV = window.AV;
  const { h, clear, clamp, icon } = AV;
  const AVGroups = window.AVGroups;
  const t = window.t;
  const SVGNS = 'http://www.w3.org/2000/svg';
  const MIN_Z = 0.03;
  const MAX_Z = 4;
  const HEAD_PX = 46; // screen-space height reserved above a frame for its label

  // Screens are sandboxed frames the viewer cannot reach into: AV.Frames (web/frames.js) talks to the probe the
  // server puts in each one (highlight, steps, scroll, links, the element under a pin).
  const fileOf = u =>
    String(u || '')
      .split(/[?#]/)[0]
      .replace(/^\.\//, '');

  /**
   * Viewer paths of the screens (and the mockup's index) a probe may hand back to the viewer instead of following:
   * "/a/x/f/1.html", never with the "/sf/<screen token>" prefix. They go to the frame with postMessage('*') (an
   * opaque origin cannot be named), and a screen that navigated to another site would get them: no secret here.
   * The probe takes its own prefix off before it compares.
   */
  AV.knownPaths = function (view) {
    const base = AV.unbase(view.detail && view.detail.base ? view.detail.base : '');
    if (!base || !AV.screenBase) return []; // no screen prefix: no probe to hand them to
    const dec = p => {
      try {
        return decodeURIComponent(p);
      } catch (e) {
        return p;
      }
    };
    const out = new Set();
    const add = rel => {
      try {
        const p = dec(AV.unscreen(new URL(AV.screenUrl(base) + rel, location.href).pathname));
        if (p[0] === '/' && !p.startsWith('/sf/') && !p.startsWith('/ft/')) out.add(p);
      } catch (e) {
        /* not a path */
      }
    };
    add('');
    add('index.html');
    for (const s of view.allScreens || view.screens || []) add(AV.keyFile(s.key));
    return Array.from(out);
  };

  /**
   * Nominal distance between frame origins for a viewport size. A hand-made arrangement is stored in desktop
   * world pixels (`artifact.layout`); this ratio carries it over to the other viewport without overlaps.
   */
  function pitch(size) {
    const W = size[0];
    const H = size[1];
    return { W, H, px: W + 64, py: H + 120 };
  }

  // ---- auto-layout -----------------------------------------------------------------------------
  // The flow reads like text: left to right, wrapping into rows. Gaps are decided in screen pixels at the
  // fitted zoom (a frame label is 30 px tall whatever the zoom), then turned into world units.
  const GAP = { x: 40, y: 60, xMax: 64, yMax: 110 };
  const LABEL_ROOM = 150; // a frame plus the gap to its right should leave this much room for the label
  const CMP_GAP = { x: 14, y: 52 }; // compare layout: screens nearly touch (screen px at the fitted zoom)
  const CMP_MAX = { x: 16 };
  const CMP_MIN_Z = 0.3; // compare layout: never smaller than this when it can wrap instead
  const CMP_LABEL_PX = 52; // screen px a frame label needs above it (22 head + 7 margin + air)

  /**
   * Put screens on grid cells. The main flow fills rows of `cols`; variants hang under the screen they branch
   * from (a variant that continues another variant goes to its right while there is room, or past the row
   * when `extend` is set); references sit above the screen they are compared with. Rows that hold variants or
   * references belong to their main row (a "band"), so the next main row always starts below them.
   */
  function arrange(screens, edges, cols, extend) {
    const byKey = new Map(screens.map(s => [s.key, s]));
    const isRef = s =>
      s.kind === 'reference' && s.compare_with && s.compare_with !== s.key && byKey.has(s.compare_with);
    let main = screens.filter(s => s.kind !== 'variant' && !isRef(s));
    if (!main.length) main = screens.filter(s => !isRef(s));
    cols = clamp(cols, 1, Math.max(main.length, 1));
    const limit = extend ? Infinity : cols;
    const slot = new Map(); // key -> {b: band, c: column, s: row inside the band (0 = main row)}
    const bands = [];
    const band = b => bands[b] || (bands[b] = { used: new Set(), up: 0, down: 0 });
    const free = (b, c, s) => !band(b).used.has(c + ',' + s);
    const put = (key, b, c, s) => {
      const B = band(b);
      B.used.add(c + ',' + s);
      B.up = Math.max(B.up, -s);
      B.down = Math.max(B.down, s);
      slot.set(key, { b, c, s });
    };
    main.forEach((s, i) => put(s.key, Math.floor(i / cols), i % cols, 0));

    const rank = { variant: 0, next: 1, link: 2 };
    const parentOf = s => {
      const incoming = edges
        .filter(e => e.to === s.key && e.from !== s.key && byKey.has(e.from))
        .sort((x, y) => (rank[x.kind] ?? 3) - (rank[y.kind] ?? 3));
      if (incoming.length) return incoming[0].from;
      const sameStep = main.find(o => o.step != null && o.step === s.step);
      return sameStep ? sameStep.key : null;
    };
    const under = (key, at) => {
      let s = Math.max(at.s, 0) + 1;
      while (!free(at.b, at.c, s)) s++;
      put(key, at.b, at.c, s);
    };
    let pending = screens.filter(s => !slot.has(s.key) && !isRef(s));
    for (let guard = 0; pending.length && guard < 400; guard++) {
      const rest = [];
      for (const s of pending) {
        const p = parentOf(s);
        const at = p == null ? null : slot.get(p);
        if (!at) {
          rest.push(s);
        } else if (at.s >= 1 && at.c + 1 < limit && free(at.b, at.c + 1, at.s)) {
          put(s.key, at.b, at.c + 1, at.s);
        } else {
          under(s.key, at);
        }
      }
      if (rest.length === pending.length) {
        // Nothing placed leads to what is left: the first one starts a branch under the last row.
        const b = Math.max(bands.length - 1, 0);
        let done = false;
        for (let s = 1; !done; s++) {
          for (let c = 0; c < cols && !done; c++) {
            if (free(b, c, s)) {
              put(rest.shift().key, b, c, s);
              done = true;
            }
          }
        }
      }
      pending = rest;
    }
    let refs = screens.filter(s => !slot.has(s.key));
    for (let guard = 0; refs.length && guard < 3; guard++) {
      const rest = [];
      for (const s of refs) {
        const at = slot.get(s.compare_with);
        if (!at) {
          rest.push(s);
          continue;
        }
        let r = at.s - 1;
        while (!free(at.b, at.c, r)) r--;
        put(s.key, at.b, at.c, r);
      }
      refs = rest;
    }
    for (const s of refs) under(s.key, { b: Math.max(bands.length - 1, 0), c: 0, s: 0 });

    const cells = new Map(); // key -> {c, r}
    const occ = new Map(); // "c,r" -> key
    const base = [];
    let rows = 0;
    bands.forEach((B, b) => {
      base[b] = rows + B.up;
      rows += B.up + 1 + B.down;
    });
    let width = 1;
    for (const [key, at] of slot) {
      const cell = { c: at.c, r: base[at.b] + at.s };
      cells.set(key, cell);
      occ.set(cell.c + ',' + cell.r, key);
      width = Math.max(width, cell.c + 1);
    }
    return { cells, occ, cols: width, rows: Math.max(rows, 1), mainCount: main.length, extended: width > cols };
  }

  /**
   * Decide how each arrow travels on the grid so that none crosses a frame: straight to a neighbour, over or
   * under its own row, or as an elbow through the gap between two rows. An arrow that cannot leave through
   * the top or bottom of its frame (another frame is in the way) leaves through the right side and runs along
   * the gutter between two columns.
   */
  function planRoutes(edges, grid) {
    const { cells, occ } = grid;
    const routes = new Map();
    const tight = new Set(); // frames whose label must stay clear of a gutter
    const need = { side: false, over: false, under: false };
    const clearCol = (c, r0, r1) => {
      for (let r = Math.min(r0, r1) + 1; r < Math.max(r0, r1); r++) if (occ.has(c + ',' + r)) return false;
      return true;
    };
    const clearRow = (r, c0, c1) => {
      for (let c = Math.min(c0, c1) + 1; c < Math.max(c0, c1); c++) if (occ.has(c + ',' + r)) return false;
      return true;
    };
    for (const e of edges) {
      const a = cells.get(e.from);
      const b = cells.get(e.to);
      const id = e.from + '\n' + e.to;
      if (!a || !b || e.from === e.to || routes.has(id)) continue;
      let type;
      if (a.r === b.r) {
        if (b.c > a.c) type = clearRow(a.r, a.c, b.c) ? 'right' : 'over';
        else type = 'under';
      } else if (a.c === b.c && clearCol(a.c, a.r, b.r)) {
        type = b.r > a.r ? 'down' : 'up';
      } else if (clearCol(a.c, a.r, b.r)) {
        type = b.r > a.r ? 'down-elbow' : 'up-elbow';
      } else {
        type = b.r > a.r ? 'down-side' : 'up-side';
      }
      const outer = (type === 'over' && a.r === 0) || (type === 'under' && a.r === grid.rows - 1);
      if (outer) need[type] = true;
      const side = type === 'down-side' || type === 'up-side';
      if (side) {
        if (a.c === grid.cols - 1) need.side = true;
        for (let r = Math.min(a.r, b.r) + 1; r < Math.max(a.r, b.r); r++) {
          const k = occ.get(a.c + ',' + r);
          if (k) tight.add(k);
        }
        if (type === 'up-side') tight.add(e.from);
      }
      routes.set(id, { type, outer, lastCol: a.c === grid.cols - 1, sideFree: !occ.has(a.c + 1 + ',' + a.r) });
    }
    return { routes, tight, need };
  }

  /** The zoom at which a grid fits the room, and the gaps (world units) that go with it. */
  function measure(grid, plan, W, H, room) {
    const C = grid.cols;
    const R = grid.rows;
    const mr = plan.need.side ? 28 : 0;
    const mt = plan.need.over ? 28 : 0;
    const mb = plan.need.under ? 26 : 0;
    const aw = room.w - mr;
    const ah = room.h - mt - mb;
    const gx0 = room.narrow ? 28 : GAP.x;
    const gy0 = room.narrow ? 52 : GAP.y;
    let gxS = gx0;
    const zoomFor = () =>
      Math.min((aw - (C - 1) * gxS) / (C * W), room.narrow ? Infinity : (ah - (R - 1) * gy0) / (R * H), 1);
    let z = zoomFor();
    for (let i = 0; i < 6 && C > 1 && !room.narrow; i++) {
      // Narrow frames need a wider gap so their labels stay readable (never more than half of a cell).
      const want = Math.min(Math.max(gx0, LABEL_ROOM - W * z), (aw / C) * 0.5);
      if (want <= gxS + 0.5) break;
      gxS = want;
      z = zoomFor();
    }
    const score = z;
    z = Math.max(z, MIN_Z);
    let gyS = gy0;
    if (!room.narrow) {
      // Room that is left over widens the gaps a little, so arrows and labels breathe.
      if (C > 1) gxS = clamp((aw - C * W * z) / (C - 1), gxS, Math.max(gxS, GAP.xMax));
      if (R > 1) gyS = clamp((ah - R * H * z) / (R - 1), gy0, GAP.yMax);
    }
    return { score, z, gx: gxS / z, gy: gyS / z, mt: mt / z, mr: mr / z, mb: mb / z, stub: 22 / z, pad: 14 / z };
  }

  /**
   * Choose the arrangement that shows the screens biggest in `room` ({w, h} in screen px; `narrow` on a
   * phone). mode 'row' keeps the main flow in one row. On a phone the canvas scrolls down instead of
   * shrinking everything: as many columns as still leave frames a usable size.
   */
  /**
   * Compare layout: one row per screen, holding its \"today\" reference(s), the screen and its variants side by side,
   * a few pixels apart and with no arrows. The zoom is decided by the width only; the canvas scrolls down.
   */
  function compareLayout(screens, edges, size, room) {
    const W = size[0];
    const H = size[1];
    const groups = AVGroups.compareGroups(screens, edges);
    const cells = new Map();
    const occ = new Map();
    // A screen needs a legible width: wide groups wrap into several lines instead of shrinking everything.
    const longest = Math.max(...groups.map(g => g.length), 1);
    const fitCols = Math.max(2, Math.floor((room.w + CMP_GAP.x) / (W * CMP_MIN_Z + CMP_GAP.x)));
    const cols = Math.min(longest, fitCols);
    let rows = 0;
    groups.forEach(g => {
      g.forEach((key, i) => {
        const c = i % cols;
        const r = rows + Math.floor(i / cols);
        cells.set(key, { c, r });
        occ.set(c + ',' + r, key);
      });
      rows += Math.ceil(g.length / cols);
    });
    const z = clamp((room.w - (cols - 1) * CMP_GAP.x) / (cols * W), MIN_Z, 1);
    // The label (22 px) and its margin sit above each frame, in the gap: the row gap must hold them at this zoom.
    const gy = Math.max(CMP_GAP.y, CMP_LABEL_PX) / z;
    return {
      W,
      H,
      cells,
      occ,
      cols,
      rows: Math.max(rows, 1),
      mainCount: groups.length,
      extended: false,
      compare: true,
      routes: new Map(),
      tight: new Set(),
      need: { side: false, over: true, under: false },
      score: z,
      z,
      gx: Math.min(CMP_GAP.x / z, CMP_MAX.x),
      gy,
      mt: CMP_LABEL_PX / z,
      mr: 0,
      mb: 0,
      stub: 0,
      pad: 14 / z
    };
  }

  function autoLayout(screens, edges, size, room, mode) {
    const W = size[0];
    const H = size[1];
    if (mode === 'compare') return compareLayout(screens, edges, size, room);
    const n = Math.max(arrange(screens, edges, 1, false).mainCount, 1);
    const tries = [];
    for (let C = mode === 'row' ? n : 1; C <= n; C++) {
      for (const extend of [false, true]) {
        const grid = arrange(screens, edges, C, extend);
        if (extend && !grid.extended) continue;
        const plan = planRoutes(edges, grid);
        tries.push({ grid, plan, m: measure(grid, plan, W, H, room) });
      }
    }
    let pick = tries[0];
    if (room.narrow && mode !== 'row') {
      const plain = tries.filter(c => !c.grid.extended);
      pick = plain[0] || pick;
      for (const c of plain) if (W * c.m.z >= 150 && H * c.m.z >= 150 && c.grid.cols >= pick.grid.cols) pick = c;
    } else {
      const top = Math.max(...tries.map(c => c.m.score));
      // Among arrangements that are (nearly) as big, the one with fewer rows is easier to follow.
      for (const c of tries) {
        if (c.m.score < top * 0.97) continue;
        if (
          pick.m.score < top * 0.97 ||
          c.grid.rows < pick.grid.rows ||
          (c.grid.rows === pick.grid.rows && c.m.score > pick.m.score)
        )
          pick = c;
      }
    }
    return Object.assign({ W, H }, pick.grid, pick.plan, pick.m);
  }

  /** An SVG path through axis-aligned points, with rounded corners. */
  function ortho(pts, rad) {
    let d = 'M' + pts[0][0] + ',' + pts[0][1];
    for (let i = 1; i < pts.length - 1; i++) {
      const [px, py] = pts[i - 1];
      const [cx, cy] = pts[i];
      const [nx, ny] = pts[i + 1];
      const l1 = Math.hypot(cx - px, cy - py);
      const l2 = Math.hypot(nx - cx, ny - cy);
      const r = Math.min(rad, l1 / 2, l2 / 2);
      if (!(r > 0.01)) {
        d += ' L' + cx + ',' + cy;
        continue;
      }
      d +=
        ' L' +
        (cx + ((px - cx) / l1) * r) +
        ',' +
        (cy + ((py - cy) / l1) * r) +
        ' Q' +
        cx +
        ',' +
        cy +
        ' ' +
        (cx + ((nx - cx) / l2) * r) +
        ',' +
        (cy + ((ny - cy) / l2) * r);
    }
    const last = pts[pts.length - 1];
    return d + ' L' + last[0] + ',' + last[1];
  }

  /** Arrowhead with its tip at (x, y), pointing right ('r'), down ('d') or up ('u'). */
  function arrowHead(x, y, dir, al, aw) {
    if (dir === 'r') return `M${x},${y} L${x - al},${y - aw} L${x - al},${y + aw} Z`;
    if (dir === 'd') return `M${x},${y} L${x - aw},${y - al} L${x + aw},${y - al} Z`;
    return `M${x},${y} L${x - aw},${y + al} L${x + aw},${y + al} Z`;
  }

  /** Full-window overlay: the screens of one group side by side at a size that can be read. */
  AV.openCompare = function (view, keys) {
    const [W, H] = view.vp;
    const shown = keys.map(k => view.screenByKey(k)).filter(Boolean);
    const cells = shown.map(s => {
      const tag = s.kind === 'variant' ? t('kind.variant') : s.kind === 'reference' ? t('kind.today') : null;
      // A click inside a screen moves the focus into its iframe: Esc must still close the overlay.
      const iframe = AV.Frames.create(
        { class: 'cmp-frame', tabindex: '-1', scrolling: 'no', title: s.title || s.key },
        msg => {
          if (msg.type === 'key' && msg.key === 'Escape') close();
        }
      );
      AV.Frames.config(iframe, { highlight: view.highlight, steps: view.stepsOn() && !AV.isNarrow(), keys: true });
      iframe.setAttribute('src', s.url);
      const box = h('div', { class: 'cmp-box' }, iframe);
      const cap = h(
        'div',
        { class: 'cmp-cap' },
        h('span', { class: 'fr-badge' }, s.label || '•'),
        h('span', { class: 'fr-title', title: s.title || s.key }, s.title || s.key),
        tag ? h('span', { class: 'fr-tag' }, tag) : null,
        view.countBadge(s.key)
      );
      return { s, iframe, box, el: h('div', { class: 'cmp-cell' }, cap, box) };
    });
    const grid = h(
      'div',
      { class: 'cmp-grid' },
      cells.map(c => c.el)
    );
    const close = () => {
      document.removeEventListener('keydown', onKey, true);
      window.removeEventListener('resize', fitAll);
      root.remove();
    };
    const onKey = e => {
      if (e.key !== 'Escape') return;
      e.stopPropagation();
      e.preventDefault();
      close();
    };
    const root = h(
      'div',
      {
        class: 'cmp',
        role: 'dialog',
        'aria-modal': 'true',
        'aria-label': t('compare.title'),
        onclick: e => {
          if (e.target === root || e.target === grid) close();
        }
      },
      h(
        'div',
        { class: 'cmp-top' },
        h('b', null, t('compare.title')),
        h('span', { class: 'cmp-hint' }, t('compare.close')),
        h('button', { class: 'btn is-quiet', type: 'button', onclick: close }, t('compare.done'))
      ),
      grid
    );
    // Each screen is shown at the largest size that lets all of them share the window.
    const fitAll = () => {
      const w = grid.clientWidth / cells.length - 12;
      const hh = grid.clientHeight - 36;
      const z = Math.max(Math.min(w / W, hh / H), 0.05);
      for (const c of cells) {
        c.box.style.width = W * z + 'px';
        c.box.style.height = H * z + 'px';
        c.iframe.style.width = W + 'px';
        c.iframe.style.height = H + 'px';
        c.iframe.style.transform = 'scale(' + z + ')';
        AV.Frames.config(c.iframe, { inv: 1 / z });
      }
    };
    document.addEventListener('keydown', onKey, true);
    window.addEventListener('resize', fitAll);
    document.body.appendChild(root);
    fitAll();
    return close;
  };

  class Canvas {
    constructor(view, el) {
      this.view = view;
      this.el = el;
      this.z = 1;
      this.tx = 0;
      this.ty = 0;
      this.appliedZ = 0;
      this.w = el.clientWidth;
      this.hgt = el.clientHeight;
      this.frames = new Map();
      this.edgeEls = [];
      this.selected = null;
      this.fitted = true;
      this.manual = false; // true while `artifact.layout` holds a hand-made arrangement
      this.auto = null; // the current auto-layout (grid, gaps, arrow routes) when not manual
      this.basis = null; // the room the auto-layout was made for
      this.draft = null;
      this.pointers = new Map();
      this.drag = null;
      this.pinch = null;
      this.lastClick = { key: null, at: 0 };
      this.raf = 0;
      this.tween = 0;
      this.active = null; // key of the screen that takes wheel, clicks and keys itself ("interacting")

      this.svg = document.createElementNS(SVGNS, 'svg');
      this.svg.setAttribute('class', 'cv-edges');
      this.svg.setAttribute('aria-hidden', 'true');
      this.world = h('div', { class: 'cv-world' });
      this.world.appendChild(this.svg);
      this.stepSvg = document.createElementNS(SVGNS, 'svg');
      this.stepSvg.setAttribute('class', 'cv-steps');
      this.stepSvg.setAttribute('aria-hidden', 'true');
      this.stepEls = new Map(); // screen key -> { ring, stub, dot }
      this.starts = new Map(); // "from\nto" -> where the generic arrow of that edge leaves its frame
      this.world.appendChild(this.stepSvg);
      el.appendChild(this.world);

      this.settle = AV.debounce(() => this.onSettle(), 170);
      this.onWheel = this.onWheel.bind(this);
      this.onDown = this.onDown.bind(this);
      this.onMove = this.onMove.bind(this);
      this.onUp = this.onUp.bind(this);
      el.addEventListener('wheel', this.onWheel, { passive: false });
      el.addEventListener('pointerdown', this.onDown);
      el.addEventListener('pointermove', this.onMove);
      el.addEventListener('pointerup', this.onUp);
      el.addEventListener('pointercancel', this.onUp);
      this.onOutside = e => {
        if (this.active && !this.el.contains(e.target)) this.deactivate();
      };
      this.onEsc = e => {
        if (e.key !== 'Escape' || !this.active || this.el.hidden) return;
        e.preventDefault();
        e.stopPropagation();
        this.deactivate();
      };
      document.addEventListener('pointerdown', this.onOutside, true);
      document.addEventListener('keydown', this.onEsc, true);
      this.ro = new ResizeObserver(() => this.onResize());
      this.ro.observe(el);
    }

    destroy() {
      document.removeEventListener('pointerdown', this.onOutside, true);
      document.removeEventListener('keydown', this.onEsc, true);
      this.ro.disconnect();
      cancelAnimationFrame(this.raf);
      cancelAnimationFrame(this.tween);
      this.settle.cancel();
    }

    // ---- frames ----------------------------------------------------------------------------
    /** (Re)create one frame per screen. Called when the list of screens changes. */
    build() {
      const old = this.frames;
      this.frames = new Map();
      const screens = this.view.screens;
      const ro = this.view.readonly;
      const newFor = new Set(
        this.view.allScreens.filter(s => s.kind === 'reference' && s.compare_with).map(s => s.compare_with)
      );
      for (const s of screens) {
        let tag = null;
        if (s.kind === 'variant') tag = t('kind.variant');
        else if (s.kind === 'reference') tag = s.compare_with ? t('kind.today') : t('kind.reference');
        else if (newFor.has(s.key)) tag = t('kind.new');
        const ch = this.view.changedScreens.get(s.key); // touched by the version being looked at
        const label = [
          h('span', { class: 'fr-badge' }, s.label || '•'),
          h('span', { class: 'fr-title' }, s.title || s.key),
          tag ? h('span', { class: 'fr-tag' }, tag) : null,
          ch ? h('span', { class: 'fr-tag is-changed' }, t(ch === 'new' ? 'changes.tagNew' : 'changes.tag')) : null,
          this.view.countBadge(s.key)
        ];
        const aria = t('canvas.frameLabel', { label: s.label || '', title: s.title || s.key });
        const tip =
          this.view.screenTip(s) || (ro ? s.title || s.key : (s.title || s.key) + '\n' + t('canvas.dragHint'));
        // A screen that is still there keeps its frame (and its loaded iframe) when the flow changes.
        const kept = old.get(s.key);
        if (kept && kept.screen.url === s.url) {
          old.delete(s.key);
          kept.screen = s;
          clear(kept.head).append(...label.filter(Boolean));
          kept.head.title = tip;
          kept.el.className = kept.el.className.replace(/kind-\w+/, 'kind-' + (s.kind || 'step'));
          kept.el.classList.toggle('is-changed', !!ch);
          kept.el.setAttribute('aria-label', aria);
          this.frames.set(s.key, kept);
          continue;
        }
        const head = h('div', { class: 'fr-head', title: tip }, label);
        const body = h('div', { class: 'fr-body' }, h('div', { class: 'fr-ph' }, h('span', null, s.title || s.key)));
        const pins = h('div', { class: 'fr-pins' });
        // Double-click is hard to guess: hovering a frame (selecting it, on a touch screen) offers a button.
        const open = h(
          'button',
          {
            class: 'fr-open',
            type: 'button',
            tabindex: '-1',
            title: t('canvas.openHint'),
            'aria-label': t('canvas.openLabel', { title: s.title || s.key }),
            onclick: e => {
              e.stopPropagation();
              this.view.openFocus(s.key);
            }
          },
          icon('expand', 14),
          h('span', null, t('canvas.open'))
        );
        const cmp = h(
          'button',
          {
            class: 'fr-open fr-cmp',
            type: 'button',
            tabindex: '-1',
            title: t('compare.hint'),
            'aria-label': t('compare.label', { title: s.title || s.key }),
            onclick: e => {
              e.stopPropagation();
              this.compareScreens(s.key);
            }
          },
          icon('layers', 14),
          h('span', null, t('compare.btn'))
        );
        const tools = h('div', { class: 'fr-tools' }, cmp, open);
        const el = h(
          'div',
          {
            class: 'fr kind-' + (s.kind || 'step') + (ch ? ' is-changed' : ''),
            tabindex: '0',
            role: 'group',
            'aria-label': aria,
            dataset: { key: s.key },
            onkeydown: e => {
              if (e.key === 'Enter' && e.target === el) {
                e.preventDefault();
                this.view.openFocus(s.key);
              }
            },
            onfocus: () => this.select(s.key),
            // A class instead of :hover, so a finger that taps a frame does not leave the button stuck on it.
            onpointerenter: e => {
              if (e.pointerType === 'mouse') el.classList.add('is-hover');
            },
            onpointerleave: () => el.classList.remove('is-hover')
          },
          head,
          body,
          pins,
          tools,
          h('div', { class: 'fr-live', 'aria-live': 'polite' }, t('canvas.live'))
        );
        this.world.appendChild(el);
        this.frames.set(s.key, {
          key: s.key,
          screen: s,
          el,
          head,
          body,
          pins,
          iframe: null,
          loaded: false,
          x: 0,
          y: 0
        });
      }
      for (const gone of old.values()) gone.el.remove();
      const known = AV.knownPaths(this.view);
      for (const f of this.frames.values()) if (f.iframe) AV.Frames.config(f.iframe, { known });
      if (this.selected && !this.frames.has(this.selected)) this.selected = null;
      if (this.active && !this.frames.has(this.active)) this.active = null;
      this.resize();
    }

    /** Screens shown together with `key` in the compare view (its group), in reading order. */
    groupOf(key) {
      const groups = AVGroups.compareGroups(this.view.screens, this.view.edges);
      return groups.find(g => g.includes(key)) || [key];
    }

    /** Enlarged side-by-side view of a screen and its group (today / proposal / variants), no arrows. */
    compareScreens(key) {
      const keys = this.groupOf(key).filter(k => this.frames.has(k));
      if (keys.length < 2) {
        this.view.openFocus(key);
        return;
      }
      AV.openCompare(this.view, keys);
    }

    /** Apply the current viewport size and (auto or saved) positions. */
    resize() {
      const cur = pitch(this.view.vp);
      this.p = cur;
      this.world.style.setProperty('--fw', cur.W + 'px');
      this.world.style.setProperty('--fh', cur.H + 'px');
      this.layout();
      this.appliedZ = 0; // labels and arrows depend on the frame size too
      this.apply(); // not batched: nothing may depend on a frame being drawn (headless captures)
    }

    /** Screen-space padding around the fitted flow. */
    pads() {
      const narrow = (this.el.clientWidth || window.innerWidth) < 560;
      return {
        narrow,
        x: narrow ? 12 : 28,
        top: (narrow ? 10 : 14) + HEAD_PX + (this.view.overview ? 44 : 0),
        bottom: narrow ? 16 : 20
      };
    }

    /** The space (screen px) the fitted flow may take: what the auto-layout is made for. */
    room() {
      const pad = this.pads();
      const w = this.el.clientWidth || window.innerWidth;
      const hh = this.el.clientHeight || window.innerHeight;
      return { w: Math.max(w - pad.x * 2, 50), h: Math.max(hh - pad.top - pad.bottom, 50), narrow: pad.narrow };
    }

    /**
     * Position every frame. A hand-made arrangement (`artifact.layout`) wins. Otherwise the flow is laid out
     * automatically for the room it was last fitted to; `rebase` takes the current canvas size instead (Fit,
     * or a resize while fitted), so frames never move under a camera the user placed.
     */
    layout(rebase) {
      const cur = this.p;
      const desk = pitch(this.view.viewports.desktop);
      const saved = this.view.layout || {};
      const at = key => {
        const s = saved[key];
        return Array.isArray(s) && s.length === 2 && isFinite(s[0]) && isFinite(s[1]) ? s : null;
      };
      const frames = Array.from(this.frames.values());
      this.manual = frames.some(f => at(f.key));
      if (this.manual) {
        this.auto = null;
        const loose = [];
        let x0 = Infinity;
        let y1 = -Infinity;
        for (const f of frames) {
          const s = at(f.key);
          if (!s) {
            loose.push(f);
            continue;
          }
          f.x = (s[0] * cur.px) / desk.px;
          f.y = (s[1] * cur.py) / desk.py;
          x0 = Math.min(x0, f.x);
          y1 = Math.max(y1, f.y + cur.H);
        }
        // Screens added after the arrangement was made line up under it.
        loose.forEach((f, i) => {
          f.x = x0 + i * (cur.W * 1.2);
          f.y = y1 + Math.max(cur.H * 0.25, 220);
        });
      } else {
        if (rebase || !this.basis) this.basis = this.room();
        const a = autoLayout(this.view.screens, this.view.edges, this.view.vp, this.basis, this.view.layoutMode);
        this.auto = a;
        for (const f of frames) {
          const c = a.cells.get(f.key) || { c: 0, r: 0 };
          f.x = c.c * (a.W + a.gx);
          f.y = c.r * (a.H + a.gy);
        }
      }
      for (const f of frames) f.el.style.transform = 'translate(' + f.x + 'px,' + f.y + 'px)';
      this.labelRoom();
      this.drawEdges();
      this.renderPins();
    }

    /** How wide each frame label may get (world units) before it would run into a neighbour or an arrow. */
    labelRoom() {
      const { W, H } = this.p;
      const a = this.auto;
      for (const f of this.frames.values()) {
        let lw;
        if (a) {
          const cell = a.cells.get(f.key) || { c: 0, r: 0 };
          let next = cell.c + 1;
          while (next < a.cols && !a.occ.has(next + ',' + cell.r)) next++;
          if (next < a.cols) {
            lw = (next - cell.c) * (W + a.gx) - a.pad;
          } else {
            // Nothing to the right: the label may use the slack between the flow and the canvas edge.
            const spare = (this.basis.w - (a.cols * W + (a.cols - 1) * a.gx + a.mr) * a.z) / 2;
            lw = (a.cols - 1 - cell.c) * (W + a.gx) + W + a.mr + Math.max(spare + this.pads().x - 10, 0) / a.z;
          }
          if (a.tight.has(f.key)) lw = Math.min(lw, W + (cell.c === a.cols - 1 ? a.stub : a.gx / 2) - a.pad * 0.6);
        } else {
          let dx = W * 2.2;
          for (const g of this.frames.values()) {
            if (g !== f && g.x >= f.x + W * 0.5 && f.y > g.y - H * 0.06 && f.y < g.y + H * 1.06)
              dx = Math.min(dx, g.x - f.x - W * 0.04);
          }
          lw = dx;
        }
        f.el.style.setProperty('--lw', Math.max(lw, W * 0.5) + 'px');
      }
    }

    /** Frame position in desktop world pixels, the unit `artifact.layout` is stored in. */
    toSaved(f) {
      const cur = this.p;
      const desk = pitch(this.view.viewports.desktop);
      return [Math.round((f.x * desk.px) / cur.px), Math.round((f.y * desk.py) / cur.py)];
    }

    /** Every frame's position: moving one frame by hand makes the whole arrangement the user's own. */
    snapshot() {
      const out = {};
      for (const f of this.frames.values()) out[f.key] = this.toSaved(f);
      return out;
    }

    loadFrame(f) {
      if (f.iframe) return;
      const iframe = AV.Frames.create(
        {
          class: 'fr-frame',
          tabindex: '-1',
          scrolling: 'no',
          title: f.screen.title || f.key
        },
        msg => this.onProbe(f, msg)
      );
      f.iframe = iframe;
      f.nexts = [];
      this.view.pendingFrames++;
      const done = () => {
        if (f.loaded) return;
        f.loaded = true;
        this.view.frameSettled();
      };
      // Every frame hands links to the screens of the flow back to the canvas; only the active one acts on them.
      AV.Frames.config(iframe, {
        highlight: this.view.highlight,
        next: true,
        nav: true,
        keys: true,
        wheel: true,
        known: AV.knownPaths(this.view)
      });
      iframe.addEventListener('load', () => {
        f.el.classList.add('is-loaded');
        done();
        this.drawSteps();
      });
      iframe.addEventListener('error', done);
      iframe.setAttribute('src', f.screen.url);
      f.body.appendChild(iframe);
    }

    /** A message from the probe of a frame's screen (already checked by AV.Frames). */
    onProbe(f, msg) {
      const live = this.active === f.key;
      switch (msg.type) {
        case 'nexts':
          f.nexts = msg.items;
          if (this.view.stepsOn && this.view.stepsOn()) this.drawSteps();
          break;
        case 'key':
          if (live && msg.key === 'Escape') this.deactivate();
          break;
        case 'wheel': {
          if (!live) break;
          const r = f.iframe.getBoundingClientRect();
          this.onWheel({
            ctrlKey: true,
            deltaX: msg.dx,
            deltaY: msg.dy,
            deltaMode: msg.mode,
            clientX: r.left + msg.x * this.z,
            clientY: r.top + msg.y * this.z,
            preventDefault() {}
          });
          break;
        }
        case 'dblclick':
          if (live && performance.now() - f.activatedAt < 700) {
            this.deactivate();
            this.view.openFocus(f.key);
          }
          break;
        case 'link': {
          if (!live) break;
          const where = this.view.resolveUrl(msg.href);
          if (where.key && this.frames.has(where.key)) this.goTo(where.key);
          else if (where.external && !msg.next) window.open(msg.href, '_blank', 'noopener');
          // anything else inside the artifact: the screen stays where it is; the canvas is the index
          break;
        }
        default:
          break;
      }
    }

    /** Give a src only to frames near the visible area. */
    checkVisible() {
      if (!this.w || !this.hgt || this.el.hidden) return;
      const m = 0.6;
      const x0 = (-this.tx - this.w * m) / this.z;
      const x1 = (this.w * (1 + m) - this.tx) / this.z;
      const y0 = (-this.ty - this.hgt * m) / this.z;
      const y1 = (this.hgt * (1 + m) - this.ty) / this.z;
      for (const f of this.frames.values()) {
        if (f.iframe) continue;
        if (f.x < x1 && f.x + this.p.W > x0 && f.y < y1 && f.y + this.p.H > y0) this.loadFrame(f);
      }
    }

    anyVisible() {
      const x0 = -this.tx / this.z;
      const x1 = (this.w - this.tx) / this.z;
      const y0 = -this.ty / this.z;
      const y1 = (this.hgt - this.ty) / this.z;
      for (const f of this.frames.values()) {
        if (f.x < x1 && f.x + this.p.W > x0 && f.y < y1 && f.y + this.p.H > y0) return true;
      }
      return false;
    }

    applyHighlight() {
      for (const f of this.frames.values())
        if (f.iframe && f.loaded) AV.prepareScreenDoc(f.iframe, this.view.highlight);
    }

    reload(test) {
      for (const f of this.frames.values()) if (f.iframe && test(f.key)) AV.reloadIframe(f.iframe);
    }

    select(key) {
      if (this.selected === key) return;
      const old = this.frames.get(this.selected);
      if (old) old.el.classList.remove('is-selected');
      this.selected = key;
      const cur = this.frames.get(key);
      if (cur) cur.el.classList.add('is-selected');
      if (this.view.panel) this.view.panel.renderNotes();
    }

    // ---- arrows ----------------------------------------------------------------------------
    drawEdges() {
      this.starts.clear();
      const edges = (this.auto && this.auto.compare ? [] : this.view.edges).filter(
        e => this.frames.has(e.from) && this.frames.has(e.to) && e.from !== e.to
      );
      while (this.edgeEls.length > edges.length) {
        const old = this.edgeEls.pop();
        old.line.remove();
        old.head.remove();
      }
      while (this.edgeEls.length < edges.length) {
        const line = document.createElementNS(SVGNS, 'path');
        const head = document.createElementNS(SVGNS, 'path');
        this.svg.appendChild(line);
        this.svg.appendChild(head);
        this.edgeEls.push({ line, head });
      }
      const inv = 1 / this.z;
      const m = {
        inv,
        W: this.p.W,
        H: this.p.H,
        g: 7 * inv, // gap between a frame edge and the arrow
        al: 9 * inv, // arrowhead length
        aw: 4.5 * inv, // arrowhead half width
        top: HEAD_PX * inv, // room taken by the label above a frame
        rad: 7 * inv // corner radius of an elbow
      };
      const widths = { next: 2, variant: 1.6, link: 1.2 };

      edges.forEach((e, i) => {
        const a = this.frames.get(e.from);
        const b = this.frames.get(e.to);
        const route = this.auto && this.auto.routes.get(e.from + '\n' + e.to);
        const path = route ? this.gridPath(e, a, b, route, m) : this.freePath(a, b, m);
        const kind = widths[e.kind] ? e.kind : 'link';
        const el = this.edgeEls[i];
        el.line.setAttribute('d', path.d);
        el.line.setAttribute('class', 'edge e-' + kind);
        el.line.setAttribute('stroke-width', widths[kind] * inv);
        if (kind === 'variant') el.line.setAttribute('stroke-dasharray', 6 * inv + ' ' + 5 * inv);
        else el.line.removeAttribute('stroke-dasharray');
        el.head.setAttribute('d', path.hd);
        el.head.setAttribute('class', 'edge-head e-' + kind);
        const st = /^M(-?[\d.e+-]+),(-?[\d.e+-]+)/.exec(path.d);
        if (st) this.starts.set(e.from + '\n' + e.to, [+st[1], +st[2]]);
      });
      this.drawSteps();
    }

    /**
     * "Show steps": a soft ring on the element of each screen that leads to the next one (its data-next), a thin
     * line from the ring to where the arrow to that screen leaves the frame, and a click that goes there.
     * Drawn over the frames, in the viewer only: the screens themselves are not touched. Not on a phone.
     */
    drawSteps() {
      const on = this.view.stepsOn && this.view.stepsOn() && !AV.isNarrow() && this.view.mode !== 'focus';
      const seen = new Set();
      if (on) {
        const inv = 1 / this.z;
        for (const f of this.frames.values()) {
          const next = f.screen.next_to;
          if (!next || !this.frames.has(next) || !f.iframe || !f.loaded) continue;
          // Where the probe last saw the element that leads to `next` (its data-next), in screen CSS px.
          const it = (f.nexts || []).find(n => fileOf(n.to) === fileOf(next));
          if (!it) continue;
          const r = { left: it.x, top: it.y, width: it.w, height: it.h, right: it.x + it.w, bottom: it.y + it.h };
          const W = this.p.W;
          const H = this.p.H;
          // Hidden, or scrolled out of the visible part of the screen: nothing to ring.
          if (!r.width || !r.height || r.bottom < 0 || r.top > H || r.right < 0 || r.left > W) continue;
          const pad = 4 * inv;
          const x = f.x + r.left - pad;
          const y = f.y + r.top - pad;
          const w = r.width + pad * 2;
          const hh = r.height + pad * 2;
          let g = this.stepEls.get(f.key);
          if (!g) {
            g = {
              ring: document.createElementNS(SVGNS, 'rect'),
              stub: document.createElementNS(SVGNS, 'path'),
              dot: document.createElementNS(SVGNS, 'circle')
            };
            g.ring.setAttribute('class', 'st-ring');
            g.stub.setAttribute('class', 'st-stub');
            g.dot.setAttribute('class', 'st-dot');
            // A click on the ring goes to the next screen; it must not start a pan or select the frame under it.
            g.ring.addEventListener('pointerdown', e => e.stopPropagation());
            g.ring.addEventListener('click', e => {
              e.stopPropagation();
              const to = g.to;
              if (to) this.view.openFocus(to);
            });
            const tt = document.createElementNS(SVGNS, 'title');
            tt.textContent = t('step.next');
            g.ring.appendChild(tt);
            this.stepSvg.appendChild(g.stub);
            this.stepSvg.appendChild(g.dot);
            this.stepSvg.appendChild(g.ring);
            this.stepEls.set(f.key, g);
          }
          g.to = next;
          g.ring.setAttribute('x', x);
          g.ring.setAttribute('y', y);
          g.ring.setAttribute('width', w);
          g.ring.setAttribute('height', hh);
          g.ring.setAttribute('rx', 6 * inv);
          g.ring.setAttribute('stroke-width', 2 * inv);
          const start = this.starts.get(f.key + '\n' + next);
          if (start) {
            // Right angles, like the flow arrows: out of the ring toward the exit point of the frame.
            const cx = x + w / 2;
            const cy = y + hh / 2;
            const outside = start[0] >= f.x + this.p.W || start[0] <= f.x;
            let pts;
            let o;
            if (outside) {
              o = [start[0] >= f.x + this.p.W ? x + w : x, cy];
              pts = [o, [start[0], cy], start];
            } else {
              o = [cx, start[1] >= cy ? y + hh : y];
              pts = [o, [cx, start[1]], start];
            }
            const sx = o[0];
            const sy = o[1];
            g.stub.setAttribute('d', ortho(pts, 7 * inv));
            g.stub.setAttribute('stroke-width', 1.6 * inv);
            g.dot.setAttribute('cx', sx);
            g.dot.setAttribute('cy', sy);
            g.dot.setAttribute('r', 3 * inv);
            g.stub.style.display = '';
            g.dot.style.display = '';
          } else {
            g.stub.style.display = 'none';
            g.dot.style.display = 'none';
          }
          seen.add(f.key);
        }
      }
      for (const [key, g] of this.stepEls) {
        if (seen.has(key)) continue;
        g.ring.remove();
        g.stub.remove();
        g.dot.remove();
        this.stepEls.delete(key);
      }
    }

    /** An arrow on the auto-layout grid: orthogonal, through the gaps between rows and columns. */
    gridPath(e, a, b, route, m) {
      const { W, H, g, al, aw, top, rad, inv } = m;
      const A = this.auto;
      const main = e.kind === 'next' || e.kind === 'variant';
      // The strip between two rows that labels leave free is split into lanes, so arrows do not share a line.
      // From the top: plain links that end on top of a frame, the flow itself (the wrap to the next row),
      // arrows that come up from a lower row, and links back along the row above. Above the first row and
      // under the last one there is only a margin.
      const strip = Math.max(A.gy - top, 26 * inv);
      const edgeStrip = 30 * inv;
      const inAt = main ? 0.57 : 0.8;
      const laneIn = b.y - top - strip * inAt;
      const laneOut = b.y + H + strip * 0.66;
      const tipTop = b.y - top - 3 * inv; // just above the target's label
      const tipBot = b.y + H + g;
      const gutter = a.x + W + (route.lastCol ? A.stub : A.gx / 2);
      const mid = a.y + H / 2;
      let pts;
      let dir;
      let tip;
      switch (route.type) {
        case 'right':
          return { d: `M${a.x + W + g},${mid} L${b.x - g - al},${mid}`, hd: arrowHead(b.x - g, mid, 'r', al, aw) };
        case 'over': {
          const lane = a.y - top - (route.outer ? edgeStrip : strip) * inAt;
          pts = [
            [a.x + W * 0.7, Math.max(a.y - top - g, lane)],
            [a.x + W * 0.7, lane],
            [b.x + W * 0.3, lane],
            [b.x + W * 0.3, tipTop - al]
          ];
          tip = [b.x + W * 0.3, tipTop];
          dir = 'd';
          break;
        }
        case 'under': {
          const lane = a.y + H + (route.outer ? edgeStrip * 0.72 : strip * 0.88);
          pts = [
            [a.x + W * 0.3, a.y + H + g],
            [a.x + W * 0.3, lane],
            [b.x + W * 0.7, lane],
            [b.x + W * 0.7, tipBot + al]
          ];
          tip = [b.x + W * 0.7, tipBot];
          dir = 'u';
          break;
        }
        case 'down': {
          const x = a.x + W / 2;
          pts = [
            [x, Math.min(a.y + H + g, tipTop - al)],
            [x, tipTop - al]
          ];
          tip = [x, tipTop];
          dir = 'd';
          break;
        }
        case 'up': {
          const x = a.x + W * 0.64; // off-centre: an arrow from above arrives at the centre
          pts = [
            [x, Math.max(a.y - top - g, tipBot + al)],
            [x, tipBot + al]
          ];
          tip = [x, tipBot];
          dir = 'u';
          break;
        }
        case 'down-elbow': {
          const xo = a.x + W * (main ? 0.5 : 0.36);
          const xi = b.x + W * (main ? 0.5 : b.x > a.x ? 0.3 : 0.7);
          pts = [
            [xo, a.y + H + g],
            [xo, laneIn],
            [xi, laneIn],
            [xi, tipTop - al]
          ];
          tip = [xi, tipTop];
          dir = 'd';
          break;
        }
        case 'down-side': {
          const yo = a.y + H * (main && route.sideFree ? 0.5 : 0.66);
          const xi = b.x + W * (main ? 0.5 : b.x > a.x ? 0.3 : 0.7);
          pts = [
            [a.x + W + g, yo],
            [gutter, yo],
            [gutter, laneIn],
            [xi, laneIn],
            [xi, tipTop - al]
          ];
          tip = [xi, tipTop];
          dir = 'd';
          break;
        }
        case 'up-elbow': {
          const xo = a.x + W * 0.64;
          const xi = b.x + W * 0.64;
          pts = [
            [xo, a.y - top - g],
            [xo, laneOut],
            [xi, laneOut],
            [xi, tipBot + al]
          ];
          tip = [xi, tipBot];
          dir = 'u';
          break;
        }
        default: {
          // 'up-side'
          const yo = a.y + H * 0.34;
          const xi = b.x + W * 0.64;
          pts = [
            [a.x + W + g, yo],
            [gutter, yo],
            [gutter, laneOut],
            [xi, laneOut],
            [xi, tipBot + al]
          ];
          tip = [xi, tipBot];
          dir = 'u';
        }
      }
      return { d: ortho(pts, rad), hd: arrowHead(tip[0], tip[1], dir, al, aw) };
    }

    /** An arrow between two frames of a hand-made arrangement: only their positions are known. */
    freePath(a, b, m) {
      const { W, H, g, al, aw, top, rad, inv } = m;
      const px = this.p.px;
      const dx = b.x - a.x;
      const dy = b.y - a.y;
      const sameRow = Math.abs(dy) < H * 0.6;
      if (sameRow && dx > 0 && dx <= px * 1.6) {
        // neighbour to the right: right edge -> left edge
        const x1 = a.x + W + g;
        const y1 = a.y + H / 2;
        const x2 = b.x - g;
        const y2 = b.y + H / 2;
        const end = x2 - al;
        const c = Math.max((end - x1) / 2, 0);
        return { d: `M${x1},${y1} C${x1 + c},${y1} ${end - c},${y2} ${end},${y2}`, hd: arrowHead(x2, y2, 'r', al, aw) };
      }
      if (sameRow && dx > 0) {
        // skips over other frames: arc above the row
        const x1 = a.x + W * 0.7;
        const y1 = a.y - top - g;
        const x2 = b.x + W * 0.3;
        const y2 = b.y - top - g;
        const lift = H * 0.22;
        return {
          d: `M${x1},${y1} C${x1},${y1 - lift} ${x2},${y2 - al - lift} ${x2},${y2 - al}`,
          hd: arrowHead(x2, y2, 'd', al, aw)
        };
      }
      if (sameRow) {
        // goes back: arc under the row
        const x1 = a.x + W * 0.3;
        const y1 = a.y + H + g;
        const x2 = b.x + W * 0.7;
        const y2 = b.y + H + g;
        const lift = H * 0.22;
        return {
          d: `M${x1},${y1} C${x1},${y1 + lift} ${x2},${y2 + al + lift} ${x2},${y2 + al}`,
          hd: arrowHead(x2, y2, 'u', al, aw)
        };
      }
      if (dy > 0) {
        // target below: out of the bottom, across, and down to just above the target's label
        const x1 = a.x + W / 2;
        const x2 = b.x + W / 2;
        const tip = b.y - top - 3 * inv;
        const end = tip - al;
        const y1 = Math.min(a.y + H + g, end);
        const lane = Math.max((y1 + end) / 2, end - 14 * inv);
        return {
          d: ortho(
            [
              [x1, y1],
              [x1, lane],
              [x2, lane],
              [x2, end]
            ],
            rad
          ),
          hd: arrowHead(x2, tip, 'd', al, aw)
        };
      }
      // target above (leaves off-centre so it does not start where an arrow from above arrives)
      const x1 = a.x + W * 0.64;
      const x2 = b.x + W * 0.64;
      const tip = b.y + H + g;
      const end = tip + al;
      const y1 = Math.max(a.y - top - g, end);
      const lane = Math.min((y1 + end) / 2, end + 14 * inv);
      return {
        d: ortho(
          [
            [x1, y1],
            [x1, lane],
            [x2, lane],
            [x2, end]
          ],
          rad
        ),
        hd: arrowHead(x2, tip, 'u', al, aw)
      };
    }

    // ---- pins ------------------------------------------------------------------------------
    renderPins() {
      const H = this.p.H;
      const W = this.p.W;
      for (const f of this.frames.values()) {
        const old = f.head.querySelector('.fr-cnt');
        const cnt = this.view.countBadge(f.key);
        if (old) old.remove();
        if (cnt) f.head.appendChild(cnt);
        clear(f.pins);
        for (const c of this.view.commentsFor(f.key)) {
          const pin = AV.makePin(this.view, c);
          const below = c.y > H;
          pin.style.left = c.x * W + 'px';
          pin.style.top = Math.min(c.y, H) + 'px';
          if (below) {
            pin.classList.add('is-below');
            pin.title = t('pin.below');
          }
          f.pins.appendChild(pin);
        }
        if (this.draft && this.draft.key === f.key) {
          const d = h('span', { class: 'pin is-draft', 'aria-hidden': 'true' }, '+');
          d.style.left = this.draft.x * W + 'px';
          d.style.top = Math.min(this.draft.y, H) + 'px';
          f.pins.appendChild(d);
          this.draft.el = d;
        }
      }
    }

    pinEl(cid) {
      return this.world.querySelector('.pin[data-cid="' + cid + '"]');
    }

    setDraft(draft) {
      this.draft = draft;
      this.renderPins();
      return draft ? draft.el : null;
    }

    // ---- transform -------------------------------------------------------------------------
    schedule() {
      if (!this.raf)
        this.raf = requestAnimationFrame(() => {
          this.raf = 0;
          this.apply();
        });
    }

    apply() {
      const z = this.z;
      this.world.style.transform = 'translate3d(' + this.tx + 'px,' + this.ty + 'px,0) scale(' + z + ')';
      if (z !== this.appliedZ) {
        this.appliedZ = z;
        this.world.style.setProperty('--z', z);
        this.world.style.setProperty('--inv', 1 / z);
        this.drawEdges();
        this.view.onZoom(z);
      }
      let s = 24 * z;
      while (s < 16) s *= 2;
      while (s > 40) s /= 2;
      this.el.style.backgroundSize = s + 'px ' + s + 'px';
      this.el.style.backgroundPosition = (this.tx % s) + 'px ' + (this.ty % s) + 'px';
      this.el.classList.add('is-moving');
      AV.Pop.reposition();
      this.settle();
    }

    onSettle() {
      // Dropping will-change lets the browser re-raster the layer at the new scale (crisp text).
      this.el.classList.remove('is-moving');
      this.tx = Math.round(this.tx);
      this.ty = Math.round(this.ty);
      this.world.style.transform = 'translate3d(' + this.tx + 'px,' + this.ty + 'px,0) scale(' + this.z + ')';
      this.checkVisible();
      this.view.saveCanvasState();
      AV.Pop.reposition();
    }

    getState() {
      const s = { z: this.z, tx: this.tx, ty: this.ty };
      // The auto-layout depends on the room it was made for: a restored camera needs the same one.
      if (this.basis && !this.manual)
        Object.assign(s, { bw: this.basis.w, bh: this.basis.h, bn: this.basis.narrow ? 1 : 0 });
      return s;
    }

    setState(s) {
      this.stopTween();
      if (!this.manual && s.bw > 0 && s.bh > 0) {
        this.basis = { w: +s.bw, h: +s.bh, narrow: !!s.bn };
        this.layout();
      }
      this.z = clamp(+s.z || 1, MIN_Z, MAX_Z);
      this.tx = +s.tx || 0;
      this.ty = +s.ty || 0;
      this.fitted = false;
      this.apply(); // not batched: nothing may depend on a frame being drawn (headless captures)
    }

    stopTween() {
      cancelAnimationFrame(this.tween);
      this.tween = 0;
    }

    moveTo(target, animate) {
      this.stopTween();
      if (!animate || AV.reducedMotion()) {
        Object.assign(this, target);
        this.apply(); // not batched: nothing may depend on a frame being drawn (headless captures)
        return;
      }
      const from = { z: this.z, tx: this.tx, ty: this.ty };
      const start = performance.now();
      const dur = 200;
      const step = () => {
        // Same clock as `start` (the frame timestamp can run on another one in headless captures).
        const k = Math.min(Math.max(performance.now() - start, 0) / dur, 1);
        const e = 1 - Math.pow(1 - k, 3);
        this.z = from.z + (target.z - from.z) * e;
        this.tx = from.tx + (target.tx - from.tx) * e;
        this.ty = from.ty + (target.ty - from.ty) * e;
        this.apply();
        this.tween = k < 1 ? requestAnimationFrame(step) : 0;
      };
      this.tween = requestAnimationFrame(step);
    }

    /** The box around every frame, plus the margins arrows need around the auto-layout. */
    bounds() {
      let x0 = Infinity;
      let y0 = Infinity;
      let x1 = -Infinity;
      let y1 = -Infinity;
      for (const f of this.frames.values()) {
        x0 = Math.min(x0, f.x);
        y0 = Math.min(y0, f.y);
        x1 = Math.max(x1, f.x + this.p.W);
        y1 = Math.max(y1, f.y + this.p.H);
      }
      if (!isFinite(x0)) return null;
      if (this.auto) {
        x1 += this.auto.mr;
        y0 -= this.auto.mt;
        y1 += this.auto.mb;
      }
      return { x: x0, y: y0, w: x1 - x0, h: y1 - y0 };
    }

    /** True while a finger or the mouse is moving something. */
    busy() {
      return !!this.pinch || !!(this.drag && this.drag.moved);
    }

    fit(animate) {
      this.w = this.el.clientWidth;
      this.hgt = this.el.clientHeight;
      if (!this.w || !this.hgt) return;
      // Fit is also when the automatic arrangement adapts to the canvas (more columns in a wide window).
      if (!this.manual && !this.busy()) this.layout(true);
      const b = this.bounds();
      if (!b) return;
      const pad = this.pads();
      const availW = Math.max(this.w - pad.x * 2, 50);
      const availH = Math.max(this.hgt - pad.top - pad.bottom, 50);
      // On a phone the automatic arrangement fills the width and continues below (drag to move down).
      const tall = !!this.auto && (this.auto.compare || (pad.narrow && this.view.layoutMode !== 'row'));
      const z = clamp(Math.min(availW / b.w, tall ? Infinity : availH / b.h), MIN_Z, 1);
      const tx = Math.round(pad.x + (availW - b.w * z) / 2 - b.x * z);
      const ty = Math.round(pad.top + Math.max((availH - b.h * z) / 2, 0) - b.y * z);
      this.moveTo({ z, tx, ty }, animate);
      this.fitted = true;
    }

    zoomAt(z, px, py, animate) {
      z = clamp(z, MIN_Z, MAX_Z);
      const wx = (px - this.tx) / this.z;
      const wy = (py - this.ty) / this.z;
      this.fitted = false;
      this.moveTo({ z, tx: px - wx * z, ty: py - wy * z }, animate);
    }

    /** Centre one frame and zoom (animated) so it fills the view; used by the screen list. */
    focusFrame(key) {
      const f = this.frames.get(key);
      if (!f) return;
      this.w = this.el.clientWidth;
      this.hgt = this.el.clientHeight;
      if (!this.w || !this.hgt) return;
      const pad = this.pads();
      const availW = Math.max(this.w - pad.x * 2, 50);
      const availH = Math.max(this.hgt - pad.top - pad.bottom, 50);
      const z = clamp(Math.min(availW / this.p.W, availH / this.p.H), MIN_Z, 1);
      this.fitted = false;
      this.moveTo(
        {
          z,
          tx: Math.round(pad.x + (availW - this.p.W * z) / 2 - f.x * z),
          ty: Math.round(pad.top + (availH - this.p.H * z) / 2 - f.y * z)
        },
        true
      );
    }

    zoomBy(factor) {
      this.zoomAt(this.z * factor, this.w / 2, this.hgt / 2, true);
    }

    /** Bring a point of a frame (in frame px) to the middle of the view, zooming in if it is tiny. */
    reveal(key, fx, fy, minZ) {
      const f = this.frames.get(key);
      if (!f) return;
      const z = clamp(Math.max(this.z, minZ || 0), MIN_Z, MAX_Z);
      const x = f.x + (fx == null ? this.p.W / 2 : fx);
      const y = f.y + (fy == null ? this.p.H / 2 : Math.min(fy, this.p.H));
      this.fitted = false;
      this.moveTo({ z, tx: this.w / 2 - x * z, ty: this.hgt / 2 - y * z }, true);
    }

    onResize() {
      const w = this.el.clientWidth;
      const hh = this.el.clientHeight;
      if (!w || !hh || (w === this.w && hh === this.hgt)) return;
      this.w = w;
      this.hgt = hh;
      if (this.fitted) this.fit(false);
      else this.checkVisible();
    }

    // ---- interacting with a screen ----------------------------------------------------------
    /** Let one screen take wheel, clicks and keys (its iframe stops being transparent to events). */
    activate(key) {
      const f = this.frames.get(key);
      if (!f || !f.iframe || !f.loaded || this.view.commentMode) return;
      if (this.active === key) return;
      this.deactivate();
      this.active = key;
      f.activatedAt = performance.now();
      f.el.classList.add('is-active');
      this.el.classList.add('has-active');
      f.iframe.setAttribute('scrolling', 'yes');
      try {
        f.iframe.contentWindow.focus();
      } catch (e) {
        /* not reachable */
      }
    }

    deactivate() {
      const f = this.frames.get(this.active);
      this.active = null;
      this.el.classList.remove('has-active');
      if (!f) return;
      f.el.classList.remove('is-active');
      if (f.iframe) f.iframe.setAttribute('scrolling', 'no');
      try {
        if (f.iframe && f.iframe.contentWindow) f.iframe.contentWindow.blur();
      } catch (e) {
        /* not reachable */
      }
      this.el.focus({ preventScroll: true });
    }

    /** A button of the screen leads to another one: show it and let it take over. */
    goTo(key) {
      this.deactivate();
      this.select(key);
      this.focusFrame(key);
      this.activate(key);
    }

    // ---- input -----------------------------------------------------------------------------
    local(e) {
      const r = this.el.getBoundingClientRect();
      return { x: e.clientX - r.left, y: e.clientY - r.top };
    }

    onWheel(e) {
      e.preventDefault();
      this.stopTween();
      let dx = e.deltaX;
      let dy = e.deltaY;
      if (e.deltaMode === 1) {
        dx *= 16;
        dy *= 16;
      } else if (e.deltaMode === 2) {
        dx *= this.w;
        dy *= this.hgt;
      }
      this.fitted = false;
      if (e.ctrlKey || e.metaKey) {
        // Trackpad pinches arrive as small ctrl+wheel deltas; a mouse wheel notch is ~100.
        const k = Math.abs(dy) < 50 ? 0.01 : 0.0022;
        const p = this.local(e);
        const z = clamp(this.z * Math.exp(-dy * k), MIN_Z, MAX_Z);
        const wx = (p.x - this.tx) / this.z;
        const wy = (p.y - this.ty) / this.z;
        this.z = z;
        this.tx = p.x - wx * z;
        this.ty = p.y - wy * z;
      } else {
        if (e.shiftKey && !dx) {
          dx = dy;
          dy = 0;
        }
        this.tx -= dx;
        this.ty -= dy;
      }
      this.schedule();
    }

    onDown(e) {
      if (e.pointerType === 'mouse' && e.button !== 0 && e.button !== 1) return;
      if (e.target.closest && e.target.closest('.pin, .fr-open, .fr-tools')) return; // these handle their own clicks
      this.stopTween();
      if (this.active) {
        const inActive = e.target.closest && e.target.closest('.fr.is-active .fr-body');
        if (!inActive) this.deactivate();
      }
      const p = this.local(e);
      this.pointers.set(e.pointerId, p);
      try {
        this.el.setPointerCapture(e.pointerId);
      } catch (err) {
        /* synthetic events have no active pointer */
      }
      if (this.pointers.size === 2) {
        const [a, b] = Array.from(this.pointers.values());
        this.pinch = {
          d0: Math.hypot(a.x - b.x, a.y - b.y) || 1,
          z0: this.z,
          wx: ((a.x + b.x) / 2 - this.tx) / this.z,
          wy: ((a.y + b.y) / 2 - this.ty) / this.z
        };
        this.drag = null;
        return;
      }
      const head = e.target.closest ? e.target.closest('.fr-head') : null;
      const frEl = e.target.closest ? e.target.closest('.fr') : null;
      const canMove = head && frEl && !this.view.readonly && !this.view.commentMode && e.button === 0;
      const f = frEl ? this.frames.get(frEl.dataset.key) : null;
      this.drag = {
        type: canMove ? 'frame' : 'pan',
        f,
        target: e.target,
        sx: p.x,
        sy: p.y,
        tx0: this.tx,
        ty0: this.ty,
        fx0: f ? f.x : 0,
        fy0: f ? f.y : 0,
        moved: false,
        cx: e.clientX,
        cy: e.clientY
      };
      if (e.button === 1) e.preventDefault();
    }

    onMove(e) {
      if (!this.pointers.has(e.pointerId)) return;
      const p = this.local(e);
      this.pointers.set(e.pointerId, p);
      if (this.pinch && this.pointers.size >= 2) {
        const [a, b] = Array.from(this.pointers.values());
        const d = Math.hypot(a.x - b.x, a.y - b.y) || 1;
        const z = clamp((this.pinch.z0 * d) / this.pinch.d0, MIN_Z, MAX_Z);
        this.z = z;
        this.tx = (a.x + b.x) / 2 - this.pinch.wx * z;
        this.ty = (a.y + b.y) / 2 - this.pinch.wy * z;
        this.fitted = false;
        this.schedule();
        return;
      }
      const d = this.drag;
      if (!d) return;
      const dx = p.x - d.sx;
      const dy = p.y - d.sy;
      if (!d.moved) {
        if (Math.hypot(dx, dy) < 4) return;
        d.moved = true;
        this.el.classList.add(d.type === 'frame' ? 'is-dragging-frame' : 'is-panning');
        if (d.type === 'frame') {
          this.select(d.f.key);
          // From here on the arrangement is hand-made: arrows follow the frames, not the grid.
          this.auto = null;
          this.manual = true;
          this.labelRoom();
        }
      }
      if (d.type === 'frame') {
        d.f.x = d.fx0 + dx / this.z;
        d.f.y = d.fy0 + dy / this.z;
        d.f.el.style.transform = 'translate(' + d.f.x + 'px,' + d.f.y + 'px)';
        if (!this.raf)
          this.raf = requestAnimationFrame(() => {
            this.raf = 0;
            this.drawEdges();
            AV.Pop.reposition();
          });
      } else {
        this.tx = d.tx0 + dx;
        this.ty = d.ty0 + dy;
        this.fitted = false;
        this.schedule();
      }
    }

    onUp(e) {
      if (!this.pointers.has(e.pointerId)) return;
      this.pointers.delete(e.pointerId);
      if (this.pinch) {
        if (this.pointers.size < 2) this.pinch = null;
        this.drag = null;
        return;
      }
      const d = this.drag;
      this.drag = null;
      this.el.classList.remove('is-panning', 'is-dragging-frame');
      if (!d) return;
      if (e.type === 'pointercancel') {
        if (d.moved && d.type === 'frame') this.layout(); // back to where the frames were
        return;
      }
      if (d.moved) {
        if (d.type === 'frame') {
          d.f.x = Math.round(d.f.x);
          d.f.y = Math.round(d.f.y);
          d.f.el.style.transform = 'translate(' + d.f.x + 'px,' + d.f.y + 'px)';
          this.fitted = false;
          this.view.saveLayout(this.snapshot());
          this.labelRoom();
          this.drawEdges();
        }
        return;
      }
      this.click(d, e);
    }

    click(d, e) {
      const f = d.f;
      if (!f) {
        this.select(null);
        AV.Pop.dismiss();
        return;
      }
      const inBody = d.target.closest && d.target.closest('.fr-body');
      if (this.view.commentMode && !this.view.readonly && inBody) {
        const r = f.body.getBoundingClientRect();
        const at = {
          screen: f.key,
          x: clamp((e.clientX - r.left) / r.width, 0, 1),
          y: Math.max(0, Math.round((e.clientY - r.top) / this.z))
        };
        // Frames show the top of the screen with nothing scrolled, so the point can be asked about directly.
        if (!f.iframe || !f.loaded) {
          this.view.openComposer(at);
          return;
        }
        AV.Frames.inspect(f.iframe, at.x * this.p.W, at.y).then(r => {
          if (r) {
            at.pane = r.pane;
            if (r.target) at.target = r.target;
          }
          if (this.view.commentMode) this.view.openComposer(at);
        });
        return;
      }
      AV.Pop.dismiss();
      const now = performance.now();
      const dbl = this.lastClick.key === f.key && now - this.lastClick.at < 380;
      this.lastClick = { key: f.key, at: now };
      this.select(f.key);
      // A click on the screen itself lets it take over: scroll, buttons and keys reach the page.
      if (inBody && !dbl) this.activate(f.key);
      if (dbl) {
        this.lastClick = { key: null, at: 0 };
        this.view.openFocus(f.key);
      }
    }
  }

  AV.Canvas = Canvas;
  AV.pitch = pitch;
})();
