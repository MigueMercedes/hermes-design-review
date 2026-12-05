/* Artifacts viewer — shared helpers: DOM builder, icons, API client, storage, toasts. */
(function () {
  'use strict';

  const AV = (window.AV = window.AV || {});
  const t = window.t;

  // ---- server-provided values --------------------------------------------------------------
  function meta(name) {
    const el = document.querySelector('meta[name="' + name + '"]');
    const v = el ? el.getAttribute('content') || '' : '';
    return /^\{\{.*\}\}$/.test(v) ? '' : v; // an unreplaced placeholder means "not provided"
  }
  AV.token = meta('artifacts-token');
  AV.author = meta('artifacts-author');

  // ---- framed mode: the Hermes Webapp shows the viewer under /ft/<frame token>/ in a sandboxed (opaque-origin)
  // iframe. Every absolute viewer URL (API, static files, screens, routes) then carries that prefix.
  const rawBase = meta('artifacts-base');
  AV.base = /^\/ft\/[A-Za-z0-9_-]+$/.test(rawBase) ? rawBase : '';
  AV.framed = !!AV.base;
  /** "/api/x" -> "<base>/api/x". Relative, protocol-relative, absolute and already prefixed URLs are left alone. */
  AV.url = function (path) {
    const p = String(path == null ? '' : path);
    if (!AV.base || p[0] !== '/' || p[1] === '/' || p === AV.base || p.startsWith(AV.base + '/')) return p;
    return AV.base + p;
  };
  /** The viewer path of an address path: "<base>/a/x" -> "/a/x". */
  AV.unbase = function (path) {
    const p = String(path || '');
    if (!AV.base) return p;
    if (p === AV.base) return '/';
    return p.startsWith(AV.base + '/') ? p.slice(AV.base.length) : p;
  };
  // ---- screens: mockup files load in sandboxed (opaque-origin) frames from "/sf/<screen token>", a prefix that
  // serves only mockup files (see web/frames.js and server.Handler._unframe). Without it (an old server), the
  // viewer prefix is used.
  const rawScreens = meta('artifacts-screens');
  AV.screenBase = /^\/sf\/[A-Za-z0-9_-]+$/.test(rawScreens) ? rawScreens : '';
  /** "/a/x/f/1.html" -> "/sf/<token>/a/x/f/1.html" (a viewer-prefixed path loses the viewer prefix first). */
  AV.screenUrl = function (path) {
    const p = String(path == null ? '' : path);
    if (!AV.screenBase) return AV.url(p);
    if (p[0] !== '/' || p[1] === '/' || p.startsWith(AV.screenBase + '/')) return p;
    return AV.screenBase + AV.unbase(p);
  };
  /** The viewer path of a screen address path: "/sf/<token>/a/x/f/1.html" -> "/a/x/f/1.html". */
  AV.unscreen = function (path) {
    const p = String(path || '');
    if (AV.screenBase && p.startsWith(AV.screenBase + '/')) return p.slice(AV.screenBase.length);
    return AV.unbase(p);
  };
  // Where the viewer is (path + query), without the prefix. An opaque-origin frame may refuse
  // history.pushState/replaceState (SecurityError): the route is then kept here instead of in the address.
  let virtual = null;
  AV.here = function () {
    if (virtual) return virtual;
    return { pathname: AV.unbase(location.pathname), search: location.search };
  };
  /** history.pushState / replaceState of a viewer URL ("/a/x?y=1"), with the prefix and the fallback above. */
  AV.setUrl = function (url, push, state) {
    const full = String(url || '/');
    try {
      history[push ? 'pushState' : 'replaceState'](state === undefined ? null : state, '', AV.url(full));
      virtual = null;
      return true;
    } catch (e) {
      const u = full.split('#')[0] || '/';
      const q = u.indexOf('?');
      virtual = { pathname: q < 0 ? u : u.slice(0, q), search: q < 0 ? '' : u.slice(q) };
      return false;
    }
  };

  // ---- DOM ---------------------------------------------------------------------------------
  /**
   * h('button', {class: 'btn', onclick: fn, 'aria-label': 'x', dataset: {k: 'v'}}, child, ...)
   * Children may be nodes, strings, numbers, arrays, null/false (skipped). Never parses HTML.
   */
  function h(tag, attrs, ...children) {
    const el = document.createElement(tag);
    if (attrs) {
      for (const k in attrs) {
        const v = attrs[k];
        if (v == null || v === false) continue;
        if (k === 'class') el.className = v;
        else if (k === 'dataset') Object.assign(el.dataset, v);
        else if (k === 'style' && typeof v === 'object') Object.assign(el.style, v);
        else if (k.startsWith('on') && typeof v === 'function') el.addEventListener(k.slice(2), v);
        else if (k === 'value' || k === 'checked' || k === 'disabled' || k === 'readOnly' || k === 'hidden') el[k] = v;
        else el.setAttribute(k, v === true ? '' : v);
      }
    }
    append(el, children);
    return el;
  }
  function append(el, children) {
    for (const c of children) {
      if (c == null || c === false) continue;
      if (Array.isArray(c)) append(el, c);
      else el.appendChild(c instanceof Node ? c : document.createTextNode(String(c)));
    }
  }
  function clear(el) {
    while (el.firstChild) el.removeChild(el.firstChild);
    return el;
  }

  // ---- icons (inline, stroke, 20px grid) ----------------------------------------------------
  const ICONS = {
    back: 'M12 4l-6 6 6 6M6 10h11',
    left: 'M12 4l-6 6 6 6',
    right: 'M8 4l6 6-6 6',
    down: 'M5 8l5 5 5-5',
    close: 'M5 5l10 10M15 5L5 15',
    check: 'M4.5 10.5l3.5 3.5 7.5-8',
    plus: 'M10 4v12M4 10h12',
    minus: 'M4 10h12',
    more: 'M4.5 10h.01M10 10h.01M15.5 10h.01',
    search: 'M9 15A6 6 0 109 3a6 6 0 000 12zM13.5 13.5L17 17',
    refresh: 'M16 10a6 6 0 11-1.76-4.24M16 3.5v3h-3',
    desktop: 'M3 4.5h14v9H3zM7.5 17h5M10 13.5V17',
    mobile: 'M6.5 2.5h7v15h-7zM9 15h2',
    fit: 'M3 7V3h4M13 3h4v4M17 13v4h-4M7 17H3v-4',
    panel: 'M3 4h14v12H3zM12.5 4v12',
    comment: 'M4 4.5h12v9H9.5L6 16.5v-3H4z',
    spark: 'M10 3v3M10 14v3M3 10h3M14 10h3M5.2 5.2l2 2M12.8 12.8l2 2M14.8 5.2l-2 2M7.2 12.8l-2 2',
    screens: 'M3 5h9v10H3zM14.5 7H17v8h-2.5',
    list: 'M3.5 5.5l1.5 1.5 2.5-3M3.5 12.5l1.5 1.5 2.5-3M10.5 6H17M10.5 13H17',
    card: 'M3 4h4v12H3zM9 4h4v8H9zM15 4h2.5v5H15',
    copy: 'M7 7h9v9H7zM4 13V4h9',
    external: 'M8 4H4v12h12v-4M11 3h6v6M17 3l-8 8',
    grid: 'M3 3h6v6H3zM11 3h6v6h-6zM3 11h6v6H3zM11 11h6v6h-6z',
    trash: 'M4 6h12M8 6V4h4v2M6 6l.7 10h6.6L14 6',
    info: 'M10 17a7 7 0 100-14 7 7 0 000 14zM10 9v5M10 6.5h.01',
    folder: 'M3 5h5l1.5 2H17v8.5H3z',
    layers: 'M10 3l7 4-7 4-7-4zM3.5 11l6.5 3.7 6.5-3.7',
    eye: 'M2.5 10s3-5 7.5-5 7.5 5 7.5 5-3 5-7.5 5-7.5-5-7.5-5zM10 12a2 2 0 100-4 2 2 0 000 4z',
    reset: 'M4 10a6 6 0 101.76-4.24M4 3.5v3h3',
    expand: 'M11.5 3.5h5v5M16.5 3.5l-6 6M8.5 16.5h-5v-5M3.5 16.5l6-6',
    wrap: 'M2.5 4.5h4v4h-4zM8 4.5h4v4H8zM13.5 4.5h4v4h-4zM2.5 11.5h4v4h-4zM8 11.5h4v4H8z',
    row: 'M2.5 8h4v4h-4zM8 8h4v4H8zM13.5 8h4v4h-4z',
    help: 'M10 17a7 7 0 100-14 7 7 0 000 14zM7.9 8.2a2.2 2.2 0 114 1.3c-.6.8-1.9 1-1.9 2.2M10 14.1h.01'
  };
  const SVGNS = 'http://www.w3.org/2000/svg';
  function icon(name, size) {
    const svg = document.createElementNS(SVGNS, 'svg');
    svg.setAttribute('viewBox', '0 0 20 20');
    svg.setAttribute('width', size || 16);
    svg.setAttribute('height', size || 16);
    svg.setAttribute('class', 'ic');
    svg.setAttribute('aria-hidden', 'true');
    const p = document.createElementNS(SVGNS, 'path');
    p.setAttribute('d', ICONS[name] || '');
    svg.appendChild(p);
    return svg;
  }

  // ---- API ---------------------------------------------------------------------------------
  class ApiError extends Error {
    constructor(status, data) {
      super((data && data.message) || 'HTTP ' + status);
      this.status = status;
      this.code = (data && data.error) || '';
      this.data = data || {};
    }
  }
  const WRITE_TIMEOUT = 20000;

  /**
   * The token is new every time the server starts, and a tab left open keeps the old one. The shell carries
   * the current token, so it is read again from there. A refused write may also leave its connection unusable
   * for one more request, hence the few attempts.
   */
  async function freshToken() {
    for (let i = 0; i < 7; i++) {
      try {
        const res = await fetch(AV.url('/'), { cache: 'no-store' });
        if (!res.ok) continue;
        const doc = new DOMParser().parseFromString(await res.text(), 'text/html');
        const el = doc.querySelector('meta[name="artifacts-token"]');
        const v = el ? el.getAttribute('content') || '' : '';
        if (v && !/^\{\{.*\}\}$/.test(v)) return v;
      } catch (e) {
        /* try again */
      }
    }
    return '';
  }

  /**
   * API answers carry viewer paths (detail `base`, screen `url`, gallery `cover`): `base` gets the viewer prefix
   * (the viewer itself reads files there), screens and covers the screen prefix (they are framed).
   */
  function prefixPayload(data) {
    if ((!AV.base && !AV.screenBase) || !data || typeof data !== 'object') return data;
    if (typeof data.base === 'string') data.base = AV.url(data.base);
    if (Array.isArray(data.screens))
      for (const s of data.screens) if (s && typeof s.url === 'string') s.url = AV.screenUrl(s.url);
    if (Array.isArray(data.artifacts))
      for (const a of data.artifacts) if (a && typeof a.cover === 'string') a.cover = AV.screenUrl(a.cover);
    return data;
  }
  AV.prefixPayload = prefixPayload;

  async function api(method, path, body, retried) {
    const write = method !== 'GET';
    const opt = { method, headers: {}, cache: 'no-store' };
    let timer = 0;
    if (write) {
      opt.headers['X-Artifacts-Token'] = AV.token;
      opt.headers['Content-Type'] = 'application/json';
      opt.body = JSON.stringify(body || {});
      // A write that never comes back (server gone, every connection busy) must fail in the open, not hang.
      if (window.AbortController) {
        const ac = new AbortController();
        opt.signal = ac.signal;
        timer = setTimeout(() => ac.abort(), WRITE_TIMEOUT);
      }
    }
    let res;
    let data = null;
    try {
      res = await fetch(AV.url(path), opt);
      try {
        data = await res.json();
      } catch (e) {
        if (e && e.name === 'AbortError') throw e;
        data = null;
      }
    } catch (e) {
      throw new ApiError(0, { error: 'network', message: t('err.network') });
    } finally {
      clearTimeout(timer);
    }
    if (write && !retried && res.status === 403 && data && data.error === 'bad_token') {
      const token = await freshToken();
      if (token && token !== AV.token) {
        AV.token = token;
        return api(method, path, body, true);
      }
    }
    if (!res.ok) throw new ApiError(res.status, data);
    return prefixPayload(data);
  }
  function errText(e) {
    if (e && e.status === 0) return t('err.network');
    if (e && e.status === 403) return t('err.forbidden');
    if (e && e.status === 404) return t('err.notFound');
    return (e && e.message) || t('err.generic');
  }

  // ---- storage (never throws) ---------------------------------------------------------------
  const store = {
    get(key, fallback) {
      try {
        const raw = localStorage.getItem('artifacts:' + key);
        return raw == null ? fallback : JSON.parse(raw);
      } catch (e) {
        return fallback;
      }
    },
    set(key, value) {
      try {
        localStorage.setItem('artifacts:' + key, JSON.stringify(value));
      } catch (e) {
        /* private mode / quota: state is a nicety */
      }
    }
  };

  // ---- small things ------------------------------------------------------------------------
  const clamp = (v, lo, hi) => Math.min(hi, Math.max(lo, v));
  function debounce(fn, ms) {
    let id = 0;
    const d = (...a) => {
      clearTimeout(id);
      id = setTimeout(() => fn(...a), ms);
    };
    d.cancel = () => clearTimeout(id);
    d.flush = (...a) => {
      clearTimeout(id);
      fn(...a);
    };
    return d;
  }
  /** Lower case without accents, for searching ("Résumé" matches "resume"). */
  const fold = v =>
    String(v == null ? '' : v)
      .normalize('NFD')
      .replace(/[\u0300-\u036f]/g, '')
      .toLowerCase();
  const reducedMotion = () => window.matchMedia('(prefers-reduced-motion: reduce)').matches;
  const isNarrow = () => window.innerWidth <= 640;

  function toast(text, kind) {
    const box = document.getElementById('toasts');
    const el = h('div', { class: 'toast' + (kind ? ' is-' + kind : '') }, text);
    box.appendChild(el);
    const ttl = kind === 'error' ? 6000 : 3600;
    setTimeout(() => {
      el.classList.add('is-out');
      setTimeout(() => el.remove(), 250);
    }, ttl);
  }

  async function copyText(text) {
    try {
      if (navigator.clipboard && window.isSecureContext) {
        await navigator.clipboard.writeText(text);
      } else {
        const ta = h('textarea', { style: { position: 'fixed', opacity: '0' } });
        ta.value = text;
        document.body.appendChild(ta);
        ta.select();
        document.execCommand('copy');
        ta.remove();
      }
      toast(t('copied'));
    } catch (e) {
      toast(t('err.copy'), 'error');
    }
  }

  function parseDate(v) {
    if (!v) return null;
    // "2026-11-26" must be read as a local day, not UTC midnight.
    const m = /^(\d{4})-(\d\d)-(\d\d)$/.exec(v);
    const d = m ? new Date(+m[1], +m[2] - 1, +m[3]) : new Date(v);
    return isNaN(d) ? null : d;
  }
  function fmtDate(v, withTime) {
    const d = parseDate(v);
    if (!d) return '';
    const opt = { day: 'numeric', month: 'short' };
    if (d.getFullYear() !== new Date().getFullYear()) opt.year = 'numeric';
    if (withTime) {
      opt.hour = '2-digit';
      opt.minute = '2-digit';
    }
    try {
      return new Intl.DateTimeFormat(window.I18N_LANG, opt).format(d);
    } catch (e) {
      return d.toLocaleString();
    }
  }

  /**
   * Render `code` and **bold** from a decisions file as DOM nodes (no HTML parsing). With `strict`, marks left
   * without a pair are dropped instead of shown.
   */
  function inlineMd(text, strict) {
    const frag = document.createDocumentFragment();
    const re = /`([^`]+)`|\*\*([^*]+)\*\*/g;
    const plain = v => document.createTextNode(strict ? v.replace(/`+|\*\*/g, '') : v);
    let last = 0;
    let m;
    while ((m = re.exec(text))) {
      if (m.index > last) frag.appendChild(plain(text.slice(last, m.index)));
      frag.appendChild(m[1] != null ? h('code', null, m[1]) : h('strong', null, m[2]));
      last = re.lastIndex;
    }
    if (last < text.length) frag.appendChild(plain(text.slice(last)));
    return frag;
  }

  const STATUSES = ['draft', 'review', 'changes', 'approved'];
  /** The change notes of a screen (`notes` in artifact.json): chip (nuevo / caso), bold id, text. */
  function notesList(notes) {
    const ul = h('ul', { class: 'nt-list' });
    for (const n of notes || []) {
      ul.appendChild(
        h(
          'li',
          { class: 'nt-item' },
          n.tag ? h('span', { class: 'nt-chip' + (n.tag === 'caso' ? ' is-case' : '') }, n.tag) : null,
          h('span', { class: 'nt-text' }, n.id ? h('b', null, n.id) : null, n.id && n.text ? ' · ' : null, n.text)
        )
      );
    }
    return ul;
  }

  function statusChip(status) {
    return h('span', { class: 'chip st-' + status }, h('i', { class: 'dot' }), t('status.' + status));
  }

  /** File part of a screen key ("a.html?s=1#x" -> "a.html"). */
  const keyFile = key => String(key).split(/[?#]/)[0];
  /** Numeric part of a comment id ("c12" -> "12"). */
  const pinNo = id => String(id).replace(/^\D+/, '') || '?';

  Object.assign(AV, {
    h,
    clear,
    icon,
    api,
    ApiError,
    errText,
    store,
    clamp,
    debounce,
    fold,
    reducedMotion,
    isNarrow,
    toast,
    copyText,
    fmtDate,
    inlineMd,
    STATUSES,
    statusChip,
    notesList,
    keyFile,
    pinNo
  });
})();
