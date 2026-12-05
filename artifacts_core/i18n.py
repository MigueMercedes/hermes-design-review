"""Server-side strings (kanban summary, CLI share message) in English and Spanish."""

from __future__ import annotations

import os

LANGS = ("en", "es")

STRINGS: dict[str, dict[str, str]] = {
    "en": {
        "status.draft": "Draft",
        "status.review": "In review",
        "status.changes": "Changes requested",
        "status.approved": "Approved",
        "status.template": "Template",
        "verdict.approved": "Approved: go ahead",
        "verdict.changes": "Changes requested",
        "verdict.revise": "Send my changes",
        "verdict.proceed": "Apply it and carry on",
        "summary.version": "Version: v{n}",
        "summary.next.revise": "Next: apply this, make a new version and share it again. The reviewer approves it there; never treat this as approval.",
        "summary.next.proceed": "Next: apply this and carry on with what comes next (no new version needed).",
        "summary.next.approved": "Next: the design is approved as you see it; carry on with what comes next (for example, build it). Change nothing in the mockup.",
        "summary.heading": "Artifact review: {title}",
        "pins.heading": "New pin comments: {title}",
        "pins.count": "{count} new comment(s) pinned in the viewer (not a final verdict)",
        "card.title": "Review of «{title}»: {outcome}",
        "summary.verdict": "Verdict: {verdict}",
        "summary.note": "Note: {note}",
        "summary.decisions": "Decisions ({answered}/{total})",
        "summary.no_answer": "no answer",
        "summary.needs_reply": "Written answers that need your reply: {keys}",
        "summary.needs_reply_how": "Reply to EACH one before the next version (never a silent change): `hermes artifacts reply-decision <id> <key> --status done|not_done|no_fit|explained -m \"<what changed, or why not>\" --screen <file.html>`. If it asks for a new screen, build it or reply `no_fit` (does not fit this round). If it is a doubt («I don't get it», a question), reply `explained` with a short answer and ask the decision again as a new, clearer block.",
        "summary.chosen": "chose",
        "summary.written": "wrote",
        "summary.open_comments": "Open comments ({count})",
        "summary.no_open_comments": "No open comments.",
        "summary.link": "Open in the viewer: {url}",
        "summary.reviewer": "Reviewed by {author}",
        "share.message": "{title} · {status}",
        "stall.heading": "Design review waiting: {id}",
        "stall.body": "The reviewer sent «{outcome}» {minutes} min ago and no new version or `status review` followed yet ({read}).",
        "stall.read": "the agent read it",
        "stall.unread": "no agent has read it",
        "stall.counts": "Open comments: {comments} · written answers without a reply: {replies} · version: v{version}",
        "stall.how": "Agent: `hermes artifacts feedback {id}`, then a new version; if nothing more is coming this round, `hermes artifacts ack {id}`.",
        "error.not_found": "Not found",
        "error.forbidden": "Forbidden",
    },
    "es": {
        "status.draft": "Borrador",
        "status.review": "En revisión",
        "status.changes": "Con cambios",
        "status.approved": "Aprobado",
        "status.template": "Plantilla",
        "verdict.approved": "Aprobado: que proceda",
        "verdict.changes": "Pidió cambios",
        "verdict.revise": "Envía mis cambios",
        "verdict.proceed": "Aplica y sigue",
        "summary.version": "Versión: v{n}",
        "summary.next.revise": "Siguiente: aplica esto, haz una versión nueva y vuelve a pasarla. El revisor la aprueba ahí; nunca lo tomes como aprobación.",
        "summary.next.proceed": "Siguiente: aplica esto y sigue con lo siguiente (no hace falta otra versión).",
        "summary.next.approved": "Siguiente: el diseño está aprobado tal como se ve; sigue con lo que viene (por ejemplo, construirlo). No cambies nada en la maqueta.",
        "summary.heading": "Revisión de la maqueta: {title}",
        "pins.heading": "Comentarios nuevos en la maqueta: {title}",
        "pins.count": "{count} comentario(s) nuevo(s) en el visor (no es un veredicto final)",
        "card.title": "Revisión de «{title}»: {outcome}",
        "summary.verdict": "Resultado: {verdict}",
        "summary.note": "Nota: {note}",
        "summary.decisions": "Decisiones ({answered}/{total})",
        "summary.no_answer": "sin respuesta",
        "summary.needs_reply": "Respuestas escritas que necesitan tu respuesta: {keys}",
        "summary.needs_reply_how": "Responde a CADA una antes de la próxima versión (nunca un cambio silencioso): `hermes artifacts reply-decision <id> <clave> --status done|not_done|no_fit|explained -m \"<qué cambió, o por qué no>\" --screen <archivo.html>`. Si pide una pantalla nueva, créala o responde `no_fit` (no cabe en esta ronda). Si es una duda («no entiendo», una pregunta), responde `explained` con una explicación corta y vuelve a preguntar la decisión como un bloque nuevo y más claro.",
        "summary.chosen": "eligió",
        "summary.written": "escribió",
        "summary.open_comments": "Comentarios abiertos ({count})",
        "summary.no_open_comments": "Sin comentarios abiertos.",
        "summary.link": "Abrir en el visor: {url}",
        "summary.reviewer": "Revisó {author}",
        "share.message": "{title} · {status}",
        "stall.heading": "Revisión de diseño en espera: {id}",
        "stall.body": "El revisor envió «{outcome}» hace {minutes} min y todavía no hay una versión nueva ni `status review` ({read}).",
        "stall.read": "el agente lo leyó",
        "stall.unread": "ningún agente lo ha leído",
        "stall.counts": "Comentarios abiertos: {comments} · respuestas escritas sin respuesta: {replies} · versión: v{version}",
        "stall.how": "Agente: `hermes artifacts feedback {id}` y luego una versión nueva; si no viene nada más en esta ronda, `hermes artifacts ack {id}`.",
        "error.not_found": "No encontrado",
        "error.forbidden": "No permitido",
    },
}


def resolve_lang(setting: str | None = None) -> str:
    """``en``/``es`` as given; ``auto`` (or empty) -> from ``$LC_ALL``/``$LC_MESSAGES``/``$LANG``."""
    value = (setting or "auto").strip().lower()
    if value in LANGS:
        return value
    if value != "auto":
        value = value[:2]
        return value if value in LANGS else "en"
    for var in ("LC_ALL", "LC_MESSAGES", "LANG"):
        env = os.environ.get(var, "")
        if env and env not in ("C", "POSIX") and not env.startswith("C."):
            return "es" if env.lower().startswith("es") else "en"
    return "en"


def t(key: str, lang: str | None = None, **params: object) -> str:
    lang = resolve_lang(lang)
    text = STRINGS.get(lang, {}).get(key) or STRINGS["en"].get(key) or key
    try:
        return text.format(**params)
    except (KeyError, IndexError, ValueError):
        return text


def status_label(status: str, lang: str | None = None) -> str:
    return t(f"status.{status}", lang) if f"status.{status}" in STRINGS["en"] else status
