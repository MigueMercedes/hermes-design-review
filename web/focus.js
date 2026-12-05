/* Artifacts viewer — focus mode: one screen at real size, interactive, with prev/next along the flow. */
(function () {
  'use strict';

  const AV = window.AV;
  const { h, clear, icon, clamp } = AV;
  const t = window.t;

  class Focus {
    constructor(view, el) {
      this.view = view;
      this.el = el;
      this.key = null;
      this.srcKey = null;
      this.scale = 1;
      this.devH = 0;
      this.draft = null;
      this.pending = null;
      this.sv = { x: 0, y: 0, w: 0, h: 0, vw: 0, vh: 0 }; // the screen's scroll, as its probe last reported it
      this.offsets = []; // per pin (in this.pins order): { off, clip } from the probe

      this.badge = h('span', { class: 'fr-badge' });
      this.title = h('span', { class: 'fx-title' });
      this.tag = h('span', { class: 'fr-tag', hidden: true });
      this.cnt = h('span', { class: 'fr-cnt', hidden: true });
      this.pos = h('span', { class: 'fx-pos' });
      this.stepLine = h('span', { class: 'fx-step', hidden: true });
      this.prevBtn = h(
        'button',
        {
          class: 'ibtn',
          type: 'button',
          'aria-label': t('focus.prev'),
          title: t('focus.prev') + ' (←)',
          onclick: () => view.focusStep(-1)
        },
        icon('left')
      );
      this.nextBtn = h(
        'button',
        {
          class: 'ibtn',
          type: 'button',
          'aria-label': t('focus.next'),
          title: t('focus.next') + ' (→)',
          onclick: () => view.focusStep(1)
        },
        icon('right')
      );
      const closeBtn = h(
        'button',
        {
          class: 'btn is-quiet fx-close',
          type: 'button',
          title: t('focus.close') + ' (Esc)',
          onclick: () => view.closeFocus()
        },
        icon('grid'),
        h('span', null, t('focus.close'))
      );
      const bar = h(
        'div',
        { class: 'fx-bar' },
        this.prevBtn,
        h('div', { class: 'fx-name' }, this.badge, this.title, this.tag, this.cnt, this.pos, this.stepLine),
        this.nextBtn,
        h('span', { class: 'sp' }),
        closeBtn
      );

      this.iframe = AV.Frames.create({ class: 'fx-frame', title: t('focus.frameTitle') }, msg => this.onProbe(msg));
      this.scaleEl = h('div', { class: 'fx-scale' }, this.iframe);
      this.pins = h('div', { class: 'fx-pins' });
      this.catcher = h('div', { class: 'fx-catch', hidden: true });
      this.thumb = h('i', { class: 'fx-thumb' });
      this.track = h('div', { class: 'fx-track', 'aria-hidden': 'true' }, this.thumb);
      this.device = h('div', { class: 'fx-device' }, this.scaleEl, this.pins, this.catcher, this.track);
      this.stage = h('div', { class: 'fx-stage' }, this.device);
      // Change notes of the screen: a strip under the frame, in the flow (never over the iframe).
      this.ntCount = h('span', { class: 'fx-ntn' });
      this.ntBtn = h(
        'button',
        {
          class: 'fx-ntbtn',
          type: 'button',
          title: t('notes.toggle') + ' (N)',
          'aria-expanded': 'false',
          onclick: () => view.setNotes(!view.notesOpen)
        },
        h('span', { class: 'fx-ntcar', 'aria-hidden': 'true' }, '▾'),
        h('b', null, t('notes.title')),
        this.ntCount
      );
      this.ntBody = h('div', { class: 'fx-ntbody' });
      this.notes = h(
        'section',
        { class: 'fx-notes', 'aria-label': t('notes.title'), hidden: true },
        this.ntBtn,
        this.ntBody
      );
      el.appendChild(bar);
      el.appendChild(this.stage);
      el.appendChild(this.notes);

      this.onScroll = this.onScroll.bind(this);
      this.iframe.addEventListener('load', () => this.onLoad());
      this.bindCatcher();
      this.ro = new ResizeObserver(() => this.update());
      this.ro.observe(this.stage);
    }

    destroy() {
      this.ro.disconnect();
    }

    win() {
      try {
        return this.iframe.contentWindow;
      } catch (e) {
        return null;
      }
    }

    /** What the screen's probe does for focus mode: highlight, steps, and links to screens handed back. */
    configure() {
      const steps = this.stepsShown();
      AV.Frames.config(this.iframe, {
        highlight: this.view.highlight,
        steps,
        next: steps,
        nav: true,
        keys: true,
        known: AV.knownPaths(this.view)
      });
    }

    /** Show a screen. `navigate: false` only syncs the bar (the iframe already went there by itself). */
    open(key, navigate) {
      const s = this.view.screenByKey(key);
      if (!s) return;
      this.key = key;
      const list = this.view.screens;
      const i = list.indexOf(s);
      clear(this.badge).textContent = s.label || '•';
      this.title.textContent = s.title || s.key;
      const tag = s.kind === 'variant' ? t('kind.variant') : s.kind === 'reference' ? t('kind.reference') : '';
      this.tag.hidden = !tag;
      this.tag.textContent = tag;
      this.pos.textContent = i + 1 + ' / ' + list.length;
      this.renderStep(s, list);
      this.prevBtn.disabled = i <= 0;
      this.nextBtn.disabled = i >= list.length - 1;
      this.configure();
      if (navigate !== false && this.srcKey !== key) {
        this.device.classList.remove('is-loaded');
        this.sv = { x: 0, y: 0, w: 0, h: 0, vw: 0, vh: 0 };
        this.offsets = [];
        const w = this.srcKey ? this.win() : null;
        this.srcKey = key;
        // A new document: no probe until it says `ready` (an SVG or a page the server cannot inject into never does).
        this.iframe._probe = false;
        // location.replace keeps the screen out of the browser history (Back leaves the viewer, as expected).
        try {
          if (w) w.location.replace(s.url);
          else this.iframe.setAttribute('src', s.url);
        } catch (e) {
          this.iframe.setAttribute('src', s.url);
        }
      } else {
        this.srcKey = key;
      }
      this.draft = null;
      this.renderNotes();
      this.update();
      this.renderPins();
    }

    renderNotes() {
      const s = this.view.screenByKey(this.key);
      const notes = (s && s.notes) || [];
      this.notes.hidden = !notes.length;
      const open = this.view.notesOpen;
      this.notes.classList.toggle('is-open', open);
      this.ntBtn.setAttribute('aria-expanded', open ? 'true' : 'false');
      this.ntCount.textContent = notes.length ? String(notes.length) : '';
      clear(this.ntBody);
      if (notes.length && open) this.ntBody.appendChild(AV.notesList(notes));
    }

    /** "Step 2/7 · comes from «New combo»": what the viewer knows from data-next, with a way back. */
    renderStep(s, list) {
      clear(this.stepLine);
      const steps = list.filter(x => x.kind === 'step');
      const prev = s.prev_to ? this.view.screenByKey(s.prev_to) : null;
      const parts = [];
      if (!this.view.hasSteps()) {
        this.stepLine.hidden = true;
        return;
      }
      if (s.kind === 'step' && steps.length > 1 && steps.includes(s)) {
        parts.push(h('b', null, t('step.n', { n: steps.indexOf(s) + 1, total: steps.length })));
      }
      if (prev) {
        if (parts.length) parts.push(' · ');
        const label = s.prev_label || prev.title || prev.key;
        parts.push(
          h(
            'button',
            {
              class: 'fx-from',
              type: 'button',
              title: t('step.fromTitle'),
              onclick: () => this.view.openFocus(prev.key)
            },
            t('step.from', { label })
          )
        );
      }
      parts.forEach(x => this.stepLine.appendChild(typeof x === 'string' ? document.createTextNode(x) : x));
      this.stepLine.hidden = !parts.length;
    }

    /** The frame finished loading (the DOM event, which a sandboxed frame still sends). */
    onLoad() {
      this.device.classList.add('is-loaded');
      if (this.view.mode === 'focus') this.view.markReady();
      this.flushPending(); // the probe's `load` may have come first: the order between the two is not guaranteed
    }

    /** A jump to a pin that waited for the screen: done once the frame has loaded and its probe answered. */
    flushPending() {
      if (!this.pending || !this.device.classList.contains('is-loaded') || !this.iframe._probe) return;
      const p = this.pending;
      this.pending = null;
      this.reveal(p.x, p.y, p.pane);
    }

    /** A message from the screen's probe (already checked by AV.Frames). */
    onProbe(msg) {
      switch (msg.type) {
        case 'ready': {
          // The screen may have navigated by itself (a link to a page that is not a screen, a script, a form): follow it.
          const where = this.view.resolveUrl(msg.href);
          if (where.key && where.key !== this.key) {
            this.srcKey = where.key;
            this.view.focusFollowed(where.key);
          } else if (where.index && !where.key) {
            this.view.closeFocus(true); // the screen already left for the mockup's index
          }
          this.flushPending();
          break;
        }
        case 'load':
          this.flushPending();
          break;
        case 'scroll':
          this.sv = msg;
          this.offsets = msg.offsets;
          this.onScroll();
          break;
        case 'pointer':
          // A click on the screen is a click outside the comment popover, which the parent page never hears of.
          AV.Pop.dismiss();
          break;
        case 'key':
          // The viewer's own shortcuts keep working after a click inside the screen moved the keyboard there.
          this.view.onKey({
            key: msg.key,
            target: document.body,
            ctrlKey: false,
            metaKey: false,
            altKey: false,
            shiftKey: false,
            preventDefault() {},
            stopPropagation() {}
          });
          break;
        case 'link': {
          const where = this.view.resolveUrl(msg.href);
          if (msg.next) {
            // With "Show steps" on, the ringed element leads to the next screen of the flow.
            if (where.key && this.stepsShown()) this.view.openFocus(where.key);
          } else if (where.key) {
            this.view.openFocus(where.key);
          } else if (where.index) {
            this.view.closeFocus(); // the mockup's own index is the canvas here
          } else if (where.external) {
            window.open(msg.href, '_blank', 'noopener');
          }
          break;
        }
        default:
          break;
      }
    }

    onScroll() {
      this.placePins();
      const sv = this.sv;
      let show = false;
      const total = sv.h;
      const vis = sv.vh;
      if (vis && total > vis + 1) {
        show = true;
        const trackH = this.track.clientHeight;
        const th = Math.max((vis / total) * trackH, 24);
        this.thumb.style.height = th + 'px';
        this.thumb.style.transform = 'translateY(' + clamp(sv.y / (total - vis), 0, 1) * (trackH - th) + 'px)';
      }
      this.track.hidden = !show;
      AV.Pop.reposition();
    }

    /** Size the device: desktop fills the height, mobile keeps its shape; both shrink to fit narrow windows. */
    update() {
      if (this.el.hidden) return;
      const [W, H] = this.view.vp;
      const sw = this.stage.clientWidth;
      const sh = this.stage.clientHeight;
      if (!sw || !sh) return;
      const narrow = AV.isNarrow();
      const pad = narrow ? 0 : 24;
      const aw = Math.max(sw - pad * 2, 120);
      const ah = Math.max(sh - pad * 2, 120);
      let s;
      let hh;
      if (this.view.viewport === 'mobile' && !narrow) {
        s = Math.min(1, aw / W, ah / H);
        hh = H;
      } else {
        s = Math.min(1, aw / W);
        hh = Math.max(ah / s, 200);
      }
      this.scale = s;
      this.devH = hh;
      this.device.classList.toggle('is-flush', narrow);
      this.device.style.width = Math.round(W * s) + 'px';
      this.device.style.height = Math.round(hh * s) + 'px';
      this.scaleEl.style.width = W + 'px';
      this.scaleEl.style.height = hh + 'px';
      this.scaleEl.style.transform = s === 1 ? 'none' : 'scale(' + s + ')';
      this.onScroll();
    }

    // ---- pins ------------------------------------------------------------------------------
    renderPins() {
      const n = this.key ? this.view.openCount(this.key) : 0;
      this.cnt.hidden = !n;
      this.cnt.textContent = n || '';
      this.cnt.title = this.cnt.ariaLabel = n ? t('count.title', { n }) : '';
      clear(this.pins);
      if (!this.key) return;
      for (const c of this.view.commentsFor(this.key)) {
        const pin = AV.makePin(this.view, c);
        pin._c = c;
        this.pins.appendChild(pin);
      }
      if (this.draft && this.draft.key === this.key) {
        const d = h('span', { class: 'pin is-draft', 'aria-hidden': 'true' }, '+');
        d._c = this.draft;
        this.pins.appendChild(d);
        this.draft.el = d;
      }
      // The probe works out, at every scroll, how far each pin's point moved (page and inner panes).
      const W = this.view.vp[0];
      this.offsets = [];
      AV.Frames.pins(
        this.iframe,
        Array.from(this.pins.children, pin => ({
          x: pin._c.x * W,
          y: pin._c.y,
          pane: typeof pin._c.pane === 'boolean' ? pin._c.pane : null
        }))
      );
      this.placePins();
    }

    /**
     * A pin's y is measured on the page with nothing scrolled. To draw it, subtract the page scroll and the
     * scroll of any inner pane the point lies in; `clip` is that pane's box (the pin hides outside it). The
     * probe reports both for the i-th pin; until it has, only the page scroll is known.
     */
    offsetAt(i) {
      const o = this.offsets.length === this.pins.children.length ? this.offsets[i] : null;
      return o ? { off: o.off, clip: o.clip || null } : { off: this.sv.y || 0, clip: null };
    }

    /** Scroll the pane under a point of the screen's viewport (CSS px), or the page. */
    scrollBy(vx, vy, dx, dy) {
      AV.Frames.send(this.iframe, 'scrollBy', { x: vx, y: vy, dx, dy });
    }

    placePins() {
      const W = this.view.vp[0];
      const maxY = this.devH * this.scale;
      let i = 0;
      for (const pin of this.pins.children) {
        const c = pin._c;
        const at = this.offsetAt(i++);
        const vy = c.y - at.off;
        const top = vy * this.scale;
        pin.style.left = c.x * W * this.scale + 'px';
        pin.style.top = top + 'px';
        pin.hidden = top < -4 || top > maxY + 4 || !!(at.clip && (vy < at.clip.top - 2 || vy > at.clip.bottom + 2));
      }
    }

    pinEl(cid) {
      return this.pins.querySelector('.pin[data-cid="' + cid + '"]');
    }

    setDraft(draft) {
      this.draft = draft;
      this.renderPins();
      return draft ? draft.el : null;
    }

    /** Scroll the screen (or the inner pane that holds it) so a pin's point is in view. */
    reveal(x, y, inPane) {
      if (!this.device.classList.contains('is-loaded') || !this.iframe._probe) {
        this.pending = { x, y, pane: inPane };
        return;
      }
      // The probe picks the pane (or the page) and scrolls it; its next scroll report moves the pins.
      AV.Frames.send(this.iframe, 'reveal', {
        x: x * this.view.vp[0],
        y,
        pane: typeof inPane === 'boolean' ? inPane : null
      });
    }

    setCommentMode(on) {
      this.catcher.hidden = !on;
    }

    applyHighlight() {
      this.configure();
    }

    /** The next-step ring is only for a screen that names its next step; never on a phone. */
    stepsShown() {
      return this.view.mode === 'focus' && this.view.stepsOn() && !AV.isNarrow();
    }

    applySteps() {
      this.applyHighlight();
    }

    reload(test) {
      if (!this.srcKey || !test(this.srcKey)) return;
      // The screen shown now, not the `src` attribute: that is still the first screen opened in focus mode.
      const s = this.view.screenByKey(this.srcKey);
      AV.reloadIframe(this.iframe, s ? s.url : null);
    }

    /** In comment mode a transparent layer takes the clicks; wheel and touch drags still scroll the screen. */
    bindCatcher() {
      const c = this.catcher;
      let down = null;
      c.addEventListener(
        'wheel',
        e => {
          e.preventDefault();
          const r = this.device.getBoundingClientRect();
          this.scrollBy(
            (e.clientX - r.left) / this.scale,
            (e.clientY - r.top) / this.scale,
            e.deltaX / this.scale,
            e.deltaY / this.scale
          );
        },
        { passive: false }
      );
      c.addEventListener('pointerdown', e => {
        if (e.pointerType === 'mouse' && e.button !== 0) return;
        down = {
          id: e.pointerId,
          x: e.clientX,
          y: e.clientY,
          ly: e.clientY,
          moved: false,
          touch: e.pointerType !== 'mouse'
        };
        try {
          c.setPointerCapture(e.pointerId);
        } catch (err) {
          /* synthetic event */
        }
      });
      c.addEventListener('pointermove', e => {
        if (!down || e.pointerId !== down.id) return;
        if (!down.moved && Math.hypot(e.clientX - down.x, e.clientY - down.y) > 6) down.moved = true;
        if (down.moved && down.touch) {
          const r = this.device.getBoundingClientRect();
          this.scrollBy(
            (down.x - r.left) / this.scale,
            (down.y - r.top) / this.scale,
            0,
            (down.ly - e.clientY) / this.scale
          );
          down.ly = e.clientY;
        }
      });
      c.addEventListener('pointerup', e => {
        if (!down || e.pointerId !== down.id) return;
        const d = down;
        down = null;
        if (d.moved || this.view.readonly) return;
        const r = this.device.getBoundingClientRect();
        const W = this.view.vp[0];
        const vx = (e.clientX - r.left) / this.scale;
        const vy = (e.clientY - r.top) / this.scale;
        // Stored as "where it would be with nothing scrolled": page scroll plus the pane under the click.
        // `pane` says which of the two it was, so a point under a pane is not taken for one inside it.
        const key = this.key;
        AV.Frames.inspect(this.iframe, vx, vy).then(r => {
          if (this.key !== key || !this.view.commentMode) return;
          const at = { screen: key, x: clamp(vx / W, 0, 1) };
          if (r) {
            at.y = Math.max(0, Math.round(vy + r.scrollY + r.inner));
            at.pane = r.pane;
            if (r.target) at.target = r.target;
          } else {
            at.y = Math.max(0, Math.round(vy + (this.sv.y || 0)));
          }
          this.view.openComposer(at);
        });
      });
      c.addEventListener('pointercancel', () => {
        down = null;
      });
    }
  }

  AV.Focus = Focus;
})();
