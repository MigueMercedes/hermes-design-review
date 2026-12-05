/* Artifacts viewer — boot and routing (History API): "/" gallery, "/a/<id>" artifact, "/t/<project>" template. */
(function () {
  'use strict';

  const AV = window.AV;
  const { h, clear } = AV;
  const t = window.t;
  const root = document.getElementById('app');
  let current = null;

  // ?theme=dark|light forces a palette (screenshots, or when the OS setting is not what you want).
  const boot = new URLSearchParams(location.search);
  const theme = boot.get('theme');
  if (theme === 'dark' || theme === 'light') document.documentElement.dataset.theme = theme;
  // ?embed=1: shown inside the Webapp's Design page, which has its own back button and title (see app.css).
  if (boot.get('embed') === '1') document.documentElement.dataset.embed = '1';

  function decode(s) {
    try {
      return decodeURIComponent(s);
    } catch (e) {
      return s;
    }
  }

  function parse() {
    const here = AV.here(); // the address without the /ft/<token> prefix of the Webapp frame
    const path = here.pathname.replace(/\/+$/, '') || '/';
    const query = new URLSearchParams(here.search);
    let m;
    if (path === '/') return { kind: 'gallery', query };
    if ((m = /^\/a\/([^/]+)$/.exec(path))) return { kind: 'artifact', id: decode(m[1]), query };
    if ((m = /^\/t\/([^/]+)$/.exec(path))) return { kind: 'template', id: decode(m[1]), query };
    return { kind: 'unknown', query };
  }

  function render() {
    if (current && current.destroy) current.destroy();
    current = null;
    delete document.documentElement.dataset.ready;
    const route = parse();
    if (route.kind === 'gallery') {
      current = new AV.Gallery(root);
    } else if (route.kind === 'artifact' || route.kind === 'template') {
      current = new AV.ArtifactView(root, route);
    } else {
      document.title = t('app.title');
      clear(root).appendChild(
        h(
          'div',
          { class: 'empty' },
          h('h2', null, t('view.unknown')),
          h('a', { class: 'btn', href: '/', 'data-link': '' }, t('view.toGallery'))
        )
      );
    }
  }

  /** Keep the ?theme / ?lang / ?embed flags while moving around inside the viewer. */
  function withFlags(url) {
    const cur = new URLSearchParams(AV.here().search);
    const u = new URL(url, location.origin);
    for (const k of ['theme', 'lang', 'embed'])
      if (cur.get(k) && !u.searchParams.has(k)) u.searchParams.set(k, cur.get(k));
    return u.pathname + u.search + u.hash;
  }

  let backing = false; // a history.back() asked for by a view is on its way
  let queued = null;

  AV.navigate = function (url, replace) {
    if (backing) {
      queued = [url, replace]; // history.back() lands later: going somewhere now would be undone by it
      return;
    }
    AV.setUrl(withFlags(url), !replace);
    render();
  };

  function landed() {
    if (!backing) return;
    backing = false;
    if (current && current.onBack) current.onBack();
    if (queued) {
      const q = queued;
      queued = null;
      AV.navigate(q[0], q[1]);
    }
  }

  /**
   * Leave a history entry the view added itself (focus mode) the way the Back button would. The view has
   * already changed what it shows, so nothing is rendered when the browser gets there.
   */
  AV.back = function () {
    backing = true;
    history.back();
    setTimeout(landed, 1000); // never wait for ever on an event the browser might not send
  };

  window.addEventListener('popstate', () => {
    if (backing) {
      landed();
      return;
    }
    // A view that can follow the address by itself (focus mode opened or closed) is not rebuilt.
    if (current && current.onPop && current.onPop(parse())) return;
    render();
  });
  document.addEventListener('click', e => {
    if (e.defaultPrevented || e.button !== 0 || e.metaKey || e.ctrlKey || e.shiftKey || e.altKey) return;
    const a = e.target.closest ? e.target.closest('a[data-link]') : null;
    if (!a) return;
    e.preventDefault();
    AV.navigate(a.getAttribute('href'));
  });

  render();
})();
