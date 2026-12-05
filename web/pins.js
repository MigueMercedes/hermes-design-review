/* Artifacts viewer — comment pins: the bubble, the floating popover, the composer and the thread. */
(function () {
  'use strict';

  const AV = window.AV;
  const { h, icon, api, clamp } = AV;
  const t = window.t;

  AV.makePin = function (view, c) {
    return h(
      'button',
      {
        class: 'pin' + (c.resolved ? ' is-resolved' : ''),
        type: 'button',
        dataset: { cid: c.id },
        'aria-label': t('pin.label', { n: AV.pinNo(c.id), text: String(c.text || '').slice(0, 80) }),
        onclick: e => {
          e.stopPropagation();
          view.openThread(c.id);
        }
      },
      AV.pinNo(c.id)
    );
  };

  // The element under a pin (CSS path, tag, text) is read by the screen's probe: see AV.Frames.inspect.

  // ---- one floating popover at a time, anchored to a pin --------------------------------------
  const Pop = {
    el: null,
    anchor: null,
    opts: null,

    open(anchor, content, opts) {
      this.close();
      this.opts = opts || {};
      this.anchor = anchor;
      this.el = h(
        'div',
        { class: 'pop', role: 'dialog', tabindex: '-1', 'aria-label': this.opts.label || '' },
        content
      );
      document.getElementById('pop-layer').appendChild(this.el);
      this.reposition();
      // Keyboard users land inside the dialog (the composer then moves focus to its text box).
      this.el.focus({ preventScroll: true });
    },

    close() {
      if (!this.el) return;
      const o = this.opts;
      this.el.remove();
      this.el = null;
      this.anchor = null;
      this.opts = null;
      if (o && o.onClose) o.onClose();
    },

    /** Close unless the content asked to stay (a half-written comment). */
    dismiss() {
      if (this.el && this.opts.keepOpen && this.opts.keepOpen()) return false;
      this.close();
      return true;
    },

    isOpen() {
      return !!this.el;
    },

    setContent(content) {
      if (!this.el) return;
      AV.clear(this.el).appendChild(content);
      this.reposition();
    },

    reposition() {
      if (!this.el) return;
      if (AV.isNarrow()) {
        this.el.style.transform = '';
        return; // CSS turns it into a bottom sheet
      }
      if (this.anchor && !this.anchor.isConnected && this.opts.reanchor) this.anchor = this.opts.reanchor();
      if (!this.anchor || !this.anchor.isConnected) return;
      const r = this.anchor.getBoundingClientRect();
      if (!r.width && !r.height) return; // anchor hidden (scrolled away): stay where we were
      const pw = this.el.offsetWidth;
      const ph = this.el.offsetHeight;
      let left = r.right + 10;
      if (left + pw > window.innerWidth - 8) left = r.left - 10 - pw;
      left = clamp(left, 8, Math.max(8, window.innerWidth - pw - 8));
      const top = clamp(r.top - 10, 8, Math.max(8, window.innerHeight - ph - 8));
      this.el.style.transform = 'translate(' + Math.round(left) + 'px,' + Math.round(top) + 'px)';
    }
  };
  AV.Pop = Pop;

  document.addEventListener(
    'pointerdown',
    e => {
      if (!Pop.el || Pop.el.contains(e.target)) return;
      if (e.target.closest && e.target.closest('.pin')) return; // the pin's click decides
      // Canvas clicks are resolved on pointerup (they may be a pan); it closes the popover itself.
      if (e.target.closest && e.target.closest('.cv')) return;
      Pop.dismiss();
    },
    true
  );
  window.addEventListener('resize', () => Pop.reposition());

  // ---- composer ------------------------------------------------------------------------------
  AV.buildComposer = function (view, at, anchor) {
    const ta = h('textarea', {
      class: 'in',
      rows: '3',
      placeholder: t('comment.placeholder'),
      'aria-label': t('comment.placeholder')
    });
    const save = h('button', { class: 'btn is-primary', type: 'submit' }, t('comment.save'));
    const form = h(
      'form',
      {
        class: 'th th-new',
        onsubmit: async e => {
          e.preventDefault();
          const text = ta.value.trim();
          if (!text) {
            ta.focus();
            return;
          }
          save.disabled = true;
          try {
            const body = {
              screen: at.screen,
              viewport: view.viewport,
              x: Math.round(at.x * 10000) / 10000,
              y: at.y,
              text
            };
            // Whether the point was inside a pane that scrolls on its own (see Focus.offsetAt).
            if (typeof at.pane === 'boolean') body.pane = at.pane;
            // The element under the pin, so the agent can act on it without asking (older servers ignore it).
            if (at.target) body.target = at.target;
            const r = await api('POST', view.apiBase + '/comments', body);
            ta.value = '';
            Pop.close();
            if (r && r.comments) view.setComments(r.comments);
            else view.refresh();
          } catch (err) {
            save.disabled = false;
            AV.toast(AV.errText(err), 'error');
          }
        }
      },
      h(
        'div',
        { class: 'th-newhead' },
        t('comment.new'),
        h('span', { class: 'th-where' }, view.screenTitle(at.screen))
      ),
      ta,
      h(
        'div',
        { class: 'th-actions' },
        h('span', { class: 'hint' }, t('comment.hint')),
        h(
          'button',
          {
            class: 'btn is-quiet',
            type: 'button',
            onclick: () => {
              ta.value = '';
              Pop.close();
            }
          },
          t('cancel')
        ),
        save
      )
    );
    ta.addEventListener('keydown', e => {
      if (e.key === 'Enter' && (e.ctrlKey || e.metaKey)) {
        e.preventDefault();
        form.requestSubmit();
      } else if (e.key === 'Escape') {
        e.stopPropagation();
        ta.value = '';
        Pop.close();
      }
    });
    Pop.open(anchor, form, {
      label: t('comment.new'),
      keepOpen: () => ta.value.trim() !== '',
      onClose: () => view.clearDraft(),
      reanchor: () => view.draftAnchor()
    });
    ta.focus({ preventScroll: true });
  };

  // ---- thread --------------------------------------------------------------------------------
  AV.buildThread = function (view, c, keep) {
    const ro = view.readonly;
    const run = async (body, after) => {
      try {
        const r = await api('PATCH', view.apiBase + '/comments/' + encodeURIComponent(c.id), body);
        if (after) after();
        if (r && r.comments) view.setComments(r.comments);
        else view.refresh();
      } catch (err) {
        AV.toast(AV.errText(err), 'error');
      }
    };

    let armed = 0;
    const del = h(
      'button',
      {
        class: 'ibtn',
        type: 'button',
        'aria-label': t('comment.delete'),
        title: t('comment.delete'),
        onclick: async () => {
          if (!armed) {
            del.classList.add('is-danger');
            del.appendChild(h('span', null, t('comment.deleteConfirm')));
            armed = setTimeout(() => {
              armed = 0;
              del.classList.remove('is-danger');
              if (del.lastChild && del.lastChild.tagName === 'SPAN') del.lastChild.remove();
            }, 3500);
            return;
          }
          clearTimeout(armed);
          try {
            const r = await api('DELETE', view.apiBase + '/comments/' + encodeURIComponent(c.id), {});
            Pop.close();
            if (r && r.comments) view.setComments(r.comments);
            else view.refresh();
          } catch (err) {
            AV.toast(AV.errText(err), 'error');
          }
        }
      },
      icon('trash')
    );

    const resolve = h(
      'button',
      {
        class: 'btn is-quiet',
        type: 'button',
        onclick: () => run({ resolved: !c.resolved })
      },
      c.resolved ? t('comment.reopen') : [icon('check'), h('span', null, t('comment.resolve'))]
    );

    const head = h(
      'div',
      { class: 'th-head' },
      h('span', { class: 'pin is-static' + (c.resolved ? ' is-resolved' : '') }, AV.pinNo(c.id)),
      h('div', { class: 'th-by' }, h('b', null, c.author || ''), h('span', null, AV.fmtDate(c.created, true))),
      h('span', { class: 'sp' }),
      ro ? null : resolve,
      ro ? null : del,
      h(
        'button',
        { class: 'ibtn', type: 'button', 'aria-label': t('close'), title: t('close'), onclick: () => Pop.close() },
        icon('close')
      )
    );

    const parts = [head, h('p', { class: 'th-text' }, c.text || '')];
    // new → read by the agent (watch / feedback stamp `seen`) → resolved (with the agent's note)
    if (c.seen)
      parts.push(
        h('p', { class: 'th-seen' }, icon('check', 14), t('comment.stateSeen', { when: AV.fmtDate(c.seen, true) }))
      );
    else if (!c.resolved && !ro) parts.push(h('p', { class: 'th-seen is-new' }, t('comment.stateNew')));
    if (c.resolved) {
      const when = c.resolved_at ? AV.fmtDate(c.resolved_at, true) : '';
      let msg = c.resolved_note ? t('comment.resolvedNote', { note: c.resolved_note }) : t('comment.resolved');
      if (when)
        msg = c.resolved_note
          ? t('comment.resolvedAtNote', { when, note: c.resolved_note })
          : t('comment.resolvedAt', { when });
      parts.push(h('p', { class: 'th-resolved' }, icon('check', 14), msg));
    }
    const replies = Array.isArray(c.replies) ? c.replies : [];
    if (replies.length) {
      parts.push(
        h(
          'ul',
          { class: 'th-replies' },
          replies.map(r =>
            h(
              'li',
              null,
              h('div', { class: 'th-by' }, h('b', null, r.author || ''), h('span', null, AV.fmtDate(r.at, true))),
              h('p', { class: 'th-text' }, r.text || '')
            )
          )
        )
      );
    }
    if (!ro) {
      const ta = h('textarea', {
        class: 'in',
        rows: '1',
        placeholder: t('comment.reply'),
        'aria-label': t('comment.reply')
      });
      if (keep) ta.value = keep;
      const send = h('button', { class: 'btn', type: 'submit' }, t('comment.send'));
      const form = h(
        'form',
        {
          class: 'th-form',
          onsubmit: e => {
            e.preventDefault();
            const text = ta.value.trim();
            if (!text) return;
            send.disabled = true;
            run({ reply: text }, () => {
              ta.value = '';
            }).then(() => {
              send.disabled = false;
            });
          }
        },
        ta,
        send
      );
      ta.addEventListener('keydown', e => {
        if (e.key === 'Enter' && (e.ctrlKey || e.metaKey)) {
          e.preventDefault();
          form.requestSubmit();
        }
      });
      parts.push(form);
    }
    return h('div', { class: 'th', dataset: { cid: c.id } }, parts);
  };
})();
