/* Artifacts viewer — gallery: every artifact grouped by date (newest first), with live scaled covers. */
(function () {
  'use strict';

  const AV = window.AV;
  const { h, clear, icon, api, t } = Object.assign({ t: window.t }, AV);
  // A cover renders the first screen at this size and scales it to the card: 1280 keeps desktop layouts and
  // reads a little better than 1440 at card width (same 16:10 shape).
  const COVER_W = 1280;
  const COVER_H = 800;
  const G = window.AVGroups;

  // What was typed, picked and scrolled is kept for the tab, so coming back from an artifact finds it as it was.
  const STATE = 'artifacts:gallery';
  function savedState() {
    try {
      return JSON.parse(sessionStorage.getItem(STATE)) || {};
    } catch (e) {
      return {};
    }
  }

  /** What decides which cards exist and what their covers load (their order and texts are left out). */
  function shape(data) {
    return JSON.stringify([
      (data.artifacts || [])
        .map(a => [a.id, a.project, a.cover || '', !!a.missing, G.bucket(a.updated || a.created)])
        .sort(),
      data.templates || []
    ]);
  }

  class Gallery {
    constructor(root) {
      this.root = root;
      this.data = null;
      const saved = savedState();
      this.query = AV.fold(saved.q).trim();
      this.status = AV.STATUSES.includes(saved.status) ? saved.status : 'all';
      this.project = typeof saved.project === 'string' && saved.project ? saved.project : 'all';
      this.range = G.RANGES.includes(saved.range) ? saved.range : 'all';
      this.onlyPending = saved.pending === true;
      this.restoreTop = saved.top > 0 ? saved.top : 0;
      this.cards = [];
      this.io = null;
      this.ro = null;
      this.onFocus = () => this.load(true);
      window.addEventListener('focus', this.onFocus);
      document.title = t('app.title');
      this.shell();
      this.search.value = typeof saved.q === 'string' ? saved.q : '';
      this.remember = AV.debounce(() => this.saveState(), 150);
      this.scroller.addEventListener('scroll', this.remember, { passive: true });
      this.load(false);
    }

    saveState() {
      // Until the first render has put the scroll back, the place to return to is still the saved one.
      const top = this.restoreTop != null ? this.restoreTop : this.scroller.scrollTop;
      try {
        sessionStorage.setItem(
          STATE,
          JSON.stringify({
            q: this.search.value,
            status: this.status,
            project: this.project,
            range: this.range,
            pending: this.onlyPending,
            top
          })
        );
      } catch (e) {
        /* private mode: the gallery just starts from the top */
      }
    }

    destroy() {
      this.remember.cancel();
      this.saveState();
      window.removeEventListener('focus', this.onFocus);
      if (this.io) this.io.disconnect();
      if (this.ro) this.ro.disconnect();
      clear(this.root);
    }

    shell() {
      this.search = h('input', {
        type: 'search',
        class: 'gl-search-in',
        placeholder: t('gallery.search'),
        'aria-label': t('gallery.search'),
        autocomplete: 'off',
        spellcheck: 'false',
        oninput: () => {
          this.query = AV.fold(this.search.value).trim();
          this.applyFilter();
          this.remember();
        }
      });
      this.rescanBtn = h(
        'button',
        { class: 'btn', type: 'button', title: t('gallery.rescanTitle'), onclick: () => this.rescan() },
        icon('refresh'),
        h('span', null, t('gallery.rescan'))
      );
      this.filters = h('div', { class: 'gl-filters', role: 'group', 'aria-label': t('gallery.filter') });
      this.main = h('main', { class: 'gl-main' });
      this.scroller = h(
        'div',
        { class: 'gl' },
        h(
          'header',
          { class: 'gl-top' },
          h('h1', { class: 'gl-title' }, t('app.title')),
          h('label', { class: 'gl-search' }, icon('search'), this.search),
          this.rescanBtn
        ),
        this.filters,
        this.main
      );
      clear(this.root).appendChild(this.scroller);
      this.main.appendChild(this.skeleton());
    }

    skeleton() {
      const grid = h('div', { class: 'gl-grid', 'aria-hidden': 'true' });
      for (let i = 0; i < 3; i++) {
        grid.appendChild(
          h(
            'div',
            { class: 'gc is-skeleton' },
            h('div', { class: 'gc-cover' }),
            h('div', { class: 'gc-body' }, h('div', { class: 'sk-line' }), h('div', { class: 'sk-line is-short' }))
          )
        );
      }
      return h('section', { class: 'gl-group' }, grid);
    }

    async load(silent) {
      try {
        const data = await api('GET', '/api/artifacts');
        // A background refresh must not rebuild (and reload every cover) when nothing changed.
        const sig = JSON.stringify(data);
        if (silent && sig === this.sig) return;
        this.sig = sig;
        // Same artifacts with the same covers (a comment, an answer, a new status): keep the cards.
        const same = silent && this.data && this.groups && shape(data) === shape(this.data);
        this.data = data;
        if (same) this.patch();
        else this.render();
      } catch (e) {
        if (silent && this.data) return;
        clear(this.main).appendChild(
          h(
            'div',
            { class: 'empty' },
            h('h2', null, t('gallery.loadError')),
            h('p', null, AV.errText(e)),
            h('button', { class: 'btn', type: 'button', onclick: () => this.load(false) }, t('retry'))
          )
        );
      }
    }

    async rescan() {
      this.rescanBtn.disabled = true;
      this.rescanBtn.classList.add('is-busy');
      try {
        const data = await api('POST', '/api/rescan', {});
        const before = this.data ? this.data.artifacts.length : 0;
        this.data = data;
        this.sig = JSON.stringify(data);
        this.render();
        const added = data.artifacts.length - before;
        AV.toast(added > 0 ? t('gallery.rescanFound', { n: added }) : t('gallery.rescanNone'));
      } catch (e) {
        AV.toast(AV.errText(e), 'error');
      } finally {
        this.rescanBtn.disabled = false;
        this.rescanBtn.classList.remove('is-busy');
      }
    }

    render() {
      const arts = this.data.artifacts || [];
      const templates = this.data.templates || [];
      if (this.io) this.io.disconnect();
      if (this.ro) this.ro.disconnect();
      this.cards = [];
      clear(this.main);
      this.renderFilters(arts);

      if (!arts.length && !templates.length) {
        this.main.appendChild(this.emptyState());
        return;
      }

      // The page scrolls inside .gl, so that is the root: a margin around the window alone would not reach
      // the cards below the fold, and their covers would only start loading once they were already in view.
      this.io = new IntersectionObserver(
        entries => {
          for (const en of entries) {
            if (!en.isIntersecting) continue;
            this.io.unobserve(en.target);
            this.loadCover(en.target);
          }
        },
        { root: this.scroller, rootMargin: '500px 0px' }
      );
      this.ro = new ResizeObserver(entries => {
        for (const en of entries) en.target.style.setProperty('--s', en.contentRect.width / COVER_W);
      });

      const sorted = arts.slice().sort(G.newestFirst);
      const order = [];
      for (const a of sorted) {
        const k = G.bucket(a.updated || a.created);
        if (!order.includes(k)) order.push(k);
      }
      this.groups = [];
      for (const k of order) {
        const grid = h('div', { class: 'gl-grid' });
        const count = h('span', { class: 'gl-count' });
        const group = h(
          'section',
          { class: 'gl-group' },
          h('h2', { class: 'gl-project' }, this.bucketLabel(k), count),
          grid
        );
        const g = { el: group, grid, key: k, count, cards: [] };
        for (const a of sorted) {
          if (G.bucket(a.updated || a.created) !== k) continue;
          const card = this.card(a);
          grid.appendChild(card.el);
          this.cards.push(card);
          g.cards.push(card);
        }
        this.groups.push(g);
        this.main.appendChild(group);
      }

      this.noMatch = h(
        'div',
        { class: 'empty', hidden: true },
        h('h2', null, t('gallery.noMatch')),
        h(
          'button',
          {
            class: 'btn',
            type: 'button',
            onclick: () => {
              this.search.value = '';
              this.query = '';
              this.status = 'all';
              this.project = 'all';
              this.range = 'all';
              this.onlyPending = false;
              this.renderFilters(this.data.artifacts || []);
              this.applyFilter();
              this.remember();
            }
          },
          t('gallery.clearFilter')
        )
      );
      this.main.appendChild(this.noMatch);

      if (templates.length) {
        this.main.appendChild(
          h(
            'section',
            { class: 'gl-group gl-templates' },
            h(
              'h2',
              { class: 'gl-project' },
              t('gallery.templates'),
              h('span', { class: 'gl-count' }, templates.length)
            ),
            h('p', { class: 'gl-note' }, t('gallery.templatesNote')),
            h(
              'ul',
              { class: 'tpl-list' },
              templates.map(tp =>
                h(
                  'li',
                  null,
                  h(
                    'a',
                    { class: 'tpl', href: '/t/' + encodeURIComponent(tp.project), 'data-link': '' },
                    icon('layers', 18),
                    h('span', { class: 'tpl-title' }, tp.title || tp.project),
                    h('span', { class: 'tpl-meta' }, t('n.screens', { n: tp.screens || 0 })),
                    icon('right', 14)
                  )
                )
              )
            )
          )
        );
      }
      this.applyFilter();
      if (this.restoreTop != null) {
        this.scroller.scrollTop = this.restoreTop;
        this.restoreTop = null;
      }
    }

    /**
     * Refresh the cards in place: new texts, and the order the server gives now. The live covers stay as
     * they are (rebuilding the grid would load every one of them again each time the tab gets the focus).
     */
    patch() {
      const arts = this.data.artifacts || [];
      const byId = new Map(this.cards.map(c => [c.a.id, c]));
      for (const a of arts) {
        const c = byId.get(a.id);
        const body = this.cardBody(a);
        c.body.replaceWith(body);
        c.body = body;
        c.a = a;
      }
      const sorted = arts.slice().sort(G.newestFirst);
      for (const g of this.groups) {
        g.cards = [];
        let next = g.grid.firstElementChild;
        for (const a of sorted) {
          if (G.bucket(a.updated || a.created) !== g.key) continue;
          const c = byId.get(a.id);
          g.cards.push(c);
          const el = c.el;
          if (el === next) next = next.nextElementSibling;
          else if (g.grid.moveBefore)
            g.grid.moveBefore(el, next); // moves a live cover without reloading it
          else g.grid.insertBefore(el, next);
        }
      }
      this.renderFilters(arts);
      this.applyFilter();
    }

    bucketLabel(k) {
      if (k === 'today' || k === 'yesterday' || k === 'week' || k === 'none') return t('gallery.' + k);
      const [y, m] = k.split('-').map(Number);
      const opt = { month: 'long' };
      if (y !== new Date().getFullYear()) opt.year = 'numeric';
      try {
        const txt = new Intl.DateTimeFormat(window.I18N_LANG, opt).format(new Date(y, m - 1, 1));
        return txt.charAt(0).toUpperCase() + txt.slice(1);
      } catch (e) {
        return k;
      }
    }

    /** One quiet row: status chips, "waiting for me", then the project and date pickers. */
    renderFilters(arts) {
      clear(this.filters);
      if (!arts.length) return;
      const again = () => {
        this.renderFilters(arts);
        this.applyFilter();
        this.remember();
      };
      const counts = { all: arts.length };
      for (const a of arts) counts[a.status] = (counts[a.status] || 0) + 1;
      if (!counts[this.status]) this.status = 'all'; // a remembered filter nothing matches any more
      for (const s of ['all'].concat(AV.STATUSES)) {
        if (s !== 'all' && !counts[s]) continue;
        this.filters.appendChild(
          h(
            'button',
            {
              class: 'fchip' + (this.status === s ? ' is-on' : ''),
              type: 'button',
              'aria-pressed': this.status === s ? 'true' : 'false',
              onclick: () => {
                this.status = s;
                again();
              }
            },
            s === 'all' ? t('gallery.all') : t('status.' + s),
            h('span', { class: 'fchip-n' }, counts[s])
          )
        );
      }

      const waiting = arts.filter(a => G.pending(a) > 0).length;
      if (!waiting) this.onlyPending = false;
      if (waiting) {
        this.filters.appendChild(
          h(
            'button',
            {
              class: 'fchip is-pending' + (this.onlyPending ? ' is-on' : ''),
              type: 'button',
              'aria-pressed': this.onlyPending ? 'true' : 'false',
              title: t('gallery.pendingTitle'),
              onclick: () => {
                this.onlyPending = !this.onlyPending;
                again();
              }
            },
            icon('list', 14),
            t('gallery.pending'),
            h('span', { class: 'fchip-n' }, waiting)
          )
        );
      }

      const projects = Array.from(new Set(arts.map(a => a.project || ''))).sort();
      if (this.project !== 'all' && !projects.includes(this.project)) this.project = 'all';
      const pick = (label, value, options, onchange) => {
        const sel = h(
          'select',
          { 'aria-label': label, onchange: () => onchange(sel.value) },
          options.map(([v, text]) => h('option', { value: v }, text))
        );
        sel.value = value;
        return h('label', { class: 'fsel' + (value !== 'all' ? ' is-on' : '') }, sel);
      };
      const right = h('div', { class: 'gl-pickers' });
      if (projects.length > 1) {
        right.appendChild(
          pick(
            t('gallery.project'),
            this.project,
            [['all', t('gallery.allProjects')]].concat(projects.map(p => [p, p || t('gallery.noProject')])),
            v => {
              this.project = v;
              again();
            }
          )
        );
      }
      right.appendChild(
        pick(
          t('gallery.date'),
          this.range,
          G.RANGES.map(r => [r, t('gallery.range.' + r)]),
          v => {
            this.range = v;
            again();
          }
        )
      );
      this.filters.appendChild(right);
    }

    applyFilter() {
      if (!this.groups) return;
      let shown = 0;
      for (const g of this.groups) {
        let n = 0;
        for (const c of g.cards) {
          const a = c.a;
          const hay = AV.fold([a.title, a.project, a.id].filter(Boolean).join(' '));
          const ok =
            (this.status === 'all' || a.status === this.status) &&
            (this.project === 'all' || (a.project || '') === this.project) &&
            (!this.onlyPending || G.pending(a) > 0) &&
            G.inRange(a.updated || a.created, this.range) &&
            (!this.query || hay.includes(this.query));
          c.el.hidden = !ok;
          if (ok) n++;
        }
        shown += n;
        g.count.textContent = n;
        g.el.hidden = !n;
      }
      if (this.noMatch) this.noMatch.hidden = shown > 0 || !this.cards.length;
    }

    card(a) {
      const cover = h('div', { class: 'gc-cover' });
      if (a.missing) {
        cover.classList.add('is-missing');
        cover.appendChild(h('span', { class: 'gc-ph' }, icon('folder', 20), t('gallery.missing')));
      } else if (a.cover) {
        // Until the live cover is in, a quiet sketch of a page stands in for it.
        cover.dataset.src = a.cover;
        cover.classList.add('is-waiting');
        cover.appendChild(
          h(
            'span',
            { class: 'gc-sk', role: 'img', 'aria-label': t('gallery.coverLoading') },
            h('i', { class: 'gc-sk-bar' }),
            h('i', { class: 'gc-sk-side' }),
            h('i', { class: 'gc-sk-l1' }),
            h('i', { class: 'gc-sk-l2' }),
            h('i', { class: 'gc-sk-l3' }),
            h('i', { class: 'gc-sk-box' })
          )
        );
      } else {
        cover.appendChild(h('span', { class: 'gc-ph' }, t('gallery.noScreens')));
      }

      const body = this.cardBody(a);
      const el = a.missing
        ? h('div', { class: 'gc is-missing', title: a.path || '' }, cover, body)
        : h('a', { class: 'gc', href: '/a/' + encodeURIComponent(a.id), 'data-link': '' }, cover, body);
      if (!a.missing) {
        this.ro.observe(cover);
        if (a.cover) this.io.observe(cover);
      }
      return { el, a, body };
    }

    /** The text half of a card: title, status, date and counts. */
    cardBody(a) {
      const dec = a.decisions || { total: 0, answered: 0 };
      const com = a.comments || { total: 0, open: 0 };
      const counts = h(
        'div',
        { class: 'gc-counts' },
        h('span', { class: 'cnt', title: t('n.screens', { n: a.screens || 0 }) }, icon('screens', 14), a.screens || 0),
        dec.total
          ? h(
              'span',
              {
                class: 'cnt' + (dec.answered >= dec.total ? ' is-done' : ''),
                title: t('n.decisions', { a: dec.answered, n: dec.total })
              },
              icon('list', 14),
              dec.answered + '/' + dec.total
            )
          : null,
        com.open
          ? h(
              'span',
              { class: 'cnt is-open', title: t('n.openComments', { n: com.open }) },
              icon('comment', 14),
              com.open
            )
          : null,
        a.kanban
          ? h(
              'span',
              { class: 'cnt cnt-card', title: t('info.card') + ' ' + a.kanban.board },
              icon('card', 14),
              a.kanban.task_id
            )
          : null
      );

      return h(
        'div',
        { class: 'gc-body' },
        h('div', { class: 'gc-title', title: a.title || a.id }, a.title || a.id),
        h(
          'div',
          { class: 'gc-meta' },
          AV.statusChip(a.status),
          a.project ? h('span', { class: 'gc-proj' }, a.project) : null,
          h(
            'span',
            { class: 'gc-date' },
            AV.fmtDate(a.updated || a.created, ['today', 'yesterday'].includes(G.bucket(a.updated || a.created)))
          )
        ),
        counts
      );
    }

    loadCover(cover) {
      const frame = AV.Frames.create({
        class: 'gc-frame',
        tabindex: '-1',
        'aria-hidden': 'true',
        scrolling: 'no',
        width: COVER_W,
        height: COVER_H
      });
      const done = () => {
        cover.classList.remove('is-waiting');
        cover.classList.add('is-loaded');
      };
      frame.addEventListener('load', done);
      frame.addEventListener('error', done);
      frame.setAttribute('src', cover.dataset.src);
      cover.appendChild(frame);
    }

    emptyState() {
      const cmd = 'hermes artifacts add <folder>';
      return h(
        'div',
        { class: 'empty is-first' },
        h('h2', null, t('gallery.emptyTitle')),
        h('p', null, t('gallery.emptyBody')),
        h(
          'div',
          { class: 'cmd' },
          h('code', null, cmd),
          h(
            'button',
            {
              class: 'ibtn',
              type: 'button',
              'aria-label': t('copy'),
              title: t('copy'),
              onclick: () => AV.copyText(cmd)
            },
            icon('copy')
          )
        ),
        h('p', { class: 'empty-note' }, t('gallery.emptyScan'), ' ', h('code', null, 'hermes artifacts scan <root>'))
      );
    }
  }

  AV.Gallery = Gallery;
})();
