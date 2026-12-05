/*
 * Artifacts screen probe. The viewer server injects this script into every HTML mockup screen it serves under
 * the screen prefix (/sf/<screen token>/). The screen runs in a sandboxed, opaque-origin frame, so the viewer
 * cannot reach into it; this script does the few DOM jobs the viewer needs and talks to it over postMessage.
 *
 * Protocol v1, every message is { ns: 'artifacts-probe', v: 1, type, ... }.
 *   viewer -> probe (accepted only from window.parent):
 *     config   { highlight, steps, inv, accent, next, nav, keys, wheel, known[] }
 *              known: viewer paths ("/a/x/f/1.html", no screen prefix: the viewer posts with targetOrigin '*',
 *              so a page this frame navigated to would get them too)
 *     inspect  { id, x, y }          -> inspected { id, pane, scrollY, inner, target }
 *     pins     { items[{ x, y, pane }] }  -> scroll (with offsets)
 *     reveal   { x, y, pane }
 *     scrollBy { x, y, dx, dy }
 *     reload   {}                    -> saved { x, y, panes[] }, then the page reloads
 *     restore  { x, y, panes[] }
 *   probe -> viewer (window.parent, targetOrigin '*': the parent may be opaque; nothing here is secret: every
 *   address on this server is sent without the "/sf/<screen token>" prefix):
 *     ready { href } (DOMContentLoaded), load { href } (window load), scroll { x, y, w, h, vw, vh, offsets[] },
 *     nexts { items[{ to, x, y, w, h }] }, inspected, saved, link { href, next }, key { key },
 *     wheel { dx, dy, mode, x, y }, dblclick {}, pointer {}
 * The viewer treats everything it gets from here as untrusted (see web/frames.js).
 */
