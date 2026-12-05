// Desktop / Webapp half of the artifacts plugin: the "Design" page (route /design + sidebar row).
// Gallery of every artifact (live cover thumbnails grouped by date, filters, search) and, on click, the
// full viewer embedded in the page through SandboxedFrame. Data: GET /list of dashboard/plugin_api.py
// (ctx.rest('/list') -> /api/plugins/design-review/list), whose viewer/cover URLs are "framed" URLs
// (/ft/<frame token>/...) that the viewer server accepts from an opaque-origin sandboxed iframe.
// Disk plugin rules: plain ESM, no JSX, only @hermes/plugin-sdk, react, react/jsx-runtime; colors only
// through var(--ui-*) and the SDK UI kit.
import {
  PALETTE_AREA,
  ROUTES_AREA,
  SIDEBAR_NAV_AREA,
  Badge,
  Button,
  Codicon,
  CopyButton,
  EmptyState,
  ErrorState,
  SandboxedFrame,
  SearchField,
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
  Skeleton,
  haptic,
  host,
  useI18n,
  usePluginI18n,
  useQuery,
  useQueryClient
} from '@hermes/plugin-sdk'
import { useEffect, useMemo, useRef, useState } from 'react'
import { jsx, jsxs } from 'react/jsx-runtime'

const PLUGIN_ID = 'design-review'
const PATH = '/design'
const COVER_W = 1280 // same cover size as web/gallery.js: desktop layout, a little more readable at card width
const COVER_H = 800
const POLL_MS = 15000
const STATUSES = ['draft', 'review', 'changes', 'approved']
const RANGES = ['all', 'today', '7d', '30d']
const NO_PROJECT = '__none__' // Radix SelectItem values cannot be empty strings
const STATUS_BADGE = { draft: 'muted', review: 'warn', changes: 'destructive', approved: 'success' }
const ADD_CMD = 'hermes artifacts add <folder>'
const SCAN_CMD = 'hermes artifacts scan <root>'

const plural = (one, many) => n => (n === 1 ? one : many).replace('{n}', String(n))

// Wording reused from web/i18n.js (the viewer's own strings), so the page and the viewer read the same.
const MESSAGES = {
  en: {
    title: 'Design',
    palette: 'Open Design',
    loading: 'Loading…',
    retry: 'Try again',
    back: 'All artifacts',
    openTab: 'Open in a separate tab',
    rescan: 'Rescan',
    rescanTitle: 'Look for new artifact folders and read the list again',
    rescanFound: plural('{n} new artifact found', '{n} new artifacts found'),
    rescanNone: 'No new artifacts',
    search: 'Search artifacts',
    statusFilter: 'Filter by status',
    status: { draft: 'Draft', review: 'In review', changes: 'Changes requested', approved: 'Approved' },
    all: 'All',
    pending: 'Awaiting my decision',
    pendingTitle: 'Only artifacts with decisions still unanswered',
    project: 'Filter by project',
    allProjects: 'All projects',
    noProject: 'No project',
    date: 'Filter by date',
    range: { all: 'Any date', today: 'Today', '7d': 'Last 7 days', '30d': 'Last 30 days' },
    group: { today: 'Today', yesterday: 'Yesterday', week: 'Last 7 days', none: 'No date' },
    templates: 'Templates',
    templatesNote:
      'Frozen copies of the real product screens. New artifacts start from them so they look like the product.',
    template: 'Template',
    missing: 'Folder not found',
    noScreens: 'No screens yet',
    noPreview: 'Preview unavailable',
    coverLoading: 'Loading preview',
    noMatch: 'No artifact matches that search',
    clearFilter: 'Show all',
    loadError: 'The list could not be loaded',
    backendHint: 'Check that the artifacts plugin is in plugins.enabled and restart the gateway.',
    emptyTitle: 'No artifacts yet',
    emptyBody:
      'An artifact is a folder of HTML screens you review before anything gets built. Register one from the terminal:',
    emptyScan: 'Or register every artifact folder found inside another folder:',
    notRunning: 'The viewer could not start',
    notRunningBody: 'Start it from the terminal:',
    partial: 'Some data could not be read:',
    notFound: 'That artifact is no longer in the list',
    noViewer: 'The viewer is not available right now.',
    viewerTitle: title => `Viewer: ${title}`,
    card: board => `Board card${board ? ` (${board})` : ''}`,
    n: {
      screens: plural('{n} screen', '{n} screens'),
      decisions: (a, n) => `${a} of ${n} decisions answered`,
      openComments: plural('{n} open comment', '{n} open comments'),
      versions: plural('{n} version', '{n} versions')
    }
  },
  es: {
    title: 'Design',
    palette: 'Abrir Design',
    loading: 'Cargando…',
    retry: 'Intentar de nuevo',
    back: 'Todas las maquetas',
    openTab: 'Abrir en otra pestaña',
    rescan: 'Buscar nuevas',
    rescanTitle: 'Buscar carpetas de maquetas nuevas y volver a leer la lista',
    rescanFound: plural('{n} maqueta nueva encontrada', '{n} maquetas nuevas encontradas'),
    rescanNone: 'No hay maquetas nuevas',
    search: 'Buscar maquetas',
    statusFilter: 'Filtrar por estado',
    status: { draft: 'Borrador', review: 'En revisión', changes: 'Con cambios', approved: 'Aprobado' },
    all: 'Todos',
    pending: 'Esperan mi decisión',
    pendingTitle: 'Solo maquetas con decisiones sin responder',
    project: 'Filtrar por proyecto',
    allProjects: 'Todos los proyectos',
    noProject: 'Sin proyecto',
    date: 'Filtrar por fecha',
    range: { all: 'Cualquier fecha', today: 'Hoy', '7d': 'Últimos 7 días', '30d': 'Últimos 30 días' },
    group: { today: 'Hoy', yesterday: 'Ayer', week: 'Últimos 7 días', none: 'Sin fecha' },
    templates: 'Plantillas',
    templatesNote:
      'Copias de las pantallas reales del producto. Las maquetas nuevas salen de aquí para que se vean igual que el sistema.',
    template: 'Plantilla',
    missing: 'No se encuentra la carpeta',
    noScreens: 'Aún sin pantallas',
    noPreview: 'Vista previa no disponible',
    coverLoading: 'Cargando la vista previa',
    noMatch: 'Ninguna maqueta coincide con esa búsqueda',
    clearFilter: 'Ver todas',
    loadError: 'No se pudo cargar la lista',
    backendHint: 'Revisa que el plugin artifacts esté en plugins.enabled y reinicia el gateway.',
    emptyTitle: 'Aún no hay maquetas',
    emptyBody:
      'Una maqueta es una carpeta de pantallas HTML que revisas antes de que se programe nada. Registra una desde la terminal:',
    emptyScan: 'O registra de una vez todas las carpetas de maquetas que haya dentro de otra:',
    notRunning: 'No se pudo iniciar el visor',
    notRunningBody: 'Arráncalo desde la terminal:',
    partial: 'Parte de los datos no se pudo leer:',
    notFound: 'Esa maqueta ya no está en la lista',
    noViewer: 'El visor no está disponible ahora.',
    viewerTitle: title => `Visor: ${title}`,
    card: board => `Tarjeta del tablero${board ? ` (${board})` : ''}`,
    n: {
      screens: plural('{n} pantalla', '{n} pantallas'),
      decisions: (a, n) => `${a} de ${n} decisiones respondidas`,
      openComments: plural('{n} comentario abierto', '{n} comentarios abiertos'),
      versions: plural('{n} versión', '{n} versiones')
    }
  }
}

