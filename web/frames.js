/*
 * Artifacts viewer — screen frames. Every mockup screen is an <iframe sandbox="allow-scripts allow-forms">
 * (never allow-same-origin) loaded from the screen prefix; the server injects web/probe.js into it, and the
 * viewer talks to that probe over postMessage (protocol v1, see probe.js).
 *
 * A message is accepted only when its `event.source` is the contentWindow of a frame registered here (the
 * origin of a sandboxed frame is "null", so it says nothing), and only in the shape its type allows: known
 * fields, the right types, numbers in range, strings capped. What a screen sends is untrusted: coordinates and
 * text to display, never HTML to insert, and a link only after AV's resolveUrl tied it to a screen of the artifact.
 */
(function () {
  'use strict';

  const AV = window.AV;
  const NS = 'artifacts-probe';
  const V = 1;
  const SANDBOX = 'allow-scripts allow-forms';
  const BIG = 1e7;
  const KEYS = ['Escape', 'ArrowLeft', 'ArrowRight', 'c', 'C', '?'];
  const frames = new WeakMap(); // screen iframe -> handler(msg, iframe) or null
  const pending = new Map(); // inspect id -> { resolve, timer }
  let seq = 0;

  const isNum = (v, lo, hi) => typeof v === 'number' && isFinite(v) && v >= lo && v <= hi;
  const isStr = (v, max) => typeof v === 'string' && v.length <= max;
  const isInt = (v, lo, hi) => Number.isInteger(v) && v >= lo && v <= hi;

  /** A clean copy of a probe message, or null when anything is off. */
  function clean(d) {
    const type = d.type;
    switch (type) {
      case 'ready':
      case 'load':
        return isStr(d.href, 4096) ? { type, href: d.href } : null;
      case 'scroll': {
        for (const k of ['x', 'y']) if (!isNum(d[k], -BIG, BIG)) return null;
        for (const k of ['w', 'h', 'vw', 'vh']) if (!isNum(d[k], 0, BIG)) return null;
        if (!Array.isArray(d.offsets) || d.offsets.length > 500) return null;
        const offsets = [];
        for (const o of d.offsets) {
          if (!o || typeof o !== 'object' || !isNum(o.off, -BIG, BIG)) return null;
          const c = { off: o.off };
          if (o.top !== undefined || o.bottom !== undefined) {
            if (!isNum(o.top, -BIG, BIG) || !isNum(o.bottom, -BIG, BIG)) return null;
            c.clip = { top: o.top, bottom: o.bottom };
          }
          offsets.push(c);
        }
        return { type, x: d.x, y: d.y, w: d.w, h: d.h, vw: d.vw, vh: d.vh, offsets };
      }
      case 'nexts': {
        if (!Array.isArray(d.items) || d.items.length > 50) return null;
        const items = [];
        for (const it of d.items) {
          if (!it || typeof it !== 'object' || !isStr(it.to, 2048)) return null;
          if (!isNum(it.x, -BIG, BIG) || !isNum(it.y, -BIG, BIG) || !isNum(it.w, 0, BIG) || !isNum(it.h, 0, BIG))
            return null;
          items.push({ to: it.to, x: it.x, y: it.y, w: it.w, h: it.h });
        }
        return { type, items };
      }
      case 'inspected': {
        if (!isInt(d.id, 0, 2 ** 31) || typeof d.pane !== 'boolean') return null;
        if (!isNum(d.scrollY, -BIG, BIG) || !isNum(d.inner, -BIG, BIG)) return null;
        let target = null;
        if (d.target != null) {
          const tg = d.target;
          if (
            typeof tg !== 'object' ||
            !isStr(tg.selector, 300) ||
            !isStr(tg.tag, 40) ||
            !/^[a-z][a-z0-9-]*$/.test(tg.tag)
          )
            return null;
          if (tg.text !== undefined && !isStr(tg.text, 200)) return null;
          target = { selector: tg.selector, tag: tg.tag };
          if (tg.text) target.text = tg.text;
        }
        return { type, id: d.id, pane: d.pane, scrollY: d.scrollY, inner: d.inner, target };
      }
      case 'saved': {
        if (!isNum(d.x, -BIG, BIG) || !isNum(d.y, -BIG, BIG) || !Array.isArray(d.panes) || d.panes.length > 200)
          return null;
        const panes = [];
        for (const p of d.panes) {
          if (!p || !Array.isArray(p.path) || p.path.length > 64 || !p.path.every(i => isInt(i, 0, 100000)))
            return null;
          if (!isNum(p.left, 0, BIG) || !isNum(p.top, 0, BIG)) return null;
          panes.push({ path: p.path.slice(), left: p.left, top: p.top });
        }
        return { type, x: d.x, y: d.y, panes };
      }
      case 'link':
        return isStr(d.href, 4096) && typeof d.next === 'boolean' ? { type, href: d.href, next: d.next } : null;
      case 'key':
        return KEYS.indexOf(d.key) >= 0 ? { type, key: d.key } : null;
      case 'wheel':
        if (!isNum(d.dx, -1e5, 1e5) || !isNum(d.dy, -1e5, 1e5) || !isInt(d.mode, 0, 2)) return null;
        if (!isNum(d.x, -BIG, BIG) || !isNum(d.y, -BIG, BIG)) return null;
        return { type, dx: d.dx, dy: d.dy, mode: d.mode, x: d.x, y: d.y };
      case 'dblclick':
      case 'pointer':
        return { type };
      default:
        return null;
    }
  }

  /** The viewer's secrets: the screen token ("/sf/<t>") and the frame token ("/ft/<t>"). */
  function secrets() {
    const out = [];
    for (const p of [AV.screenBase, AV.base]) {
      const m = /^\/(?:sf|ft)\/([A-Za-z0-9_-]+)$/.exec(p || '');
      if (m) out.push(m[1]);
    }
    return out;
  }

  /**
   * Post to a screen. targetOrigin is '*' because it has to be: the screen's origin is opaque ("null"), which
   * postMessage cannot name. So whatever document is in the frame right now gets it, even another site the screen
   * navigated to: a message that would carry a token is never sent (see AV.knownPaths for the screen paths).
   */
  function send(iframe, type, data) {
    try {
      const w = iframe && iframe.contentWindow;
      if (!w) return;
      const msg = Object.assign({}, data || {}, { ns: NS, v: V, type });
      const text = JSON.stringify(msg);
      for (const s of secrets()) if (text.indexOf(s) >= 0) return;
      w.postMessage(msg, '*');
    } catch (e) {
      /* the frame is gone */
    }
  }

  window.addEventListener('message', e => {
    const d = e.data;
    if (!e.source || !d || typeof d !== 'object' || d.ns !== NS || d.v !== V || typeof d.type !== 'string') return;
    if (e.origin !== 'null') return; // every screen frame is sandboxed: its origin is opaque
    // Only a frame made by Frames.create, found by its window: a sandboxed frame's origin is "null".
    let iframe = null;
    for (const f of document.querySelectorAll('iframe')) {
      if (f.contentWindow === e.source && frames.has(f)) {
        iframe = f;
        break;
      }
    }
    if (!iframe) return;
    const msg = clean(d);
    if (!msg) return;
    if (msg.type === 'ready') {
      iframe._probe = true;
      if (iframe._cfg) send(iframe, 'config', iframe._cfg);
      if (iframe._pins) send(iframe, 'pins', { items: iframe._pins });
    } else if (msg.type === 'load') {
      clearTimeout(iframe._reloadTimer);
      const saved = iframe._scroll;
      iframe._scroll = null;
      if (saved) send(iframe, 'restore', saved);
    } else if (msg.type === 'saved') {
      if (!iframe._scroll) iframe._scroll = { x: msg.x, y: msg.y, panes: msg.panes };
    } else if (msg.type === 'inspected') {
      const p = pending.get(msg.id);
      if (p && p.iframe === iframe) {
        pending.delete(msg.id);
        clearTimeout(p.timer);
        p.resolve(msg);
      }
      return;
    }
    const handler = frames.get(iframe);
    if (handler) handler(msg, iframe);
  });

  const accent = () => getComputedStyle(document.documentElement).getPropertyValue('--accent').trim();

  const Frames = {
    SANDBOX,
    /**
     * A new screen frame: sandboxed, no referrer, nothing loaded until `src` is set. `handler(msg, iframe)` hears
     * the probe's clean messages.
     */
    create(attrs, handler) {
      // `src` is set by the caller afterwards, so the sandbox is in place before anything loads.
      const iframe = AV.h(
        'iframe',
        Object.assign({}, attrs || {}, { sandbox: SANDBOX, referrerpolicy: 'no-referrer' })
      );
      frames.set(iframe, handler || null);
      return iframe;
    },
    /** Set (merge) what the screen shows: highlight, steps, inv, next, nav, keys, wheel, known. Sent now and on every load. */
    config(iframe, cfg) {
      if (!iframe) return;
      iframe._cfg = Object.assign({ accent: accent() }, iframe._cfg || {}, cfg || {});
      if (iframe._probe) send(iframe, 'config', iframe._cfg);
    },
    /** Pin points ({x: px, y, pane}) the probe reports offsets for, in this order, with every scroll. */
    pins(iframe, items) {
      if (!iframe) return;
      iframe._pins = items;
      if (iframe._probe) send(iframe, 'pins', { items });
    },
    send,
    /** What is under a viewport point: { pane, scrollY, inner, target } or null (no probe, no answer in time). */
    inspect(iframe, x, y) {
      if (!iframe || !iframe._probe) return Promise.resolve(null);
      const id = ++seq;
      return new Promise(resolve => {
        const timer = setTimeout(() => {
          pending.delete(id);
          resolve(null);
        }, 600);
        pending.set(id, { iframe, resolve, timer });
        send(iframe, 'inspect', { id, x, y });
      });
    },
    /**
     * Reload a screen; the probe saves where the page and its inner panes were scrolled and gets it back on load.
     * `url`: the screen the frame shows now, when it may differ from its `src` attribute (focus mode moves the frame
     * with location.replace); a frame without a probe is loaded again from there.
     */
    reload(iframe, url) {
      if (!iframe) return;
      const hard = () => {
        const src = url || iframe.getAttribute('src');
        if (src) iframe.setAttribute('src', src);
      };
      if (!iframe._probe) return hard();
      clearTimeout(iframe._reloadTimer);
      iframe._reloadTimer = setTimeout(hard, 3000); // a probe that never comes back: load the screen again
      send(iframe, 'reload');
    }
  };
  AV.Frames = Frames;

  // ---- helpers shared by every place that embeds a screen ------------------------------------
  /** "Highlight new", "Show steps" and the zoom variable of one screen. */
  AV.prepareScreenDoc = function (iframe, highlight, steps, inv) {
    Frames.config(iframe, { highlight: !!highlight, steps: !!steps, inv: inv || 1 });
  };
  AV.reloadIframe = (iframe, url) => Frames.reload(iframe, url);
})();