(function () {
  'use strict';

  if (window.parent === window || window.__artifactsProbe) return; // a tab of its own: nobody to talk to
  window.__artifactsProbe = true;

  const NS = 'artifacts-probe';
  const V = 1;
  const parent = window.parent;
  const doc = document;
  const MAX_KNOWN = 1000;
  const MAX_PINS = 500;
  const MAX_PANES = 200;
  const KEYS = ['Escape', 'ArrowLeft', 'ArrowRight', 'c', 'C', '?'];
  // "/sf/<screen token>": the prefix this screen was served under. Taken off every address of this server before
  // it is compared with `known` or posted, so the token never travels in a message.
  const PREFIX = (/^\/sf\/[A-Za-z0-9_-]+(?=\/)/.exec(location.pathname) || [''])[0];

  const cfg = {
    highlight: false,
    steps: false,
    inv: 1,
    next: false,
    nav: false,
    keys: false,
    wheel: false,
    known: new Set()
  };
  let pins = [];
  const scrolled = new Set(); // elements (inner panes) that scrolled since the page loaded

  function post(type, data) {
    const msg = Object.assign({}, data || {});
    msg.ns = NS;
    msg.v = V;
    msg.type = type;
    try {
      parent.postMessage(msg, '*');
    } catch (e) {
      /* the viewer went away */
    }
  }

  const isNum = (v, lo, hi) => typeof v === 'number' && isFinite(v) && v >= lo && v <= hi;
  const num = (v, lo, hi, d) => (isNum(v, lo, hi) ? v : d);
  const BIG = 1e7;

  // ---- the viewer's style: hidden scrollbars (the frame keeps its exact width), "Highlight new", "Show steps"
  function addStyle() {
    if (doc.getElementById('artifact-viewer-style')) return;
    const st = doc.createElement('style');
    st.id = 'artifact-viewer-style';
    st.textContent =
      'html{scrollbar-width:none}html::-webkit-scrollbar,body::-webkit-scrollbar{display:none}' +
      'html.artifact-highlight-new [data-new]{outline:2px dashed var(--artifact-accent,#4b6fb3)!important;outline-offset:3px}' +
      // The next-step ring is solid and warm, apart from the dashed accent of data-new; only the viewer paints it.
      'html.artifact-show-steps [data-next]{outline:calc(2px*var(--artifact-inv,1)) solid #d9791c!important;' +
      'outline-offset:calc(4px*var(--artifact-inv,1));box-shadow:0 0 0 calc(7px*var(--artifact-inv,1)) rgba(217,121,28,.2)!important;cursor:pointer}';
    (doc.head || doc.documentElement).appendChild(st);
  }

  function applyConfig() {
    const de = doc.documentElement;
    if (!de) return;
    addStyle();
    de.classList.toggle('artifact-highlight-new', cfg.highlight);
    de.classList.toggle('artifact-show-steps', cfg.steps);
    de.style.setProperty('--artifact-inv', String(cfg.inv));
    if (cfg.accent) de.style.setProperty('--artifact-accent', cfg.accent);
  }

  // ---- reading the page ------------------------------------------------------------------------
  /** The innermost element under a viewport point that scrolls vertically on its own, or null for the page. */
  function scrollerAt(vx, vy) {
    let el = doc.elementFromPoint(vx, vy);
    while (el && el !== doc.documentElement && el !== doc.body) {
      if (el.scrollHeight > el.clientHeight + 1 && /auto|scroll|overlay/.test(getComputedStyle(el).overflowY))
        return el;
      el = el.parentElement;
    }
    return null;
  }

  /** Scroll offsets of every pane under a viewport point. */
  function innerScrollAt(vx, vy) {
    let sum = 0;
    let el = doc.elementFromPoint(vx, vy);
    while (el && el !== doc.documentElement && el !== doc.body) {
      sum += el.scrollTop || 0;
      el = el.parentElement;
    }
    return sum;
  }

  /** The element under a viewport point: a short CSS path, its tag and text (what a pin comment records). */
  function elementAt(vx, vy) {
    const el = doc.elementFromPoint(vx, vy);
    if (!el || el === doc.documentElement) return null;
    const part = n => {
      if (n.id && /^[A-Za-z_][\w-]*$/.test(n.id)) return '#' + n.id;
      let s = n.tagName.toLowerCase();
      const cls = Array.from(n.classList || [])
        .filter(k => /^[\w-]{1,30}$/.test(k))
        .slice(0, 2);
      if (cls.length) s += '.' + cls.join('.');
      const sib = n.parentElement ? Array.from(n.parentElement.children).filter(x => x.tagName === n.tagName) : [];
      return sib.length > 1 ? s + ':nth-of-type(' + (sib.indexOf(n) + 1) + ')' : s;
    };
    const chain = [];
    for (let n = el; n && n !== doc.body && n !== doc.documentElement && chain.length < 5; n = n.parentElement) {
      chain.unshift(part(n));
      if (n.id) break;
    }
    const text = String(el.innerText || el.textContent || el.getAttribute('alt') || el.getAttribute('aria-label') || '')
      .replace(/\s+/g, ' ')
      .trim()
      .slice(0, 120);
    const target = { selector: chain.join(' > ').slice(0, 300), tag: el.tagName.toLowerCase().slice(0, 40) };
    if (text) target.text = text;
    return target;
  }

  /**
   * Whether the page has something of its own at a point (page coordinates) outside this pane: a bar or a
   * block next to the pane or to one of the boxes that hold it. Tells "under the pane" from "further down in it".
   */
  function pageHasAt(pane, px, y) {
    for (let n = pane; n && n.parentElement && n !== doc.body && n !== doc.documentElement; n = n.parentElement) {
      for (const sib of n.parentElement.children) {
        if (sib === n) continue;
        const b = sib.getBoundingClientRect();
        if (
          b.width &&
          b.height &&
          px >= b.left + scrollX &&
          px <= b.right + scrollX &&
          y >= b.top + scrollY &&
          y <= b.bottom + scrollY
        )
          return true;
      }
    }
    return false;
  }

  /**
   * Where to draw a pin: its y is measured on the page with nothing scrolled, so subtract the page scroll and
   * the scroll of any inner pane the point lies in; `clip` is that pane's box (the pin hides outside it).
   */
  function offsetAt(px, y, pane) {
    let off = scrollY || 0;
    let clip = null;
    if (pane === false) return { off, clip };
    for (const el of scrolled) {
      if (!el.isConnected || !el.scrollTop) continue;
      const r = el.getBoundingClientRect();
      if (px < r.left + scrollX || px > r.right + scrollX || y < r.top + scrollY) continue;
      if (pane !== true && y > r.bottom + scrollY && pageHasAt(el, px, y)) continue;
      off += el.scrollTop;
      clip = { top: r.top, bottom: r.bottom };
    }
    return { off, clip };
  }

  function sendScroll() {
    const de = doc.documentElement;
    if (!de) return;
    const offsets = pins.map(p => {
      const at = offsetAt(p.x, p.y, p.pane);
      return at.clip ? { off: at.off, top: at.clip.top, bottom: at.clip.bottom } : { off: at.off };
    });
    post('scroll', {
      x: scrollX,
      y: scrollY,
      w: Math.max(de.scrollWidth, doc.body ? doc.body.scrollWidth : 0),
      h: Math.max(de.scrollHeight, doc.body ? doc.body.scrollHeight : 0),
      vw: innerWidth,
      vh: innerHeight,
      offsets
    });
  }

  function sendNexts() {
    const items = [];
    for (const el of doc.querySelectorAll('[data-next]')) {
      if (items.length >= 50) break;
      const r = el.getBoundingClientRect();
      items.push({
        to: String(el.getAttribute('data-next') || '').slice(0, 2048),
        x: r.left,
        y: r.top,
        w: r.width,
        h: r.height
      });
    }
    post('nexts', { items });
  }

  // A timer, not requestAnimationFrame: Chromium may hold back animation frames in cross-origin frames.
  let queued = 0;
  function report() {
    if (queued) return;
    queued = setTimeout(() => {
      queued = 0;
      sendScroll();
      sendNexts();
    }, 16);
  }

  // ---- what the viewer asks for --------------------------------------------------------------
  function panePath(el) {
    const path = [];
    for (let n = el; n.parentElement && path.length < 64; n = n.parentElement) {
      path.unshift(Array.prototype.indexOf.call(n.parentElement.children, n));
    }
    return path;
  }

  function saveScroll() {
    const panes = [];
    const all = doc.querySelectorAll('*');
    for (let i = 0; i < all.length && i < 6000 && panes.length < MAX_PANES; i++) {
      const el = all[i];
      if (!el.scrollTop && !el.scrollLeft) continue;
      if (el === doc.documentElement || el === doc.body) continue;
      panes.push({ path: panePath(el), left: el.scrollLeft, top: el.scrollTop });
    }
    return { x: scrollX, y: scrollY, panes };
  }

  function restoreScroll(m) {
    scrollTo(num(m.x, -BIG, BIG, 0), num(m.y, -BIG, BIG, 0));
    const panes = Array.isArray(m.panes) ? m.panes.slice(0, MAX_PANES) : [];
    for (const p of panes) {
      if (!p || !Array.isArray(p.path) || p.path.length > 64) continue;
      let el = doc.documentElement;
      for (const i of p.path) el = el && Number.isInteger(i) && i >= 0 ? el.children[i] : null;
      if (el) {
        el.scrollTo(num(p.left, 0, BIG, 0), num(p.top, 0, BIG, 0));
        scrolled.add(el);
      }
    }
  }

  function reveal(m) {
    const x = num(m.x, -BIG, BIG, 0);
    const y = num(m.y, -BIG, BIG, 0);
    const vh = innerHeight;
    let pane = m.pane === false ? null : scrollerAt(x, Math.min(Math.max(y - scrollY, 2), vh - 4));
    if (pane && m.pane !== true) {
      const r = pane.getBoundingClientRect();
      if (y > r.bottom + scrollY && pageHasAt(pane, x, y)) pane = null;
    }
    if (pane) {
      const top = pane.getBoundingClientRect().top + scrollY;
      pane.scrollTop = Math.max(0, y - top - pane.clientHeight / 2);
      scrolled.add(pane);
    } else {
      scrollTo(0, Math.max(0, y - vh / 2));
    }
    report();
  }

  const handlers = {
    config(m) {
      cfg.highlight = m.highlight === true;
      cfg.steps = m.steps === true;
      cfg.inv = num(m.inv, 0.001, 1000, 1);
      cfg.accent =
        typeof m.accent === 'string' && /^(#[0-9a-fA-F]{3,8}|rgba?\([0-9.,%\s]{1,60}\))$/.test(m.accent)
          ? m.accent
          : '';
      cfg.next = m.next === true;
      cfg.nav = m.nav === true;
      cfg.keys = m.keys === true;
      cfg.wheel = m.wheel === true;
      if (Array.isArray(m.known)) {
        cfg.known = new Set(m.known.slice(0, MAX_KNOWN).filter(k => typeof k === 'string' && k.length <= 2048));
      }
      applyConfig();
      report();
    },
    inspect(m) {
      if (!Number.isInteger(m.id)) return;
      const x = num(m.x, -BIG, BIG, 0);
      const y = num(m.y, -BIG, BIG, 0);
      post('inspected', {
        id: m.id,
        pane: !!scrollerAt(x, y),
        scrollY: scrollY || 0,
        inner: innerScrollAt(x, y),
        target: elementAt(x, y)
      });
    },
    pins(m) {
      pins = (Array.isArray(m.items) ? m.items.slice(0, MAX_PINS) : []).map(p => ({
        x: num(p && p.x, -BIG, BIG, 0),
        y: num(p && p.y, -BIG, BIG, 0),
        pane: p && typeof p.pane === 'boolean' ? p.pane : undefined
      }));
      sendScroll();
    },
    reveal,
    scrollBy(m) {
      const x = num(m.x, -BIG, BIG, 0);
      const y = num(m.y, -BIG, BIG, 0);
      const dx = num(m.dx, -BIG, BIG, 0);
      const dy = num(m.dy, -BIG, BIG, 0);
      const pane = scrollerAt(x, y);
      if (pane) {
        pane.scrollBy(dx, dy);
        scrolled.add(pane);
      } else window.scrollBy(dx, dy);
    },
    reload() {
      post('saved', saveScroll());
      location.reload();
    },
    restore(m) {
      restoreScroll(m);
      report();
    }
  };

  window.addEventListener('message', e => {
    if (e.source !== parent) return;
    const m = e.data;
    if (!m || typeof m !== 'object' || m.ns !== NS || m.v !== V || typeof m.type !== 'string') return;
    if (Object.prototype.hasOwnProperty.call(handlers, m.type)) handlers[m.type](m);
  });

  // ---- what happens on the page ----------------------------------------------------------------
  function decoded(path) {
    try {
      return decodeURIComponent(path);
    } catch (e) {
      return path;
    }
  }
  /** The path of a URL on this server without the screen prefix, or null (another server, outside the prefix). */
  function viewerPath(u) {
    if (u.origin !== location.origin || !PREFIX || !u.pathname.startsWith(PREFIX + '/')) return null;
    return u.pathname.slice(PREFIX.length);
  }
  /** Same server, under the screen prefix, and one of the screens (or the mockup's index) the viewer named. */
  function known(u) {
    const p = viewerPath(u);
    return p !== null && cfg.known.has(decoded(p));
  }
  /** An address to post: on this server, without the screen prefix (the viewer adds it back to load a screen). */
  function bare(u) {
    if (u.origin !== location.origin || !PREFIX) return u.href;
    const p = viewerPath(u);
    return p === null ? u.href : u.origin + p + u.search + u.hash;
  }

  doc.addEventListener(
    'click',
    e => {
      if (e.defaultPrevented || e.button !== 0 || e.metaKey || e.ctrlKey || e.shiftKey || e.altKey) return;
      const t = e.target && e.target.closest ? e.target : null;
      if (!t) return;
      if (cfg.next) {
        const nx = t.closest('[data-next]');
        if (nx) {
          let u = null;
          try {
            u = new URL(nx.getAttribute('data-next') || '', location.href);
          } catch (err) {
            u = null;
          }
          if (u && known(u)) {
            e.preventDefault();
            e.stopPropagation();
            post('link', { href: bare(u), next: true });
            return;
          }
        }
      }
      if (!cfg.nav) return;
      const a = t.closest('a[href]');
      if (!a) return;
      const raw = a.getAttribute('href') || '';
      if (!raw || raw.charAt(0) === '#' || /^(javascript|mailto|tel):/i.test(raw)) return;
      let u;
      try {
        u = new URL(a.href, location.href);
      } catch (err) {
        return;
      }
      if (!/^https?:$/.test(u.protocol)) return;
      // Another site: the sandbox has no popups, the viewer opens it in a new tab. A screen of the flow (or the
      // index): the viewer shows it. Anything else on this server is left to the frame.
      if (u.origin !== location.origin || known(u)) {
        e.preventDefault();
        post('link', { href: bare(u), next: false });
      }
    },
    true
  );

  doc.addEventListener('pointerdown', () => post('pointer'), true);

  doc.addEventListener('keydown', e => {
    if (!cfg.keys || e.defaultPrevented || e.ctrlKey || e.metaKey || e.altKey) return;
    const el = e.target;
    if (el && (el.isContentEditable || /^(INPUT|TEXTAREA|SELECT)$/.test(el.tagName || ''))) return;
    if (KEYS.indexOf(e.key) < 0) return;
    if (e.key === 'Escape') e.preventDefault();
    post('key', { key: e.key });
  });

  doc.addEventListener(
    'wheel',
    e => {
      if (!cfg.wheel || !(e.ctrlKey || e.metaKey)) return;
      e.preventDefault(); // a pinch inside a screen zooms the viewer's canvas, not the page
      post('wheel', { dx: e.deltaX, dy: e.deltaY, mode: e.deltaMode, x: e.clientX, y: e.clientY });
    },
    { passive: false, capture: true }
  );

  doc.addEventListener('dblclick', () => post('dblclick'), true);

  // Scroll events do not bubble; a capturing listener hears every pane that scrolls, and the page itself.
  doc.addEventListener(
    'scroll',
    e => {
      if (e.target && e.target.nodeType === 1) scrolled.add(e.target);
      report();
    },
    true
  );
  window.addEventListener('resize', report);

  function ready(type) {
    applyConfig();
    post(type, { href: bare(new URL(location.href)).slice(0, 4096) });
    report();
  }
  addStyle();
  if (doc.readyState === 'loading') doc.addEventListener('DOMContentLoaded', () => ready('ready'));
  else ready('ready');
  if (doc.readyState === 'complete') ready('load');
  else window.addEventListener('load', () => ready('load'));
  if (window.ResizeObserver) {
    const ro = new ResizeObserver(report);
    const watch = () => {
      if (doc.body) ro.observe(doc.body);
    };
    if (doc.body) watch();
    else doc.addEventListener('DOMContentLoaded', watch);
  }
})();
