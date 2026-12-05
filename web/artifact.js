/* Artifacts viewer — one artifact (or project template): top bar, canvas, focus mode, panel, live reload. */
(function () {
  'use strict';

  const AV = window.AV;
  const { h, clear, icon, api, store } = AV;
  const t = window.t;
  const PANEL_TABS = ['decisions', 'comments', 'info', 'changelog'];
  const DEFAULT_VP = { desktop: [1440, 900], mobile: [390, 844] };

  function typing(e) {
    const el = e.target;
    return !!el && (el.isContentEditable || /^(INPUT|TEXTAREA|SELECT)$/.test(el.tagName || ''));
  }

  class ArtifactView {
    constructor(root, route) {
      this.root = root;
      this.id = route.id;
      this.isTemplate = route.kind === 'template';
      this.apiBase = '/api/artifacts/' + encodeURIComponent(this.id);
      this.path = (this.isTemplate ? '/t/' : '/a/') + encodeURIComponent(this.id);
      const q = route.query;
      this.query = q;
      const v = parseInt(q.get('version') || '', 10);
      this.version = !this.isTemplate && v > 0 ? v : null;
      this.overview = q.get('overview') === '1';
      const narrow = AV.isNarrow();
      const qvp = q.get('viewport');
      this.viewport = qvp === 'mobile' || qvp === 'desktop' ? qvp : narrow && !this.overview ? 'mobile' : 'desktop';
      this.stored = store.get('view:' + this.path, {}) || {};
      this.highlight = !!this.stored.hl;
      this.hideResolved = !!this.stored.hideResolved;
      this.layoutMode = this.stored.layout === 'row' || this.stored.layout === 'compare' ? this.stored.layout : 'auto';
      this.hideToday = !!this.stored.hideToday;
      this.shownCache = null;
      this.tplMeta = null;
      this.helpOpen = false;
      const qp = q.get('panel');
      this.panelTab = PANEL_TABS.includes(qp)
        ? qp
        : PANEL_TABS.includes(this.stored.tab)
          ? this.stored.tab
          : 'decisions';
      this.panelOpen = this.overview
        ? false
        : qp != null
          ? qp !== '0'
          : narrow
            ? false
            : store.get('panelOpen', window.innerWidth >= 1100);
      this.notesOpen = store.get('notesOpen', !narrow);
      this.commentMode = false;
      this.mode = 'canvas';
      this.focusKey = null;
      this.detail = null;
      this.layout = {};
      this.layoutDirty = false;
      this.pendingFrames = 0;
      this.settledFrames = 0;
      this.ready = false;
      this.dead = false;
      this.seq = 0;
      this.canvasShown = false;
      this.timers = [];
      delete document.documentElement.dataset.ready;

      this.onKey = this.onKey.bind(this);
      this.refresh = AV.debounce(() => this.fetchDetail(), 120);
      this.pushLayout = AV.debounce(() => this.sendLayout(), 500);
      document.addEventListener('keydown', this.onKey);

      this.renderLoading();
      this.load();
    }

    destroy() {
      this.dead = true;
      document.removeEventListener('keydown', this.onKey);
      this.refresh.cancel();
      if (this.layoutDirty) this.pushLayout.flush();
      else this.pushLayout.cancel();
      for (const id of this.timers) clearTimeout(id);
      document.removeEventListener('pointerdown', this.closeHelp, true);
      document.removeEventListener('pointerdown', this.closeMenu, true);
      if (this.liveOff) this.liveOff();
      if (this.onVisible) document.removeEventListener('visibilitychange', this.onVisible);
      if (this.es) this.es.close();
      this.es = null;
      if (this.canvas) this.canvas.destroy();
      if (this.focus) this.focus.destroy();
      if (this.panel) this.panel.destroy();
      AV.Pop.close();
      clear(this.root);
    }

    later(fn, ms) {
      this.timers.push(
        setTimeout(() => {
          if (!this.dead) fn();
        }, ms)
      );
    }

    // ---- data accessors --------------------------------------------------------------------
    get artifact() {
      return this.detail.artifact;
    }
    /** Every screen of the artifact, whatever the "hide Today" filter says. */
    get allScreens() {
      return this.detail.screens || [];
    }
    /** The screens on show: without the "Today" references while that filter is on. */
    get screens() {
      return this.shown().screens;
    }
    get edges() {
      return this.shown().edges;
    }

    static isToday(s) {
      return !!s && s.kind === 'reference' && !!s.compare_with;
    }

    hasToday() {
      return this.allScreens.some(ArtifactView.isToday);
    }

    shown() {
      const d = this.detail;
      const on = this.hideToday;
      const c = this.shownCache;
      if (c && c.d === d && c.screens0 === d.screens && c.edges0 === d.edges && c.on === on) return c;
      const all = d.screens || [];
      const hide = on && all.some(ArtifactView.isToday);
      const screens = hide ? all.filter(x => !ArtifactView.isToday(x)) : all;
      const keys = new Set(screens.map(x => x.key));
      const edges = hide ? (d.edges || []).filter(e => keys.has(e.from) && keys.has(e.to)) : d.edges || [];
      this.shownCache = { d, screens0: d.screens, edges0: d.edges, on, screens, edges };
      return this.shownCache;
    }

    /** Tag of a screen in the flow: Today / New / Variant / Reference, or ''. */
    kindTag(s) {
      if (s.kind === 'variant') return t('kind.variant');
      if (s.kind === 'reference') return s.compare_with ? t('kind.today') : t('kind.reference');
      if (this.allScreens.some(x => x.kind === 'reference' && x.compare_with === s.key)) return t('kind.new');
      return '';
    }
    get decisions() {
      return this.detail.decisions || { exists: false, items: [], total: 0, answered: 0 };
    }
    get comments() {
      return this.detail.comments || [];
    }
    /** «What changed in vN» of the version on screen (null when none). */
    get changes() {
      return this.detail.changes || null;
    }
    /** Screen key → 'new' | 'changed' for the screens that version touched. */
    get changedScreens() {
      const m = new Map();
      const c = this.changes;
      for (const s of (c && c.screens) || []) if (s.kind !== 'removed') m.set(s.file, s.kind);
      return m;
    }
    get readonly() {
      return !!this.detail.readonly;
    }
    get viewports() {
      return Object.assign({}, DEFAULT_VP, this.detail.artifact.viewports || {});
    }
    get vp() {
      return this.viewports[this.viewport] || DEFAULT_VP[this.viewport];
    }

    screenByKey(key) {
      return this.screens.find(s => s.key === key) || null;
    }

    /** The screen a `?screen=` value names (its key, or just its file name), or null. */
    findScreen(name) {
      if (!name) return null;
      if (this.screenByKey(name)) return name;
      const byFile = this.screens.find(s => AV.keyFile(s.key) === name);
      return byFile ? byFile.key : null;
    }

    screenTitle(key) {
      const s = this.screenByKey(key);
      return s ? s.title || s.key : key;
    }

    /** Comments still open (not resolved) on a screen, in any viewport: the number the badges show. */
    openCount(key) {
      return this.comments.filter(c => c.screen === key && !c.resolved).length;
    }

    /** `<span class="fr-cnt">2</span>` for a screen with open comments; null when there are none. */
    countBadge(key) {
      const n = this.openCount(key);
      return n
        ? h(
            'span',
            { class: 'fr-cnt', title: t('count.title', { n }), 'aria-label': t('count.title', { n }) },
            String(n)
          )
        : null;
    }

    commentsFor(key) {
      return this.comments.filter(
        c => c.screen === key && (c.viewport || 'desktop') === this.viewport && !(this.hideResolved && c.resolved)
      );
    }

    /**
     * Which screen (if any) a URL inside the artifact points to. Screens send these URLs (web/frames.js): only a
     * screen key, the mockup's index or an outside http(s) address ever comes out of here.
     */
    resolveUrl(href) {
      let u;
      try {
        u = new URL(String(href), location.href);
      } catch (e) {
        return {};
      }
      if (u.origin !== location.origin) return { external: /^https?:$/.test(u.protocol) };
      // Viewer paths on both sides: the screen prefix (or the frame prefix) taken off.
      let base = AV.unbase(this.detail.base || '');
      let path = AV.unscreen(u.pathname);
      try {
        base = decodeURIComponent(base);
        path = decodeURIComponent(path);
      } catch (e) {
        /* keep the raw strings */
      }
      if (!path.startsWith(base)) return {};
      const rel = path.slice(base.length);
      const tries = [rel + u.search + u.hash, rel + u.search, rel];
      for (const k of tries) if (this.screenByKey(k)) return { key: k };
      const byFile = this.screens.find(s => AV.keyFile(s.key) === rel);
      if (byFile) return { key: byFile.key };
      return { index: rel === '' || rel === 'index.html' };
    }

    // ---- loading ---------------------------------------------------------------------------
    detailUrl() {
      if (this.isTemplate) return '/api/templates/' + encodeURIComponent(this.id);
      return this.apiBase + (this.version ? '?version=' + this.version : '');
    }

    renderLoading() {
      clear(this.root).appendChild(
        h(
          'div',
          { class: 'av is-loading' },
          h(
            'header',
            { class: 'tb' },
            h(
              'a',
              { class: 'ibtn', href: '/', 'data-link': '', 'aria-label': t('top.back'), title: t('top.back') },
              icon('back')
            ),
            h('span', { class: 'sk-line', style: { width: '180px' } })
          ),
          h('div', { class: 'av-wait', role: 'status' }, t('loading'))
        )
      );
    }

    renderError(e) {
      const notFound = e && e.status === 404;
      // A version that is not there (removed, or a mistyped link) is not a missing artifact: offer the current one.
      const noVersion = notFound && this.version != null;
      const title = !notFound
        ? t('view.loadError')
        : noVersion
          ? t('view.versionNotFound', { n: this.version })
          : this.isTemplate
            ? t('view.templateNotFound')
            : t('view.notFound');
      const body = !notFound ? AV.errText(e) : noVersion ? t('view.versionNotFoundBody') : t('view.notFoundBody');
      clear(this.root).appendChild(
        h(
          'div',
          { class: 'av' },
          h(
            'header',
            { class: 'tb' },
            h(
              'a',
              { class: 'ibtn', href: '/', 'data-link': '', 'aria-label': t('top.back'), title: t('top.back') },
              icon('back')
            ),
            h('span', { class: 'tb-title' }, this.id)
          ),
          h(
            'div',
            { class: 'empty' },
            h('h2', null, title),
            h('p', null, body),
            h(
              'div',
              { class: 'row' },
              noVersion
                ? h(
                    'button',
                    { class: 'btn is-primary', type: 'button', onclick: () => this.setVersion(null) },
                    t('banner.toCurrent')
                  )
                : null,
              h('a', { class: 'btn', href: '/', 'data-link': '' }, t('view.toGallery')),
              notFound
                ? null
                : h(
                    'button',
                    {
                      class: 'btn',
                      type: 'button',
                      onclick: () => {
                        this.renderLoading();
                        this.load();
                      }
                    },
                    t('retry')
                  )
            )
          )
        )
      );
    }

    async load() {
      try {
        const d = await api('GET', this.detailUrl());
        // Where each template screen was captured from comes with the screens; a server that does not send
        // it yet leaves it in the template's own manifest.
        const described = (d.screens || []).some(s => s && (s.source != null || s.captured_at != null));
        if (this.isTemplate && !described) this.tplMeta = await this.loadTemplateMeta(d.base);
        if (this.dead) return;
        this.detail = d;
        this.layout = Object.assign({}, d.artifact.layout || {});
        this.sig = this.signature(d);
        this.build();
      } catch (e) {
        if (!this.dead) this.renderError(e);
      }
    }

    /**
     * Where each template screen was captured from, read from the template's own manifest (a static file).
     * Only used when the detail API does not say; without either the frames simply have no extra tooltip.
     */
    async loadTemplateMeta(base) {
      const out = {};
      try {
        const res = await fetch(AV.url((base || '') + 'template.json'), { cache: 'no-store' });
        const tm = res.ok ? await res.json() : null;
        for (const sc of tm && Array.isArray(tm.screens) ? tm.screens : []) {
          if (!sc || typeof sc !== 'object') continue;
          const file = sc.file || (sc.name ? sc.name + '.html' : '');
          if (file) out[file] = { source: sc.source || '', captured: sc.captured_at || '' };
        }
      } catch (e) {
        /* optional */
      }
      return out;
    }

    templateInfo(key) {
      if (!this.isTemplate) return null;
      const s = this.screenByKey(key);
      if (s && (s.source != null || s.captured_at != null))
        return { source: s.source || '', captured: s.captured_at || '' };
      return (this.tplMeta && this.tplMeta[AV.keyFile(key)]) || null;
    }

    /** Tooltip of a frame label for a template screen: where and when it was captured. */
    screenTip(sc) {
      const info = this.templateInfo(sc.key);
      if (!info) return '';
      const lines = [sc.title || sc.key];
      if (info.source) lines.push(t('tpl.source', { url: info.source }));
      if (info.captured) lines.push(t('tpl.captured', { date: AV.fmtDate(info.captured, true) }));
      return lines.join('\n');
    }

    async fetchDetail() {
      const seq = ++this.seq;
      try {
        const d = await api('GET', this.detailUrl());
        if (this.dead || seq !== this.seq) return;
        this.setDetail(d);
      } catch (e) {
        /* a failed background refresh keeps what is on screen */
      }
    }

    signature(d) {
      return JSON.stringify([
        (d.screens || []).map(s => [s.key, s.url, s.title, s.kind, s.label, s.compare_with]),
        (d.edges || []).map(e => [e.from, e.to, e.kind])
      ]);
    }

    // ---- build -----------------------------------------------------------------------------
    build() {
      const a = this.artifact;

      this.cvEl = h('div', { class: 'cv', 'aria-label': t('canvas.label') });
      this.fxEl = h('div', { class: 'fx', hidden: true });
      this.hintEl = h(
        'div',
        { class: 'cm-hint', hidden: true },
        icon('comment', 14),
        h('span', null, t('comment.modeHint')),
        h('button', { class: 'btn is-quiet', type: 'button', onclick: () => this.setCommentMode(false) }, t('done'))
      );
      this.stage = h('div', { class: 'av-stage' }, this.cvEl, this.fxEl, this.hintEl);
      if (this.overview) {
        this.stage.appendChild(
          h(
            'div',
            { class: 'ov-cap' },
            h('b', null, a.title || this.id),
            a.project ? h('span', null, a.project) : null,
            this.isTemplate ? null : AV.statusChip(a.status)
          )
        );
      }
      this.pnEl = h('aside', { class: 'pn', 'aria-label': t('panel.label') });
      this.banner = h('div', { class: 'bn', hidden: true });
      this.el = h(
        'div',
        { class: 'av' + (this.overview ? ' is-overview' : '') },
        this.buildTop(),
        this.banner,
        h('div', { class: 'av-main' }, this.stage, this.pnEl)
      );
      clear(this.root).appendChild(this.el);
      this.cvEl.addEventListener('scroll', () => {
        // Focusing a frame can make the browser scroll the clipped container; the transform is the only camera.
        this.cvEl.scrollLeft = 0;
        this.cvEl.scrollTop = 0;
      });

      this.canvas = new AV.Canvas(this, this.cvEl);
      this.focus = new AV.Focus(this, this.fxEl);
      this.panel = new AV.Panel(this, this.pnEl);
      this.canvas.build();
      if (a.missing) {
        // The folder is gone (moved, renamed, another machine): saying "add HTML files" would mislead.
        this.stage.appendChild(
          h(
            'div',
            { class: 'empty is-over' },
            h('h2', null, t('gallery.missing')),
            h('p', null, t('view.missingBody')),
            a.path ? h('p', null, h('code', null, a.path)) : null
          )
        );
      } else if (!this.screens.length) {
        this.stage.appendChild(
          h(
            'div',
            { class: 'empty is-over' },
            h('h2', null, t('view.noScreens')),
            h('p', null, t('view.noScreensBody'))
          )
        );
      }

      this.patchTop();
      this.setPanel(this.panelOpen, true);
      this.panelTab = this.panel.setTab(this.panelTab);
      this.panel.update();
      this.setHighlight(this.highlight, true);

      const start = this.query.get('screen');
      const startKey = this.findScreen(start);
      if (startKey) this.openFocus(startKey);
      else if (AV.isNarrow() && !this.overview && this.screens.length) this.openFocus(this.screens[0].key);
      else this.showCanvas();

      const jump = this.query.get('comment');
      if (jump && this.comments.some(c => c.id === jump)) this.later(() => this.jumpToComment(jump), 60);

      if (!this.isTemplate && this.version == null && !this.overview && window.EventSource) this.armLive();
      this.started = true;
      this.later(() => this.markReady(), 5000);
      if (!this.screens.length) this.markReady();
    }

    buildTop() {
      const a = this.artifact;
      this.titleEl = h('h1', { class: 'tb-title' });
      this.projEl = h('span', { class: 'tb-proj' });

      this.statusSel = h(
        'select',
        {
          'aria-label': t('top.status'),
          onchange: () => this.patchArtifact({ status: this.statusSel.value })
        },
        AV.STATUSES.map(s => h('option', { value: s }, t('status.' + s)))
      );
      this.statusWrap = h(
        'label',
        { class: 'sel tb-status' },
        h('i', { class: 'dot' }),
        this.statusSel,
        icon('down', 12)
      );

      this.versionSel = h('select', {
        'aria-label': t('top.version'),
        onchange: () => this.setVersion(this.versionSel.value ? parseInt(this.versionSel.value, 10) : null)
      });
      this.versionWrap = h('label', { class: 'sel tb-version' }, icon('layers', 14), this.versionSel, icon('down', 12));

      const vpBtn = name =>
        h(
          'button',
          {
            class: 'seg-b',
            type: 'button',
            title: t('viewport.' + name),
            'aria-label': t('viewport.' + name),
            onclick: () => this.setViewport(name)
          },
          icon(name),
          h('span', null, t('viewport.' + name))
        );
      this.vpBtns = { desktop: vpBtn('desktop'), mobile: vpBtn('mobile') };
      const seg = h(
        'div',
        { class: 'seg tb-vp', role: 'group', 'aria-label': t('top.viewport') },
        this.vpBtns.desktop,
        this.vpBtns.mobile
      );

      this.hlBtn = h(
        'button',
        {
          class: 'btn is-toggle tb-hl',
          type: 'button',
          title: t('top.highlightTitle'),
          onclick: () => this.setHighlight(!this.highlight)
        },
        icon('spark'),
        h('span', null, t('top.highlight'))
      );
      this.todayBtn = h(
        'button',
        {
          class: 'btn is-toggle tb-today',
          type: 'button',
          title: t('top.hideTodayTitle'),
          hidden: true,
          onclick: () => this.setHideToday(!this.hideToday)
        },
        icon('eye'),
        h('span', null, t('top.hideToday'))
      );
      this.listBtn = h(
        'button',
        {
          class: 'btn is-toggle tb-list',
          type: 'button',
          title: t('list.title') + ' (G)',
          'aria-label': t('list.title'),
          'aria-haspopup': 'dialog',
          'aria-expanded': 'false',
          onclick: () => this.setList(!this.listOpen)
        },
        icon('screens'),
        h('span', null, t('list.btn'))
      );
      this.buildList();
      this.stepsBtn = h(
        'button',
        {
          class: 'btn is-toggle tb-steps',
          type: 'button',
          title: t('top.stepsTitle'),
          onclick: () => this.setSteps(!this.stepsOn())
        },
        icon('right'),
        h('span', null, t('top.steps'))
      );
      this.cmBtn = h(
        'button',
        {
          class: 'btn is-toggle tb-cm',
          type: 'button',
          title: t('top.commentTitle') + ' (C)',
          'aria-label': t('top.comment'),
          onclick: () => this.setCommentMode(!this.commentMode)
        },
        icon('comment'),
        h('span', null, t('top.comment'))
      );

      this.zoomLabel = h(
        'button',
        {
          class: 'zoom-n',
          type: 'button',
          title: t('zoom.reset') + ' (1)',
          'aria-label': t('zoom.reset'),
          onclick: () => this.canvas.zoomAt(1, this.canvas.w / 2, this.canvas.hgt / 2, true)
        },
        '100%'
      );
      this.zoomBox = h(
        'div',
        { class: 'zoom tb-zoom', role: 'group', 'aria-label': t('zoom.label') },
        h(
          'button',
          {
            class: 'ibtn',
            type: 'button',
            'aria-label': t('zoom.out'),
            title: t('zoom.out') + ' (−)',
            onclick: () => this.canvas.zoomBy(1 / 1.25)
          },
          icon('minus')
        ),
        this.zoomLabel,
        h(
          'button',
          {
            class: 'ibtn',
            type: 'button',
            'aria-label': t('zoom.in'),
            title: t('zoom.in') + ' (+)',
            onclick: () => this.canvas.zoomBy(1.25)
          },
          icon('plus')
        ),
        h(
          'button',
          {
            class: 'btn is-quiet zoom-fit',
            type: 'button',
            title: t('zoom.fitTitle') + ' (0)',
            onclick: () => this.canvas.fit(true)
          },
          icon('fit'),
          h('span', null, t('zoom.fit'))
        )
      );

      const layBtn = (mode, ic) =>
        h(
          'button',
          {
            class: 'seg-b',
            type: 'button',
            title: t('layout.label') + ': ' + t('layout.' + mode),
            'aria-label': t('layout.label') + ': ' + t('layout.' + mode),
            onclick: () => this.setLayoutMode(mode)
          },
          icon(ic),
          h('span', null, t('layout.' + mode))
        );
      this.layBtns = { auto: layBtn('auto', 'wrap'), row: layBtn('row', 'row'), compare: layBtn('compare', 'layers') };
      this.laySeg = h(
        'div',
        { class: 'seg tb-lay', role: 'group', 'aria-label': t('layout.label') },
        this.layBtns.auto,
        this.layBtns.row,
        this.layBtns.compare
      );

      const keyRow = (keys, what) =>
        h(
          'div',
          { class: 'kb-row' },
          h(
            'dt',
            null,
            keys.map((k, i) => [i ? h('span', { class: 'kb-or' }, t('keys.or')) : null, h('kbd', null, k)])
          ),
          h('dd', null, what)
        );
      this.helpPop = h(
        'div',
        { class: 'kb', role: 'dialog', 'aria-label': t('keys.title'), hidden: true },
        h('h2', { class: 'pn-h' }, t('keys.title')),
        h('h3', { class: 'kb-h' }, t('keys.canvas')),
        h(
          'dl',
          null,
          keyRow([t('keys.drag'), t('keys.scroll')], t('keys.pan')),
          keyRow(['Ctrl + ' + t('keys.scroll'), t('keys.pinch')], t('keys.zoom')),
          keyRow(['0'], t('zoom.fitTitle')),
          keyRow(['1'], t('zoom.reset')),
          keyRow(['+', '−'], t('keys.zoomStep')),
          keyRow(['←', '→'], t('keys.select')),
          keyRow(['Enter', t('keys.dblclick')], t('keys.open')),
          keyRow(['G'], t('list.title')),
          keyRow(['C'], t('keys.comment'))
        ),
        h('h3', { class: 'kb-h' }, t('keys.focus')),
        h(
          'dl',
          null,
          keyRow(['←', '→'], t('keys.step')),
          keyRow(['N'], t('keys.notes')),
          keyRow(['Esc'], t('focus.close'))
        ),
        h('p', { class: 'hint' }, h('kbd', null, '?'), ' ', t('keys.toggle'))
      );
      this.helpBtn = h(
        'button',
        {
          class: 'ibtn is-toggle tb-help',
          type: 'button',
          'aria-label': t('keys.title'),
          title: t('keys.title') + ' (?)',
          'aria-expanded': 'false',
          onclick: e => {
            e.stopPropagation();
            this.setHelp(!this.helpOpen);
          }
        },
        icon('help')
      );

      // Says what waits inside the panel ("Decisions 2/7"), so it is found even when the panel is closed.
      this.panelLabel = h('span', { class: 'tb-plabel' });
      this.panelCount = h('span', { class: 'tb-pcount' });
      this.panelBtn = h(
        'button',
        {
          class: 'btn is-toggle tb-panel',
          type: 'button',
          'aria-label': t('top.panel'),
          title: t('top.panel'),
          onclick: () => this.setPanel(!this.panelOpen)
        },
        icon('panel'),
        this.panelLabel,
        this.panelCount
      );
      this.moreBtn = h(
        'button',
        {
          class: 'ibtn tb-more',
          type: 'button',
          'aria-label': t('top.more'),
          title: t('top.more'),
          'aria-expanded': 'false',
          onclick: e => {
            e.stopPropagation();
            this.setMenu(!this.top.classList.contains('is-menu-open'));
          }
        },
        icon('more')
      );
      this.canvasBtn = h(
        'button',
        {
          class: 'btn is-quiet tb-canvas',
          type: 'button',
          onclick: () => {
            this.setMenu(false);
            if (this.mode === 'focus') this.closeFocus();
            else if (this.screens.length) this.openFocus(this.canvas.selected || this.screens[0].key);
          }
        },
        icon('grid'),
        h('span', null, '')
      );

      // On phones this group becomes the overflow menu (see .tb-extra in app.css).
      const extra = h(
        'div',
        { class: 'tb-extra' },
        this.statusWrap,
        this.versionWrap,
        this.hlBtn,
        this.todayBtn,
        this.stepsBtn,
        this.zoomBox,
        this.laySeg,
        this.listBtn,
        this.canvasBtn
      );
      this.top = h(
        'header',
        { class: 'tb' },
        h(
          'a',
          { class: 'ibtn tb-back', href: '/', 'data-link': '', 'aria-label': t('top.back'), title: t('top.back') },
          icon('back')
        ),
        h('div', { class: 'tb-name' }, this.titleEl, this.projEl),
        extra,
        seg,
        this.cmBtn,
        this.panelBtn,
        this.helpBtn,
        this.moreBtn,
        this.helpPop,
        this.listPop
      );
      this.top.addEventListener('click', e => {
        if (e.target.closest('.tb-extra') && e.target.closest('button')) this.setMenu(false);
      });
      this.closeMenu = e => {
        if (!this.top.contains(e.target)) this.setMenu(false);
      };
      this.closeList = e => {
        if (!this.listPop.contains(e.target) && !this.listBtn.contains(e.target)) this.setList(false);
      };
      this.closeHelp = e => {
        if (!this.helpPop.contains(e.target) && !this.helpBtn.contains(e.target)) this.setHelp(false);
      };
      if (a.status === 'template') this.statusWrap.hidden = true;
      return this.top;
    }

    setMenu(open) {
      this.top.classList.toggle('is-menu-open', open);
      this.moreBtn.setAttribute('aria-expanded', open ? 'true' : 'false');
      document.removeEventListener('pointerdown', this.closeMenu, true);
      if (open) document.addEventListener('pointerdown', this.closeMenu, true);
    }

    /** The list of keyboard shortcuts (the "?" button, or the ? key). */
    setHelp(open) {
      this.helpOpen = !!open;
      this.helpPop.hidden = !this.helpOpen;
      this.helpBtn.classList.toggle('is-on', this.helpOpen);
      this.helpBtn.setAttribute('aria-expanded', this.helpOpen ? 'true' : 'false');
      document.removeEventListener('pointerdown', this.closeHelp, true);
      if (this.helpOpen) document.addEventListener('pointerdown', this.closeHelp, true);
    }

    /** Sync the top bar and banner with the current detail and state. */
    patchTop() {
      const a = this.artifact;
      const ro = this.readonly;
      this.titleEl.textContent = a.title || this.id;
      this.titleEl.title = a.title || this.id;
      document.title = (a.title || this.id) + ' — ' + t('app.title');
      this.projEl.textContent = a.project || '';
      this.projEl.hidden = !a.project;

      // Always what the server has, also while the select keeps the focus after a choice (a refused change
      // must not stay on show). A change being sent is the one exception.
      if (!this.statusSending) this.statusSel.value = AV.STATUSES.includes(a.status) ? a.status : 'draft';
      this.statusSel.disabled = ro;
      this.statusWrap.className = 'sel tb-status st-' + a.status;

      const versions = this.detail.versions || [];
      clear(this.versionSel);
      this.versionSel.appendChild(h('option', { value: '' }, t('version.current')));
      for (const v of versions.slice().reverse()) {
        this.versionSel.appendChild(
          h(
            'option',
            { value: String(v.n) },
            t('version.n', { n: v.n }) + (v.label ? ' — ' + v.label : '') + '  ' + AV.fmtDate(v.at)
          )
        );
      }
      this.versionSel.value = this.version ? String(this.version) : '';
      this.versionWrap.hidden = this.isTemplate || (!versions.length && !this.version);

      for (const name in this.vpBtns) {
        const on = name === this.viewport;
        this.vpBtns[name].classList.toggle('is-on', on);
        this.vpBtns[name].setAttribute('aria-pressed', on ? 'true' : 'false');
      }
      // Neither is lit while the screens sit where the user dragged them; picking one arranges them again.
      const manual = Object.keys(this.layout || {}).length > 0;
      for (const name in this.layBtns) {
        const on = !manual && name === this.layoutMode;
        this.layBtns[name].classList.toggle('is-on', on);
        this.layBtns[name].setAttribute('aria-pressed', on ? 'true' : 'false');
      }
      this.hlBtn.classList.toggle('is-on', this.highlight);
      this.hlBtn.setAttribute('aria-pressed', this.highlight ? 'true' : 'false');
      this.todayBtn.hidden = !this.hasToday();
      this.todayBtn.classList.toggle('is-on', this.hideToday);
      this.todayBtn.setAttribute('aria-pressed', this.hideToday ? 'true' : 'false');
      this.listBtn.hidden = !this.allScreens.length;
      this.listBtn.classList.toggle('is-on', !!this.listOpen);
      this.stepsBtn.hidden = !this.hasSteps();
      this.stepsBtn.classList.toggle('is-on', this.stepsOn());
      this.stepsBtn.setAttribute('aria-pressed', this.stepsOn() ? 'true' : 'false');
      this.canvas.drawSteps();
      this.focus.applySteps();
      this.cmBtn.hidden = ro;
      this.cmBtn.classList.toggle('is-on', this.commentMode);
      this.cmBtn.setAttribute('aria-pressed', this.commentMode ? 'true' : 'false');
      this.panelBtn.classList.toggle('is-on', this.panelOpen);
      this.panelBtn.setAttribute('aria-pressed', this.panelOpen ? 'true' : 'false');
      this.canvasBtn.lastChild.textContent = this.mode === 'focus' ? t('focus.close') : t('focus.open');

      const open = this.comments.filter(c => !c.resolved).length;
      const d = this.decisions;
      const left = d.total ? d.total - d.answered : 0;
      if (d.total) {
        this.panelLabel.textContent = t('panel.decisions');
        this.panelCount.textContent = d.answered + '/' + d.total;
        this.panelCount.classList.toggle('is-open', left > 0 && !ro);
      } else if (!this.isTemplate) {
        this.panelLabel.textContent = t('panel.comments');
        this.panelCount.textContent = open || '';
        this.panelCount.classList.toggle('is-open', open > 0 && !ro);
      } else {
        this.panelLabel.textContent = t('panel.info');
        this.panelCount.textContent = '';
      }
      this.panelCount.hidden = !this.panelCount.textContent;

      clear(this.banner);
      if (this.isTemplate) {
        this.banner.hidden = false;
        this.banner.appendChild(h('b', null, t('banner.templateTitle')));
        this.banner.appendChild(h('span', { class: 'bn-note' }, t('banner.template')));
      } else if (this.version != null) {
        const v = versions.find(x => x.n === this.version);
        this.banner.hidden = false;
        this.banner.appendChild(
          h('span', null, t('banner.version', { n: this.version, date: v ? AV.fmtDate(v.at, true) : '' }))
        );
        this.banner.appendChild(
          h('button', { class: 'btn', type: 'button', onclick: () => this.setVersion(null) }, t('banner.toCurrent'))
        );
      } else {
        this.banner.hidden = true;
      }
    }

    // ---- state changes ---------------------------------------------------------------------
    persist() {
      if (this.overview) return;
      store.set('view:' + this.path, this.stored);
    }

    /** Write the state into the address. `push` adds a history entry (entering focus mode from the canvas). */
    syncUrl(push) {
      const q = new URLSearchParams();
      if (this.version) q.set('version', this.version);
      if (this.viewport !== (AV.isNarrow() ? 'mobile' : 'desktop')) q.set('viewport', this.viewport);
      if (this.mode === 'focus' && this.focusKey) q.set('screen', this.focusKey);
      for (const keep of ['overview', 'theme', 'lang']) if (this.query.get(keep)) q.set(keep, this.query.get(keep));
      const qs = q.toString();
      const url = this.path + (qs ? '?' + qs : '');
      if (push) AV.setUrl(url, true, { avFocus: true });
      else AV.setUrl(url, false, history.state);
    }

    /**
     * The browser's Back or Forward changed the address. When it still names this artifact, only focus mode
     * and the viewport follow it (nothing is rebuilt) and the answer is true.
     */
    onPop(route) {
      if (this.dead || !this.detail || !this.el) return false;
      const q = route.query;
      const v = parseInt(q.get('version') || '', 10);
      if (route.kind !== (this.isTemplate ? 'template' : 'artifact') || route.id !== this.id) return false;
      if ((v > 0 && !this.isTemplate ? v : null) !== this.version || (q.get('overview') === '1') !== this.overview)
        return false;
      this.query = q;
      const key = this.findScreen(q.get('screen'));
      if (key && (this.mode !== 'focus' || this.focusKey !== key)) this.openFocus(key, true);
      else if (!key && this.mode === 'focus') this.closeFocus(true, true);
      const vp = q.get('viewport');
      this.setViewport(vp === 'mobile' || vp === 'desktop' ? vp : AV.isNarrow() ? 'mobile' : 'desktop', true);
      return true;
    }

    /** The history entry that focus mode added has been left (see closeFocus): tidy the address. */
    onBack() {
      if (!this.dead && this.el) this.syncUrl();
    }

    /**
     * Close the comment popover before the view changes under it. A half-written comment or reply keeps it
     * open (and gets the keyboard back), and then the change does not happen, unless `force`.
     */
    leavePop(force) {
      if (force) {
        AV.Pop.close();
        return true;
      }
      if (AV.Pop.dismiss()) return true;
      const ta = AV.Pop.el && AV.Pop.el.querySelector('textarea');
      if (ta) ta.focus({ preventScroll: true });
      return false;
    }

    setViewport(name, force) {
      if (name !== 'desktop' && name !== 'mobile') return;
      if (name === this.viewport) return;
      if (!this.leavePop(force)) return;
      this.viewport = name;
      this.canvas.resize();
      if (this.mode === 'canvas') this.canvas.fit(false);
      else this.canvasShown = false; // refit when the canvas comes back
      this.focus.update();
      this.focus.renderPins();
      this.patchTop();
      this.syncUrl();
    }

    setHighlight(on, silent) {
      this.highlight = !!on;
      this.canvas.applyHighlight();
      this.focus.applyHighlight();
      if (silent) return;
      this.stored.hl = this.highlight;
      this.persist();
      this.patchTop();
    }

    /** Does any screen name its next step (data-next)? Older artifacts do not: no switch for them. */
    hasSteps() {
      return this.screens.some(s => s.next_to);
    }

    /** "Show steps": on by default everywhere (canvas, Compare and real size), so the button that leads to the next screen is ringed and clickable. Canvas and real size keep separate switches. */
    stepsOn() {
      return this.mode === 'focus' ? this.stored.stf !== false : this.stored.stc !== false;
    }

    setSteps(on) {
      this.stored[this.mode === 'focus' ? 'stf' : 'stc'] = !!on;
      this.persist();
      this.patchTop();
    }

    setCommentMode(on) {
      this.commentMode = !!on && !this.readonly;
      this.el.classList.toggle('is-commenting', this.commentMode);
      this.focus.setCommentMode(this.commentMode);
      this.hintEl.hidden = !this.commentMode;
      if (!this.commentMode) AV.Pop.dismiss();
      this.patchTop();
    }

    setHideResolved(on) {
      this.hideResolved = !!on;
      this.stored.hideResolved = this.hideResolved;
      this.persist();
      this.canvas.renderPins();
      this.focus.renderPins();
      this.panel.renderComments();
    }

    setPanel(open, silent) {
      this.panelOpen = !!open;
      this.el.classList.toggle('has-panel', this.panelOpen);
      this.pnEl.hidden = !this.panelOpen;
      if (silent) return;
      if (!AV.isNarrow()) store.set('panelOpen', this.panelOpen);
      this.patchTop();
    }

    /** Key of the screen being looked at: the open one in focus mode, the selected one on the canvas. */
    currentKey() {
      return this.mode === 'focus' ? this.focusKey : this.canvas && this.canvas.selected;
    }

    /** Show or hide the change notes strip under the screen in focus mode; remembered. */
    setNotes(open) {
      this.notesOpen = !!open;
      store.set('notesOpen', this.notesOpen);
      if (this.focus) this.focus.renderNotes();
    }

    setPanelTab(name) {
      this.panelTab = this.panel.setTab(name);
      this.stored.tab = this.panelTab;
      this.persist();
    }

    setVersion(n) {
      const q = new URLSearchParams();
      if (n) q.set('version', n);
      if (this.query.get('viewport')) q.set('viewport', this.viewport);
      for (const keep of ['theme', 'lang']) if (this.query.get(keep)) q.set(keep, this.query.get(keep));
      const qs = q.toString();
      AV.navigate(this.path + (qs ? '?' + qs : ''));
    }

    /** 'auto' wraps the flow into rows; 'row' keeps it in one line; 'compare' puts each screen with its today/variants side by side. Remembered per artifact. */
    setLayoutMode(mode) {
      mode = mode === 'row' || mode === 'compare' ? mode : 'auto';
      if (mode === this.layoutMode && !Object.keys(this.layout || {}).length) {
        this.canvas.layout(true); // picking the mode already on is a re-arrange + fit
        if (this.mode === 'canvas') this.canvas.fit(true);
        else this.canvasShown = false;
        return;
      }
      this.saveCanvasState(); // the camera of the mode being left
      this.layoutMode = mode;
      this.stored.layout = mode;
      this.persist();
      if (Object.keys(this.layout || {}).length) {
        this.resetLayout(true);
      } else {
        this.canvas.layout(true);
        this.restoreCamera(true);
      }
      this.patchTop();
    }

    /** Key of the remembered camera: one per screen size, layout mode and "Today" filter. */
    camKey() {
      return this.viewport + ':' + this.layoutMode + (this.hideToday && this.hasToday() ? ':h' : '');
    }

    /** The camera this layout had when it was left, or a fit when the mode was never visited. */
    restoreCamera(animate) {
      if (this.mode !== 'canvas') {
        this.canvasShown = false;
        return;
      }
      const s = this.stored.cams && this.stored.cams[this.camKey()];
      if (s && !s.fit && !this.overview) {
        this.canvas.w = this.cvEl.clientWidth;
        this.canvas.hgt = this.cvEl.clientHeight;
        this.canvas.setState(s);
        if (this.canvas.anyVisible()) return;
      }
      this.canvas.fit(animate);
    }

    /** "Hide Today": the proposal alone, laid out again without gaps. Remembered per artifact. */
    setHideToday(on) {
      on = !!on;
      if (on === this.hideToday) return;
      if (this.mode === 'focus' && !this.leavePop()) return;
      this.saveCanvasState();
      this.hideToday = on;
      this.stored.hideToday = on;
      this.persist();
      if (this.mode === 'focus' && on && !this.screenByKey(this.focusKey)) this.closeFocus(true);
      this.canvas.build();
      this.canvas.layout(true);
      this.restoreCamera(false);
      this.canvas.checkVisible();
      if (this.mode === 'focus') this.focus.open(this.focusKey, false);
      this.focus.renderPins();
      this.patchTop();
      this.panel.update();
    }

    // ---- screen list -----------------------------------------------------------------------
    buildList() {
      this.listSearch = h('input', {
        class: 'in sl-search',
        type: 'search',
        placeholder: t('list.search'),
        'aria-label': t('list.search'),
        oninput: () => this.renderList(),
        onkeydown: e => {
          if (e.key === 'ArrowDown') {
            e.preventDefault();
            this.listItems()[0]?.focus();
          }
        }
      });
      this.listBody = h('div', { class: 'sl-body', role: 'listbox', 'aria-label': t('list.title') });
      this.listPop = h(
        'div',
        {
          class: 'sl',
          role: 'dialog',
          'aria-label': t('list.title'),
          hidden: true,
          onkeydown: e => this.onListKey(e)
        },
        h('div', { class: 'sl-grip', 'aria-hidden': 'true' }),
        h('h2', { class: 'pn-h' }, t('list.title')),
        this.listSearch,
        this.listBody
      );
    }

    listItems() {
      return Array.from(this.listBody.querySelectorAll('.sl-item'));
    }

    renderList() {
      const q = (this.listSearch.value || '').trim().toLowerCase();
      const all = this.screens;
      this.listSearch.hidden = all.length <= 12;
      if (all.length <= 12 && this.listSearch.value) this.listSearch.value = '';
      clear(this.listBody);
      const cur = this.mode === 'focus' ? this.focusKey : this.canvas.selected;
      let n = 0;
      all.forEach((sc, i) => {
        const tag = this.kindTag(sc);
        const title = sc.title || sc.key;
        const hay = (i + 1 + ' ' + (sc.label || '') + ' ' + title + ' ' + tag + ' ' + sc.key).toLowerCase();
        if (q && !hay.includes(q)) return;
        n++;
        this.listBody.appendChild(
          h(
            'button',
            {
              class: 'sl-item' + (sc.key === cur ? ' is-cur' : ''),
              type: 'button',
              role: 'option',
              'aria-selected': sc.key === cur ? 'true' : 'false',
              dataset: { key: sc.key },
              onclick: () => this.goToScreen(sc.key)
            },
            h('span', { class: 'fr-badge' }, sc.label || '•'),
            h('span', { class: 'sl-t' }, title),
            tag ? h('span', { class: 'fr-tag' }, tag) : null,
            this.countBadge(sc.key)
          )
        );
      });
      if (!n) this.listBody.appendChild(h('p', { class: 'hint sl-none' }, t('list.none')));
    }

    setList(open) {
      open = !!open && !!this.allScreens.length;
      if (open === !!this.listOpen) return;
      this.listOpen = open;
      this.listPop.hidden = !open;
      this.listBtn.setAttribute('aria-expanded', open ? 'true' : 'false');
      this.listBtn.classList.toggle('is-on', open);
      document.removeEventListener('pointerdown', this.closeList, true);
      if (open) {
        this.setHelp(false);
        this.listSearch.value = '';
        this.renderList();
        document.addEventListener('pointerdown', this.closeList, true);
        const items = this.listItems();
        const first = !this.listSearch.hidden
          ? this.listSearch
          : items.find(b => b.classList.contains('is-cur')) || items[0];
        if (first) first.focus({ preventScroll: true });
        const cur = this.listBody.querySelector('.is-cur');
        if (cur && cur.scrollIntoView) cur.scrollIntoView({ block: 'nearest' });
      }
    }

    onListKey(e) {
      const items = this.listItems();
      const i = items.indexOf(document.activeElement);
      let to = null;
      if (e.key === 'ArrowDown') to = items[i < 0 ? 0 : Math.min(i + 1, items.length - 1)];
      else if (e.key === 'ArrowUp') {
        if (i === 0 && !this.listSearch.hidden) to = this.listSearch;
        else to = items[Math.max(i - 1, 0)];
      } else if (e.key === 'Home' && i >= 0) to = items[0];
      else if (e.key === 'End' && i >= 0) to = items[items.length - 1];
      else if (e.key === 'Tab') {
        this.setList(false);
        return;
      } else return;
      e.preventDefault();
      if (to) to.focus({ preventScroll: false });
    }

    /** Pick a screen from the list: the canvas zooms to it and selects it; focus mode opens it. */
    goToScreen(key) {
      this.setList(false);
      this.setMenu(false);
      if (!this.screenByKey(key)) return;
      if (this.mode === 'focus') {
        this.openFocus(key);
        return;
      }
      this.canvas.select(key);
      this.canvas.focusFrame(key);
      const f = this.canvas.frames.get(key);
      if (f) f.el.focus({ preventScroll: true });
    }

    showCanvas() {
      this.mode = 'canvas';
      this.el.dataset.mode = 'canvas';
      this.fxEl.hidden = true;
      this.cvEl.hidden = false;
      if (!this.canvasShown) {
        this.canvasShown = true;
        const s = this.stored.cams
          ? this.stored.cams[this.camKey()]
          : this.stored.canvas && this.stored.canvas[this.viewport];
        if (s && !s.fit && !this.overview) {
          this.canvas.w = this.cvEl.clientWidth;
          this.canvas.hgt = this.cvEl.clientHeight;
          this.canvas.setState(s);
          if (!this.canvas.anyVisible()) this.canvas.fit(false);
        } else {
          this.canvas.fit(false);
        }
      }
      this.canvas.checkVisible();
    }

    /** `fromHistory`: the address already names this screen (Back / Forward), so it is left alone. */
    openFocus(key, fromHistory) {
      if (!this.screenByKey(key)) return;
      if (!this.leavePop(fromHistory)) return;
      // Coming from the canvas, focus mode gets its own history entry: the browser's Back returns to the canvas.
      const push = this.started && this.mode === 'canvas';
      this.mode = 'focus';
      this.focusKey = key;
      this.el.dataset.mode = 'focus';
      this.cvEl.hidden = true;
      this.fxEl.hidden = false;
      this.focus.open(key);
      this.focus.setCommentMode(this.commentMode);
      this.patchTop();
      if (!fromHistory) this.syncUrl(push);
    }

    /** The focused screen navigated by itself to another screen of the flow. */
    focusFollowed(key) {
      this.focusKey = key;
      this.focus.open(key, false);
      this.syncUrl();
    }

    /** `force`: even over a half-written comment (the screen is gone). `fromHistory`: see openFocus. */
    closeFocus(force, fromHistory) {
      if (this.mode !== 'focus') return;
      if (!this.leavePop(force)) return;
      const key = this.focusKey;
      this.showCanvas();
      this.canvas.select(key);
      this.patchTop();
      if (fromHistory) return;
      // The entry added on the way in is left the way the Back button would leave it, so Back does not
      // have to be pressed twice afterwards.
      if (history.state && history.state.avFocus) AV.back();
      else this.syncUrl();
    }

    focusStep(d) {
      const list = this.screens;
      const i = list.findIndex(s => s.key === this.focusKey);
      const next = list[i + d];
      if (next) this.openFocus(next.key);
    }

    saveCanvasState() {
      if (this.overview || this.mode !== 'canvas' || !this.canvasShown) return;
      this.stored.canvas = this.stored.canvas || {};
      const cam = Object.assign(this.canvas.getState(), { fit: this.canvas.fitted });
      this.stored.canvas[this.viewport] = cam;
      this.stored.cams = this.stored.cams || {};
      this.stored.cams[this.camKey()] = cam;
      this.persist();
    }

    onZoom(z) {
      if (this.zoomLabel) this.zoomLabel.textContent = Math.round(z * 100) + '%';
    }

    // ---- "ready" signal for screenshots -----------------------------------------------------
    frameSettled() {
      this.settledFrames++;
      if (this.overview && this.settledFrames < this.canvas.frames.size) return;
      if (this.settledFrames >= this.pendingFrames) this.markReady();
    }

    markReady() {
      if (this.ready || this.dead) return;
      this.ready = true;
      requestAnimationFrame(() =>
        requestAnimationFrame(() => {
          if (!this.dead) document.documentElement.dataset.ready = '1';
        })
      );
    }

    // ---- server writes ---------------------------------------------------------------------
    /** PATCH the artifact's metadata. Resolves to true when the server took it. */
    async patchArtifact(body, okText) {
      let d = null;
      let failed = null;
      if (body.status) this.statusSending = true; // the select keeps the choice until the server answers
      try {
        d = await api('PATCH', this.apiBase, body);
      } catch (e) {
        failed = e;
      }
      if (body.status) this.statusSending = false;
      if (failed) {
        AV.toast(AV.errText(failed), 'error');
        if (!this.dead) this.patchTop(); // back to what the server has
        return false;
      }
      if (this.dead) return true;
      this.setDetail(d);
      if (body.status) AV.toast(t('status.changed', { status: t('status.' + d.artifact.status) }));
      else if (okText) AV.toast(okText);
      return true;
    }

    /** New title from the Info tab: shown at once, then stored. */
    async renameTo(title) {
      this.detail.artifact.title = title;
      this.patchTop();
      const ok = await this.patchArtifact({ title }, t('info.titleSaved'));
      if (!ok && !this.dead) this.refresh();
    }

    /** `positions` holds every screen: once one is moved by hand, the whole arrangement is kept as it is. */
    saveLayout(positions) {
      const first = !Object.keys(this.layout || {}).length;
      this.layout = positions;
      this.layoutDirty = true;
      this.pushLayout();
      if (first) {
        this.patchTop();
        this.panel.renderInfo();
      }
    }

    async sendLayout() {
      const sent = JSON.stringify(this.layout);
      try {
        const d = await api('PATCH', this.apiBase, { layout: this.layout });
        if (JSON.stringify(this.layout) === sent) this.layoutDirty = false;
        if (this.dead) return;
        this.detail.artifact = Object.assign({}, d.artifact, { layout: this.layout });
        this.panel.renderInfo();
      } catch (e) {
        AV.toast(t('layout.notSaved') + ' ' + AV.errText(e), 'error');
      }
    }

    resetLayout(keepCamera) {
      this.layout = {};
      if (!this.readonly) {
        this.layoutDirty = true;
        this.pushLayout.flush();
      }
      this.canvas.layout(true);
      if (keepCamera) this.restoreCamera(true);
      else if (this.mode === 'canvas') this.canvas.fit(true);
      else this.canvasShown = false;
      this.patchTop();
      this.panel.renderInfo();
    }

    /** Replace the whole detail (after a write or a live-reload event), keeping camera and inputs. */
    setDetail(d) {
      if (!d || !d.artifact) return;
      this.detail = d;
      if (!this.layoutDirty) this.layout = Object.assign({}, d.artifact.layout || {});
      const sig = this.signature(d);
      if (sig !== this.sig) {
        this.sig = sig;
        this.canvas.build();
        if (this.canvas.fitted && this.mode === 'canvas') this.canvas.fit(false);
        this.canvas.checkVisible();
        if (this.mode === 'focus') {
          if (this.screenByKey(this.focusKey)) this.focus.open(this.focusKey, false);
          else this.closeFocus(true);
        }
      } else {
        this.canvas.layout();
      }
      this.focus.renderPins();
      this.patchTop();
      this.panel.update();
      this.refreshThread();
    }

    setDecisions(dec) {
      if (!dec) return;
      this.detail.decisions = dec;
      this.panel.update();
      this.patchTop();
    }

    setComments(list) {
      this.detail.comments = list || [];
      this.canvas.renderPins();
      this.focus.renderPins();
      this.panel.update();
      this.patchTop();
      this.refreshThread();
      if (this.listOpen) this.renderList();
    }

    setVersions(list) {
      this.detail.versions = list;
      this.patchTop();
      this.panel.update();
    }

    // ---- comments --------------------------------------------------------------------------
    pinAnchor(cid) {
      return this.mode === 'focus' ? this.focus.pinEl(cid) : this.canvas.pinEl(cid);
    }

    draftAnchor() {
      const d = this.mode === 'focus' ? this.focus.draft : this.canvas.draft;
      return d ? d.el : null;
    }

    clearDraft() {
      if (this.canvas.draft) this.canvas.setDraft(null);
      if (this.focus.draft) this.focus.setDraft(null);
    }

    openComposer(at) {
      if (this.readonly) return;
      if (!AV.Pop.dismiss()) return; // a half-written comment stays
      const where = this.mode === 'focus' ? this.focus : this.canvas;
      const anchor = where.setDraft({ key: at.screen, x: at.x, y: at.y, pane: at.pane });
      if (anchor) AV.buildComposer(this, at, anchor);
    }

    openThread(cid) {
      const c = this.comments.find(x => x.id === cid);
      const anchor = this.pinAnchor(cid);
      if (!c || !anchor) return;
      if (AV.Pop.isOpen() && AV.Pop.opts.cid === cid) {
        AV.Pop.dismiss();
        return;
      }
      if (!AV.Pop.dismiss()) return;
      AV.Pop.open(anchor, AV.buildThread(this, c), {
        cid,
        label: t('pin.label', { n: AV.pinNo(cid), text: '' }),
        reanchor: () => this.pinAnchor(cid),
        // A reply being written keeps the thread open, like the composer keeps a new comment.
        keepOpen: () => {
          const ta = AV.Pop.el && AV.Pop.el.querySelector('.th-form textarea');
          return !!(ta && ta.value.trim());
        }
      });
    }

    /** Rebuild an open thread after its comment changed, keeping a reply being typed. */
    refreshThread() {
      const pop = AV.Pop;
      if (!pop.isOpen() || !pop.opts.cid) return;
      const c = this.comments.find(x => x.id === pop.opts.cid);
      if (!c) {
        pop.close();
        return;
      }
      const ta = pop.el.querySelector('.th-form textarea');
      const had = ta && document.activeElement === ta;
      pop.setContent(AV.buildThread(this, c, ta ? ta.value : ''));
      if (had) {
        const again = pop.el.querySelector('.th-form textarea');
        if (again) again.focus({ preventScroll: true });
      }
    }

    jumpToComment(cid) {
      const c = this.comments.find(x => x.id === cid);
      if (!c || !this.screenByKey(c.screen)) return;
      if (!this.leavePop()) return;
      if ((c.viewport || 'desktop') !== this.viewport) this.setViewport(c.viewport || 'desktop');
      if (c.resolved && this.hideResolved) this.setHideResolved(false);
      if (AV.isNarrow()) this.setPanel(false);
      if (this.mode === 'focus') {
        if (this.focusKey !== c.screen) this.openFocus(c.screen);
        this.focus.reveal(c.x, c.y, c.pane);
        this.later(() => this.openThread(cid), 320);
      } else {
        this.canvas.reveal(c.screen, c.x * this.vp[0], c.y, 0.5);
        this.canvas.select(c.screen);
        this.later(() => this.openThread(cid), AV.reducedMotion() ? 30 : 260);
      }
    }

    // ---- live reload -----------------------------------------------------------------------
    /**
     * The event stream is a request that never ends, and headless captures (`hermes artifacts shot`) wait for
     * the network to go quiet before taking the picture. So it opens at the first sign of a person, or after
     * a few seconds when nobody touches anything (a second screen left open still reloads by itself).
     */
    armLive() {
      const events = ['pointermove', 'pointerdown', 'keydown', 'wheel', 'touchstart'];
      const start = () => {
        this.liveOff();
        if (this.dead || this.live) return;
        this.live = true;
        this.syncLive();
      };
      this.liveOff = () => {
        for (const ev of events) window.removeEventListener(ev, start, true);
      };
      for (const ev of events) window.addEventListener(ev, start, { capture: true, passive: true });
      this.onVisible = () => this.syncLive();
      document.addEventListener('visibilitychange', this.onVisible);
      this.later(start, 10000);
    }

    /**
     * Only a tab that is being looked at holds a stream. A browser allows about six connections to one
     * server, so a handful of artifact tabs each keeping theirs would leave none for the rest: pages would
     * not load and answers would not save. A tab that comes back reconnects and catches up.
     */
    syncLive() {
      if (this.dead || !this.live) return;
      if (document.hidden) {
        if (this.es) this.es.close();
        this.es = null;
      } else if (!this.es) {
        this.connect();
        this.refresh(); // catch up with anything that changed while there was no stream
      }
    }

    connect() {
      const es = new EventSource(AV.url('/api/events?id=' + encodeURIComponent(this.id)));
      this.es = es;
      // The stream reconnects by itself after the server restarts or the laptop wakes up, and nothing says
      // what changed meanwhile: every reconnection fetches the artifact again.
      let opened = false;
      es.addEventListener('open', () => {
        if (opened && !this.dead && this.es === es) this.refresh();
        opened = true;
      });
      es.addEventListener('change', ev => {
        let d = null;
        try {
          d = JSON.parse(ev.data);
        } catch (e) {
          return;
        }
        if (this.dead || !d) return;
        if (d.kind === 'delivery') {
          if (d.submission && this.panel) this.panel.showDelivery(d.submission);
          return;
        }
        if (d.kind === 'files') {
          const paths = Array.isArray(d.paths) ? d.paths : [];
          const files = new Set(paths);
          const assets = !paths.length || paths.some(p => !/\.html?$/i.test(p));
          const test = key => assets || files.has(AV.keyFile(key));
          this.canvas.reload(test);
          this.focus.reload(test);
        }
        this.refresh();
      });
    }

    // ---- keyboard --------------------------------------------------------------------------
    onKey(e) {
      if (this.dead || !this.detail || !this.el) return;
      if (e.key === 'Escape') {
        if (AV.Pop.isOpen()) {
          // Esc pressed inside the popover closes it; from anywhere else a half-written comment stays.
          if (AV.Pop.el.contains(e.target)) AV.Pop.close();
          else this.leavePop();
        } else if (this.listOpen) {
          this.setList(false);
          this.listBtn.focus({ preventScroll: true });
        } else if (this.helpOpen) this.setHelp(false);
        else if (this.top.classList.contains('is-menu-open')) this.setMenu(false);
        else if (typing(e)) e.target.blur();
        else if (this.commentMode) this.setCommentMode(false);
        else if (this.mode === 'focus') this.closeFocus();
        else return;
        e.preventDefault();
        return;
      }
      if (typing(e) || e.ctrlKey || e.metaKey || e.altKey) return;
      // Keys pressed on the popover or on the panel's own controls belong to them, not to the canvas.
      if (e.target && e.target.closest && e.target.closest('.pop, .pn, .sl')) return;
      const k = e.key;
      if (k === '?') {
        this.setHelp(!this.helpOpen);
      } else if (k === 'g' || k === 'G') {
        this.setList(!this.listOpen);
      } else if (k === 'c' || k === 'C') {
        if (!this.readonly) this.setCommentMode(!this.commentMode);
      } else if (this.mode === 'focus') {
        if (k === 'ArrowLeft') this.focusStep(-1);
        else if (k === 'ArrowRight') this.focusStep(1);
        else if (k === 'n' || k === 'N') this.setNotes(!this.notesOpen);
        else return;
      } else if (k === '0') {
        this.canvas.fit(true);
      } else if (k === '1') {
        this.canvas.zoomAt(1, this.canvas.w / 2, this.canvas.hgt / 2, true);
      } else if (k === '+' || k === '=') {
        this.canvas.zoomBy(1.25);
      } else if (k === '-' || k === '_') {
        this.canvas.zoomBy(1 / 1.25);
      } else if (k === 'ArrowLeft' || k === 'ArrowRight') {
        const list = this.screens;
        if (!list.length) return;
        const i = list.findIndex(s => s.key === this.canvas.selected);
        const next = list[i < 0 ? 0 : AV.clamp(i + (k === 'ArrowRight' ? 1 : -1), 0, list.length - 1)];
        this.canvas.select(next.key);
        const f = this.canvas.frames.get(next.key);
        if (f) f.el.focus({ preventScroll: true });
      } else if (k === 'Enter' && this.canvas.selected && (e.target === document.body || e.target === this.cvEl)) {
        this.openFocus(this.canvas.selected);
      } else {
        return;
      }
      e.preventDefault();
    }
  }

  AV.ArtifactView = ArtifactView;
})();