// ---------------------------------------------------------------- pure helpers (same rules as web/groups.js)

/** A "2026-11-26" day is a local day, not UTC midnight; anything else goes through Date. */
function parseDate(v) {
  if (!v || typeof v !== 'string') return null
  const m = /^(\d{4})-(\d\d)-(\d\d)$/.exec(v)
  const d = m ? new Date(+m[1], +m[2] - 1, +m[3]) : new Date(v)
  return isNaN(d.getTime()) ? null : d
}

function daysAgo(d, now) {
  const a = Date.UTC(d.getFullYear(), d.getMonth(), d.getDate())
  const b = Date.UTC(now.getFullYear(), now.getMonth(), now.getDate())
  return Math.round((b - a) / 864e5)
}

/** today | yesterday | week (2-6 days) | YYYY-MM | none. Future dates count as today. */
function bucket(v, now) {
  const d = parseDate(v)
  if (!d) return 'none'
  const n = daysAgo(d, now || new Date())
  if (n <= 0) return 'today'
  if (n === 1) return 'yesterday'
  if (n < 7) return 'week'
  return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}`
}

function inRange(v, range, now) {
  if (!range || range === 'all') return true
  const d = parseDate(v)
  if (!d) return false
  const n = daysAgo(d, now || new Date())
  if (range === 'today') return n <= 0
  if (range === '7d') return n < 7
  if (range === '30d') return n < 30
  return true
}

const dateOf = a => a.updated || a.created

function newestFirst(a, b) {
  const x = parseDate(dateOf(a))
  const y = parseDate(dateOf(b))
  return (y ? y.getTime() : -Infinity) - (x ? x.getTime() : -Infinity) || 0
}

const num = v => (typeof v === 'number' && isFinite(v) ? v : 0)
const decisionsOf = a => ({
  total: num(a.decisions && a.decisions.total),
  answered: num(a.decisions && a.decisions.answered)
})
const commentsOf = a => ({ total: num(a.comments && a.comments.total), open: num(a.comments && a.comments.open) })
const pendingOf = a => Math.max(0, decisionsOf(a).total - decisionsOf(a).answered)

function fold(s) {
  return String(s || '')
    .normalize('NFD')
    .replace(/[̀-ͯ]/g, '')
    .toLowerCase()
}

function monthLabel(key, locale) {
  const m = /^(\d{4})-(\d\d)$/.exec(key)
  if (!m) return key
  try {
    const s = new Intl.DateTimeFormat(locale, { month: 'long', year: 'numeric' }).format(new Date(+m[1], +m[2] - 1, 1))
    return s.charAt(0).toUpperCase() + s.slice(1)
  } catch {
    return key
  }
}

function fmtDate(v, locale) {
  const d = parseDate(v)
  if (!d) return ''
  const withTime = typeof v === 'string' && v.length > 10 && ['today', 'yesterday'].includes(bucket(v))
  try {
    return new Intl.DateTimeFormat(
      locale,
      withTime ? { hour: '2-digit', minute: '2-digit' } : { day: 'numeric', month: 'short', year: 'numeric' }
    ).format(d)
  } catch {
    return v
  }
}

/** The viewer picks its language from ?lang= (web/i18n.js). Same rule as this page's own strings:
 *  Spanish when the app is in Spanish, English for every other app language. */
function withLang(url, locale) {
  if (!url) return url
  try {
    const u = new URL(url)
    if (!u.searchParams.has('lang')) u.searchParams.set('lang', /^es\b/i.test(locale || '') ? 'es' : 'en')
    return u.toString()
  } catch {
    return url
  }
}

/** The detail's viewer: `?embed=1` hides the viewer's own back button and title (this page shows both). */
function embedded(url, locale) {
  const withL = withLang(url, locale)
  if (!withL) return withL
  try {
    const u = new URL(withL)
    u.searchParams.set('embed', '1')
    return u.toString()
  } catch {
    return withL
  }
}

/** `{id, template}` from the hash route `#/design?id=...` (routes take no params, so the query carries them). */
function readParams() {
  try {
    const hash = window.location.hash || ''
    const q = hash.indexOf('?')
    const path = (q >= 0 ? hash.slice(0, q) : hash).replace(/^#/, '')
    if (path !== PATH) return { id: '', template: '' }
    const p = new URLSearchParams(q >= 0 ? hash.slice(q + 1) : '')
    return { id: p.get('id') || '', template: p.get('template') || '' }
  } catch {
    return { id: '', template: '' }
  }
}

const styles = {
  page: { display: 'flex', flexDirection: 'column', height: '100%', minHeight: 0 },
  scroll: { flex: '1 1 auto', minHeight: 0, overflow: 'auto', padding: '16px 20px 32px' },
  header: {
    display: 'flex',
    alignItems: 'center',
    gap: 8,
    padding: '12px 20px',
    borderBottom: '1px solid var(--ui-stroke-tertiary)'
  },
  h1: { flex: '1 1 auto', minWidth: 0, fontSize: 15, fontWeight: 600, color: 'var(--ui-text-primary)' },
  muted: { color: 'var(--ui-text-tertiary)' },
  toolbar: { display: 'flex', flexWrap: 'wrap', alignItems: 'center', gap: 8, marginBottom: 16 },
  grid: { display: 'grid', gridTemplateColumns: 'repeat(auto-fill, minmax(240px, 1fr))', gap: 16 },
  groupHead: {
    display: 'flex',
    alignItems: 'baseline',
    gap: 8,
    margin: '20px 0 10px',
    fontSize: 13,
    fontWeight: 600,
    color: 'var(--ui-text-secondary)'
  },
  count: { fontSize: 11, fontWeight: 500, color: 'var(--ui-text-quaternary)' },
  card: {
    display: 'flex',
    flexDirection: 'column',
    textAlign: 'left',
    padding: 0,
    overflow: 'hidden',
    cursor: 'pointer',
    borderRadius: 6,
    border: '1px solid var(--ui-stroke-tertiary)',
    background: 'var(--ui-bg-elevated)',
    color: 'inherit',
    font: 'inherit'
  },
  cover: {
    position: 'relative',
    width: '100%',
    aspectRatio: `${COVER_W} / ${COVER_H}`,
    overflow: 'hidden',
    background: 'var(--ui-bg-tertiary)',
    borderBottom: '1px solid var(--ui-stroke-tertiary)'
  },
  coverPh: {
    position: 'absolute',
    inset: 0,
    display: 'flex',
    alignItems: 'center',
    justifyContent: 'center',
    gap: 6,
    fontSize: 12,
    color: 'var(--ui-text-tertiary)'
  },
  body: { display: 'flex', flexDirection: 'column', gap: 6, padding: '10px 12px 12px', minWidth: 0 },
  cardTitle: {
    fontSize: 13,
    fontWeight: 600,
    color: 'var(--ui-text-primary)',
    overflow: 'hidden',
    textOverflow: 'ellipsis',
    whiteSpace: 'nowrap'
  },
  meta: {
    display: 'flex',
    alignItems: 'center',
    gap: 6,
    flexWrap: 'wrap',
    fontSize: 11,
    color: 'var(--ui-text-tertiary)',
    minWidth: 0
  },
  counts: { display: 'flex', alignItems: 'center', gap: 10, fontSize: 11, color: 'var(--ui-text-secondary)' },
  cnt: { display: 'inline-flex', alignItems: 'center', gap: 3 },
  code: {
    display: 'inline-flex',
    alignItems: 'center',
    gap: 6,
    padding: '4px 8px',
    borderRadius: 4,
    fontFamily: 'var(--font-mono, monospace)',
    fontSize: 12,
    background: 'var(--ui-inline-code-background)',
    color: 'var(--ui-inline-code-foreground)'
  },
  banner: {
    display: 'flex',
    gap: 8,
    alignItems: 'flex-start',
    padding: '8px 10px',
    marginBottom: 12,
    borderRadius: 4,
    fontSize: 12,
    border: '1px solid var(--ui-stroke-secondary)',
    color: 'var(--ui-text-secondary)'
  },
  link: {
    display: 'inline-flex',
    alignItems: 'center',
    gap: 4,
    fontSize: 11,
    color: 'var(--ui-text-tertiary)',
    textDecoration: 'underline',
    cursor: 'pointer'
  },
  tpl: {
    display: 'flex',
    alignItems: 'center',
    gap: 10,
    width: '100%',
    padding: '10px 12px',
    textAlign: 'left',
    cursor: 'pointer',
    borderRadius: 6,
    border: '1px solid var(--ui-stroke-tertiary)',
    background: 'var(--ui-bg-elevated)',
    color: 'inherit',
    font: 'inherit'
  }
}

// ---------------------------------------------------------------- plugin

export default {
  id: PLUGIN_ID,
  name: 'Design (artifacts)',
  defaultEnabled: true,
  register(ctx) {
    ctx.i18n.register(MESSAGES)
    const listKey = [ctx.source, 'list']

    const go = params => {
      const q = new URLSearchParams(params || {}).toString()
      host.navigate(q ? `${PATH}?${q}` : PATH)
    }

    function openExternal(url) {
      if (!url) return
      Promise.resolve(ctx.os && ctx.os.openExternal ? ctx.os.openExternal(url) : false)
        .catch(() => false)
        .then(ok => {
          if (!ok) window.open(url, '_blank', 'noopener,noreferrer')
        })
    }

    /** The `?id=` / `?template=` of the current route. The app's router can change the hash with
     *  history.pushState (no hashchange event), so a cheap scoped check backs the listeners up. */
    function useRouteParams() {
      const [params, setParams] = useState(readParams)
      useEffect(() => {
        let last = window.location.hash
        const sync = () => {
          last = window.location.hash
          const next = readParams()
          setParams(prev => (prev.id === next.id && prev.template === next.template ? prev : next))
        }
        const offs = [
          ctx.addEventListener(window, 'hashchange', sync),
          ctx.addEventListener(window, 'popstate', sync),
          ctx.setInterval(() => {
            if (window.location.hash !== last) sync()
          }, 400)
        ]
        return () => offs.forEach(off => off())
      }, [])
      return params
    }

    function useFilters() {
      const initial = useMemo(() => {
        let saved = {}
        try {
          saved = ctx.storage.get('filters', {}) || {}
        } catch {
          saved = {}
        }
        return {
          q: typeof saved.q === 'string' ? saved.q : '',
          status: saved.status === 'all' || STATUSES.includes(saved.status) ? saved.status : 'all',
          project: typeof saved.project === 'string' && saved.project ? saved.project : 'all',
          range: RANGES.includes(saved.range) ? saved.range : 'all',
          pending: saved.pending === true
        }
      }, [])
      const [f, setF] = useState(initial)
      useEffect(() => {
        try {
          ctx.storage.set('filters', f)
        } catch {
          // per-viewer convenience only
        }
      }, [f])
      return [f, patch => setF(prev => ({ ...prev, ...patch }))]
    }

    // ------------------------------------------------------------ pieces

    function Cmd({ text }) {
      return jsxs('span', {
        style: styles.code,
        children: [
          jsx('code', { children: text }),
          jsx(CopyButton, { text, appearance: 'icon', showLabel: false, buttonSize: 'icon-xs', buttonVariant: 'ghost' })
        ]
      })
    }

    function StatusBadge({ status, t }) {
      const label = STATUSES.includes(status) ? t(`status.${status}`) : status || ''
      return jsx(Badge, { variant: STATUS_BADGE[status] || 'outline', children: label })
    }

    /** Live thumbnail: the first screen in a sandboxed frame at 1280x800, scaled to the card, loaded only
     *  once the card comes near the viewport. */
    function Cover({ a, t, root }) {
      const box = useRef(null)
      const [near, setNear] = useState(false)
      const [scale, setScale] = useState(0)
      const [loaded, setLoaded] = useState(false)
      const src = a.missing ? null : a.cover_url

      useEffect(() => {
        const el = box.current
        if (!el || !src) return undefined
        if (typeof IntersectionObserver === 'undefined') {
          setNear(true)
          return undefined
        }
        const io = new IntersectionObserver(
          entries => {
            if (entries.some(e => e.isIntersecting)) {
              setNear(true)
              io.disconnect()
            }
          },
          { root: root || null, rootMargin: '400px 0px' }
        )
        io.observe(el)
        return () => io.disconnect()
      }, [src, root])

      useEffect(() => {
        const el = box.current
        if (!el) return undefined
        const measure = () => setScale(el.clientWidth / COVER_W)
        measure()
        if (typeof ResizeObserver === 'undefined') return undefined
        const ro = new ResizeObserver(measure)
        ro.observe(el)
        return () => ro.disconnect()
      }, [])

      useEffect(() => setLoaded(false), [src])

      let inner
      if (a.missing) {
        inner = jsxs('span', { style: styles.coverPh, children: [jsx(Codicon, { name: 'folder' }), t('missing')] })
      } else if (!src) {
        // No cover URL: either no screens at all, or the viewer cannot be framed right now.
        inner = jsx('span', { style: styles.coverPh, children: t(num(a.screens) > 0 ? 'noPreview' : 'noScreens') })
      } else {
        inner = [
          !loaded
            ? jsx(Skeleton, { key: 'sk', 'aria-label': t('coverLoading'), style: { position: 'absolute', inset: 8 } })
            : null,
          near && scale > 0
            ? jsx(
                'div',
                {
                  inert: true,
                  'aria-hidden': true,
                  style: {
                    position: 'absolute',
                    left: 0,
                    top: 0,
                    width: COVER_W,
                    height: COVER_H,
                    pointerEvents: 'none',
                    transform: `scale(${scale})`,
                    transformOrigin: '0 0',
                    opacity: loaded ? 1 : 0,
                    transition: 'opacity 150ms'
                  },
                  children: jsx(SandboxedFrame, {
                    src,
                    title: a.title || a.id,
                    // A screen with no background of its own is white, as in a browser and the viewer's gallery.
                    style: { width: COVER_W, height: COVER_H, background: '#fff', colorScheme: 'light' },
                    onLoad: () => setLoaded(true),
                    onError: () => setLoaded(true)
                  })
                },
                'frame'
              )
            : null
        ]
      }
      return jsx('div', { ref: box, style: styles.cover, children: inner })
    }

    function Card({ a, t, locale, root }) {
      const dec = decisionsOf(a)
      const com = commentsOf(a)
      const screens = num(a.screens)
      const disabled = !!a.missing
      const counts = [
        jsxs(
          'span',
          {
            style: styles.cnt,
            title: t('n.screens', screens),
            children: [jsx(Codicon, { name: 'window', size: 12 }), screens]
          },
          's'
        ),
        dec.total
          ? jsxs(
              'span',
              {
                style: {
                  ...styles.cnt,
                  color: dec.answered >= dec.total ? 'var(--ui-text-tertiary)' : 'var(--ui-text-primary)'
                },
                title: t('n.decisions', dec.answered, dec.total),
                children: [jsx(Codicon, { name: 'checklist', size: 12 }), `${dec.answered}/${dec.total}`]
              },
              'd'
            )
          : null,
        com.open
          ? jsxs(
              'span',
              {
                style: styles.cnt,
                title: t('n.openComments', com.open),
                children: [jsx(Codicon, { name: 'comment', size: 12 }), com.open]
              },
              'c'
            )
          : null,
        a.kanban && a.kanban.task_id
          ? jsxs(
              'span',
              {
                style: styles.cnt,
                title: t('card', a.kanban.board || ''),
                children: [jsx(Codicon, { name: 'project', size: 12 }), String(a.kanban.task_id)]
              },
              'k'
            )
          : null
      ]
      return jsxs('button', {
        type: 'button',
        disabled,
        title: disabled ? a.path || '' : undefined,
        style: { ...styles.card, cursor: disabled ? 'default' : 'pointer', opacity: disabled ? 0.7 : 1 },
        onClick: () => {
          haptic('tap')
          go({ id: a.id })
        },
        children: [
          jsx(Cover, { a, t, root }),
          jsxs('div', {
            style: styles.body,
            children: [
              jsx('div', { style: styles.cardTitle, title: a.title || a.id, children: a.title || a.id }),
              jsxs('div', {
                style: styles.meta,
                children: [
                  jsx(StatusBadge, { status: a.status, t }),
                  a.project ? jsx('span', { children: a.project }) : null,
                  jsx('span', { children: fmtDate(dateOf(a), locale) })
                ]
              }),
              jsx('div', { style: styles.counts, children: counts })
            ]
          })
        ]
      })
    }

    function Picker({ label, value, options, onChange }) {
      return jsx('div', {
        style: { width: 180 },
        children: jsxs(Select, {
          value,
          onValueChange: onChange,
          children: [
            jsx(SelectTrigger, { size: 'sm', 'aria-label': label, title: label, children: jsx(SelectValue, {}) }),
            jsx(SelectContent, {
              children: options.map(([v, text]) => jsx(SelectItem, { value: v, children: text }, v))
            })
          ]
        })
      })
    }

    function Chip({ on, onClick, title, disabled, children }) {
      return jsx(Button, {
        type: 'button',
        size: 'xs',
        variant: on ? 'secondary' : 'ghost',
        'aria-pressed': on ? 'true' : 'false',
        title,
        disabled: !!disabled,
        onClick,
        children
      })
    }

    function GridSkeleton() {
      return jsx('div', {
        style: styles.grid,
        children: Array.from({ length: 6 }, (_, i) =>
          jsxs(
            'div',
            {
              style: { ...styles.card, cursor: 'default' },
              children: [
                jsx('div', {
                  style: styles.cover,
                  children: jsx(Skeleton, { style: { position: 'absolute', inset: 8 } })
                }),
                jsxs('div', {
                  style: styles.body,
                  children: [
                    jsx(Skeleton, { style: { height: 12, width: '70%' } }),
                    jsx(Skeleton, { style: { height: 10, width: '45%' } })
                  ]
                })
              ]
            },
            i
          )
        )
      })
    }

    function Templates({ templates, t }) {
      if (!templates.length) return null
      return jsxs('section', {
        children: [
          jsxs('h2', {
            style: styles.groupHead,
            children: [t('templates'), jsx('span', { style: styles.count, children: templates.length })]
          }),
          jsx('p', { style: { ...styles.muted, fontSize: 12, margin: '0 0 10px' }, children: t('templatesNote') }),
          jsx('div', {
            style: { ...styles.grid, gridTemplateColumns: 'repeat(auto-fill, minmax(260px, 1fr))', gap: 8 },
            children: templates.map(tp =>
              jsxs(
                'button',
                {
                  type: 'button',
                  disabled: !tp.viewer_url && !tp.project,
                  style: styles.tpl,
                  onClick: () => {
                    haptic('tap')
                    go({ template: tp.project })
                  },
                  children: [
                    jsx(Codicon, { name: 'layers' }),
                    jsx('span', { style: { ...styles.cardTitle, flex: '1 1 auto' }, children: tp.title || tp.project }),
                    jsx('span', {
                      style: { fontSize: 11, color: 'var(--ui-text-tertiary)' },
                      children: t('n.screens', num(tp.screens))
                    }),
                    jsx(Codicon, { name: 'chevron-right', size: 12 })
                  ]
                },
                tp.project
              )
            )
          })
        ]
      })
    }

    // ------------------------------------------------------------ gallery

    function Gallery({ query, t, locale }) {
      const { data, error, isLoading, isFetching, refetch } = query
      const [f, setF] = useFilters()
      const queryClient = useQueryClient()
      // The scroll container is the IntersectionObserver root, so the covers' preload margin applies.
      const [scrollEl, setScrollEl] = useState(null)
      const [scan, setScan] = useState({ busy: false, note: '' })
      const rescan = async () => {
        haptic('tap')
        setScan({ busy: true, note: '' })
        try {
          const res = await ctx.rest('/rescan', { method: 'POST', body: {}, timeoutMs: 30000 })
          if (res && Array.isArray(res.artifacts)) queryClient.setQueryData(listKey, res)
          else refetch()
          const added = num(res && res.added)
          setScan({ busy: false, note: added > 0 ? t('rescanFound', added) : t('rescanNone') })
        } catch (e) {
          setScan({ busy: false, note: (e && e.message) || String(e) })
        }
      }
      const arts = (data && Array.isArray(data.artifacts) && data.artifacts) || []
      const templates = (data && Array.isArray(data.templates) && data.templates) || []

      const counts = useMemo(() => {
        const c = { all: arts.length }
        for (const a of arts) c[a.status] = (c[a.status] || 0) + 1
        return c
      }, [arts])
      const waiting = useMemo(() => arts.filter(a => pendingOf(a) > 0).length, [arts])
      const projects = useMemo(() => Array.from(new Set(arts.map(a => a.project || ''))).sort(), [arts])

      // A remembered filter nothing matches any more falls back to "all" (as web/gallery.js does), and the stored
      // one is cleared too: a hidden filter must not come back by itself when an artifact later reaches it.
      const status = f.status !== 'all' && !counts[f.status] && arts.length ? 'all' : f.status
      const project =
        f.project !== 'all' && arts.length && !projects.includes(f.project === NO_PROJECT ? '' : f.project)
          ? 'all'
          : f.project
      const onlyPending = f.pending && waiting > 0
      useEffect(() => {
        if (!data) return
        const patch = {}
        if (status !== f.status) patch.status = status
        if (project !== f.project) patch.project = project
        if (f.pending && !onlyPending) patch.pending = false
        if (Object.keys(patch).length) setF(patch)
      }, [data, status, project, onlyPending, f.status, f.project, f.pending])

      const groups = useMemo(() => {
        const q = fold(f.q).trim()
        const shown = arts
          .filter(a => {
            const hay = fold([a.title, a.project, a.id].filter(Boolean).join(' '))
            return (
              (status === 'all' || a.status === status) &&
              (project === 'all' || (a.project || '') === (project === NO_PROJECT ? '' : project)) &&
              (!onlyPending || pendingOf(a) > 0) &&
              inRange(dateOf(a), f.range) &&
              (!q || hay.includes(q))
            )
          })
          .sort(newestFirst)
        const out = []
        const byKey = new Map()
        for (const a of shown) {
          const k = bucket(dateOf(a))
          if (!byKey.has(k)) {
            const g = { key: k, items: [] }
            byKey.set(k, g)
            out.push(g)
          }
          byKey.get(k).items.push(a)
        }
        return out
      }, [arts, status, project, onlyPending, f.range, f.q])

      const label = k => (['today', 'yesterday', 'week', 'none'].includes(k) ? t(`group.${k}`) : monthLabel(k, locale))

      let body
      if (isLoading) {
        body = jsx(GridSkeleton, {})
      } else if (error && !data) {
        body = jsx(ErrorState, {
          className: 'py-12',
          title: t('loadError'),
          description: `${(error && error.message) || String(error)}. ${t('backendHint')}`,
          children: jsx('div', {
            style: { display: 'flex', justifyContent: 'center' },
            children: jsx(Button, { variant: 'secondary', onClick: () => refetch(), children: t('retry') })
          })
        })
      } else if (data && !data.running && !arts.length) {
        body = jsx(ErrorState, {
          className: 'py-12',
          title: t('notRunning'),
          description: data.error || undefined,
          children: jsxs('div', {
            style: { display: 'flex', flexDirection: 'column', alignItems: 'center', gap: 8 },
            children: [
              jsx('span', { style: { ...styles.muted, fontSize: 12 }, children: t('notRunningBody') }),
              jsx(Cmd, { text: data.command || 'hermes artifacts open --no-browser' }),
              jsx(Button, { variant: 'secondary', size: 'sm', onClick: () => refetch(), children: t('retry') })
            ]
          })
        })
      } else if (!arts.length && !templates.length) {
        body = jsxs('div', {
          style: { display: 'flex', flexDirection: 'column', alignItems: 'center', gap: 10 },
          children: [
            jsx(EmptyState, { title: t('emptyTitle'), description: t('emptyBody'), className: 'min-h-0 pt-12' }),
            jsx(Cmd, { text: ADD_CMD }),
            jsx('span', { style: { ...styles.muted, fontSize: 12 }, children: t('emptyScan') }),
            jsx(Cmd, { text: SCAN_CMD })
          ]
        })
      } else {
        const shown = groups.reduce((n, g) => n + g.items.length, 0)
        body = [
          data && data.error
            ? jsxs(
                'div',
                {
                  style: styles.banner,
                  children: [
                    jsx(Codicon, { name: 'warning' }),
                    jsxs('div', {
                      style: { display: 'flex', flexDirection: 'column', alignItems: 'flex-start', gap: 6 },
                      children: [
                        jsx('span', {
                          children:
                            data.stale_viewer || data.fenced_viewer ? data.error : `${t('partial')} ${data.error}`
                        }),
                        (!data.running || data.stale_viewer || data.fenced_viewer) && data.command
                          ? jsx(Cmd, { text: data.command })
                          : null
                      ]
                    })
                  ]
                },
                'warn'
              )
            : data && !data.running && data.command
              ? jsxs(
                  'div',
                  {
                    style: styles.banner,
                    children: [
                      jsx(Codicon, { name: 'warning' }),
                      jsx('span', { children: `${t('notRunning')}. ${t('notRunningBody')}` }),
                      jsx(Cmd, { text: data.command })
                    ]
                  },
                  'warn'
                )
              : null,
          ...groups.map(g =>
            jsxs(
              'section',
              {
                children: [
                  jsxs('h2', {
                    style: styles.groupHead,
                    children: [label(g.key), jsx('span', { style: styles.count, children: g.items.length })]
                  }),
                  jsx('div', {
                    style: styles.grid,
                    children: g.items.map(a => jsx(Card, { a, t, locale, root: scrollEl }, a.id))
                  })
                ]
              },
              g.key
            )
          ),
          arts.length && !shown
            ? jsxs(
                'div',
                {
                  style: { display: 'flex', flexDirection: 'column', alignItems: 'center', gap: 8 },
                  children: [
                    jsx(EmptyState, { title: t('noMatch'), className: 'min-h-0 pt-12' }),
                    jsx(Button, {
                      variant: 'secondary',
                      size: 'sm',
                      onClick: () => setF({ q: '', status: 'all', project: 'all', range: 'all', pending: false }),
                      children: t('clearFilter')
                    })
                  ]
                },
                'nomatch'
              )
            : null,
          jsx('div', { style: { marginTop: 24 }, children: jsx(Templates, { templates, t }) }, 'tpl')
        ]
      }

      const chips = ['all', ...STATUSES]
        .filter(s => s === 'all' || s !== 'changes' || counts[s])
        .map(s =>
          jsxs(
            Chip,
            {
              on: status === s,
              // A status no artifact has would filter to nothing: shown with its 0, not clickable.
              disabled: s !== 'all' && !counts[s],
              onClick: () => setF({ status: s }),
              children: [
                s === 'all' ? t('all') : t(`status.${s}`),
                jsx('span', { style: styles.count, children: counts[s] || 0 })
              ]
            },
            s
          )
        )

      const toolbar = arts.length
        ? jsxs('div', {
            style: styles.toolbar,
            children: [
              jsx('div', {
                style: { width: 240 },
                children: jsx(SearchField, {
                  variant: 'box',
                  placeholder: t('search'),
                  'aria-label': t('search'),
                  value: f.q,
                  onChange: q => setF({ q })
                })
              }),
              jsxs('div', {
                role: 'group',
                'aria-label': t('statusFilter'),
                style: { display: 'flex', flexWrap: 'wrap', gap: 4 },
                children: chips
              }),
              waiting
                ? jsxs(Chip, {
                    on: onlyPending,
                    title: t('pendingTitle'),
                    onClick: () => setF({ pending: !onlyPending }),
                    children: [
                      jsx(Codicon, { name: 'checklist', size: 12 }),
                      t('pending'),
                      jsx('span', { style: styles.count, children: waiting })
                    ]
                  })
                : null,
              jsx('div', { style: { flex: '1 1 auto' } }),
              projects.length > 1
                ? jsx(Picker, {
                    label: t('project'),
                    value: project,
                    onChange: v => setF({ project: v }),
                    options: [['all', t('allProjects')], ...projects.map(p => [p || NO_PROJECT, p || t('noProject')])]
                  })
                : null,
              jsx(Picker, {
                label: t('date'),
                value: f.range,
                onChange: v => setF({ range: v }),
                options: RANGES.map(r => [r, t(`range.${r}`)])
              })
            ]
          })
        : null

      return jsxs('div', {
        style: styles.page,
        children: [
          jsxs('div', {
            style: styles.header,
            children: [
              jsxs('div', {
                style: styles.h1,
                children: [
                  t('title'),
                  arts.length ? jsx('span', { style: { ...styles.count, marginLeft: 8 }, children: arts.length }) : null
                ]
              }),
              scan.note
                ? jsx('span', { role: 'status', style: { ...styles.muted, fontSize: 12 }, children: scan.note })
                : null,
              jsxs(Button, {
                variant: 'ghost',
                size: 'sm',
                title: t('rescanTitle'),
                disabled: scan.busy || isFetching,
                onClick: rescan,
                children: [jsx(Codicon, { name: 'refresh', spinning: scan.busy || isFetching }), t('rescan')]
              })
            ]
          }),
          jsxs('div', { ref: setScrollEl, style: styles.scroll, children: [toolbar, body] })
        ]
      })
    }

    // ------------------------------------------------------------ detail (full viewer inside the page)

    function Detail({ params, query, t, locale }) {
      const { data, isLoading, error, refetch } = query
      const arts = (data && data.artifacts) || []
      const templates = (data && data.templates) || []
      const item = params.id ? arts.find(a => a.id === params.id) : templates.find(tp => tp.project === params.template)
      const isTemplate = !params.id
      const title = item ? item.title || item.id || item.project : params.id || params.template
      const src = item && item.viewer_url ? embedded(item.viewer_url, locale) : null
      const tabUrl = item && !isTemplate ? item.tab_url : null

      let body
      if (isLoading) {
        body = jsx('div', {
          style: { padding: 20 },
          children: jsx(Skeleton, { style: { width: '100%', height: '60vh' } })
        })
      } else if (!item) {
        body =
          error && !data
            ? jsx(ErrorState, {
                className: 'py-12',
                title: t('loadError'),
                description: `${(error && error.message) || String(error)}. ${t('backendHint')}`,
                children: jsx('div', {
                  style: { display: 'flex', justifyContent: 'center' },
                  children: jsx(Button, { variant: 'secondary', onClick: () => refetch(), children: t('retry') })
                })
              })
            : jsx(EmptyState, { title: t('notFound'), className: 'pt-12' })
      } else if (!src) {
        body = jsx(ErrorState, {
          className: 'py-12',
          title: t('noViewer'),
          description: (data && data.error) || undefined,
          children: jsxs('div', {
            style: { display: 'flex', flexDirection: 'column', alignItems: 'center', gap: 8 },
            children: [
              data && data.command ? jsx(Cmd, { text: data.command }) : null,
              jsx(Button, { variant: 'secondary', size: 'sm', onClick: () => refetch(), children: t('retry') })
            ]
          })
        })
      } else {
        body = jsx(
          SandboxedFrame,
          {
            src,
            title: t('viewerTitle', title),
            sandbox: 'allow-scripts allow-forms allow-downloads',
            style: { display: 'block', width: '100%', height: '100%' }
          },
          src
        )
      }

      return jsxs('div', {
        style: styles.page,
        children: [
          jsxs('div', {
            style: { ...styles.header, padding: '6px 12px' },
            children: [
              jsxs(Button, {
                variant: 'ghost',
                size: 'sm',
                onClick: () => {
                  haptic('tap')
                  go(null)
                },
                children: [jsx(Codicon, { name: 'arrow-left' }), t('back')]
              }),
              jsx('div', {
                style: {
                  ...styles.h1,
                  fontSize: 13,
                  overflow: 'hidden',
                  textOverflow: 'ellipsis',
                  whiteSpace: 'nowrap'
                },
                title,
                children: title
              }),
              // The status is the viewer's own selector (it changes it); only a template gets a badge here.
              item && isTemplate ? jsx(Badge, { variant: 'outline', children: t('template') }) : null,
              tabUrl
                ? jsxs('a', {
                    href: tabUrl,
                    target: '_blank',
                    rel: 'noopener noreferrer',
                    style: { ...styles.link, marginLeft: 8 },
                    onClick: e => {
                      e.preventDefault()
                      openExternal(tabUrl)
                    },
                    children: [jsx(Codicon, { name: 'link-external', size: 11 }), t('openTab')]
                  })
                : null
            ]
          }),
          jsx('div', { style: { flex: '1 1 auto', minHeight: 0, position: 'relative' }, children: body })
        ]
      })
    }

    // ------------------------------------------------------------ page

    function DesignPage() {
      const t = usePluginI18n(PLUGIN_ID)
      const { locale } = useI18n()
      const params = useRouteParams()
      const inDetail = !!(params.id || params.template)
      const query = useQuery({
        queryKey: listKey,
        queryFn: () => ctx.rest('/list', { timeoutMs: 20000 }),
        // Polling is the feed (no socket); paused while the viewer is open so nothing re-renders under it.
        refetchInterval: inDetail ? false : POLL_MS,
        refetchIntervalInBackground: false,
        staleTime: 5000
      })
      // Back from the viewer: what was answered there shows at once, not at the next poll.
      const wasDetail = useRef(inDetail)
      const { refetch } = query
      useEffect(() => {
        if (wasDetail.current && !inDetail) refetch()
        wasDetail.current = inDetail
      }, [inDetail, refetch])
      return inDetail ? jsx(Detail, { params, query, t, locale }) : jsx(Gallery, { query, t, locale })
    }

    ctx.registerMany([
      { id: 'page', area: ROUTES_AREA, title: 'Design', data: { path: PATH }, render: () => jsx(DesignPage, {}) },
      { id: 'nav', area: SIDEBAR_NAV_AREA, data: { path: PATH, label: 'Design', codicon: 'paintcan' } }
    ])
    // ctx.i18n.t is not reactive: rebuild the palette label when the app language changes.
    const registerPalette = () =>
      ctx.register({
        id: 'open',
        area: PALETTE_AREA,
        data: {
          id: 'artifacts.design.open',
          label: ctx.i18n.t('palette'),
          keywords: ['design', 'maquetas', 'mockups', 'artifacts', 'diseño'],
          run: () => host.navigate(PATH)
        }
      })
    let disposePalette = registerPalette()
    ctx.i18n.onLocaleChange(() => {
      disposePalette()
      disposePalette = registerPalette()
    })
  }
}
