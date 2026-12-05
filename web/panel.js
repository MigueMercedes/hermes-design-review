/* Artifacts viewer — side panel: decisions (writes the decisions file through the API), comments, info. */
(function () {
  'use strict';

  const AV = window.AV;
  const { h, clear, icon, api } = AV;
  const t = window.t;
  const TABS = ['decisions', 'comments', 'info', 'changelog'];

  /**
   * The text before the first question, as paragraphs of plain prose: the quote marks, rules and heading
   * marks of the Markdown source are not shown.
   */
  function introParagraphs(text) {
    const out = [];
    let cur = [];
    const flush = () => {
      if (cur.length) out.push(cur.join(' '));
      cur = [];
    };
    for (const raw of String(text || '').split(/\r?\n/)) {
      const line = raw
        .replace(/^\s*(>\s?)+/, '')
        .replace(/^\s*#{1,6}\s+/, '')
        .trim();
      if (!line || /^([-*_]\s*){3,}$/.test(line)) flush();
      else cur.push(line);
    }
    flush();
    return out;
  }

  function fit(ta) {
    ta._fitWidth = ta.offsetWidth;
    ta.style.height = 'auto';
    ta.style.height = Math.min(ta.scrollHeight + 2, 260) + 'px';
  }

  // A box measured before it is laid out (hidden tab, panel still building) has no width and a scrollHeight
  // of 0, which cut its text to one line. Each box is watched: it is fitted as soon as it gets (or changes) width.
  const sizeWatch =
    typeof ResizeObserver === 'function'
      ? new ResizeObserver(entries => {
          for (const e of entries) {
            const ta = e.target;
            if (ta.offsetWidth && ta.offsetWidth !== ta._fitWidth) fit(ta);
          }
        })
      : null;

  function autosize(ta) {
    if (!ta) return;
    if (sizeWatch && !ta._sizeWatched) {
      ta._sizeWatched = true;
      sizeWatch.observe(ta);
    }
    if (ta.offsetWidth) fit(ta);
    else if (!sizeWatch)
      requestAnimationFrame(() => {
        if (ta.offsetWidth) fit(ta);
      });
  }

  class Panel {
    constructor(view, el) {
      this.view = view;
      this.el = el;
      this.tab = null;
      this.items = new Map();
      this.queue = Promise.resolve();
      this.versionForm = false;
      this.onHide = () => this.flushOnHide();
      window.addEventListener('pagehide', this.onHide);

      this.tabBtns = {};
      this.counts = {};
      this.bodies = {};
      const tabs = h('div', { class: 'pn-tabs', role: 'tablist' });
      for (const name of TABS) {
        this.counts[name] = h('span', { class: 'pn-n' });
        this.tabBtns[name] = h(
          'button',
          {
            class: 'pn-tab',
            type: 'button',
            role: 'tab',
            id: 'pn-tab-' + name,
            'aria-controls': 'pn-body-' + name,
            onclick: () => view.setPanelTab(name)
          },
          t('panel.' + name),
          this.counts[name]
        );
        this.bodies[name] = h('div', {
          class: 'pn-body pn-' + name,
          role: 'tabpanel',
          id: 'pn-body-' + name,
          'aria-labelledby': 'pn-tab-' + name,
          hidden: true
        });
        tabs.appendChild(this.tabBtns[name]);
      }
      tabs.appendChild(h('span', { class: 'sp' }));
      tabs.appendChild(
        h(
          'button',
          {
            class: 'ibtn',
            type: 'button',
            'aria-label': t('panel.close'),
            title: t('panel.close'),
            onclick: () => view.setPanel(false)
          },
          icon('close')
        )
      );
      el.appendChild(tabs);
      for (const name of TABS) el.appendChild(this.bodies[name]);
      // Change notes of the open screen sit above the comment thread; the thread has its own container.
      this.notesBox = h('section', { class: 'nt-box', 'aria-label': t('notes.title'), hidden: true });
      this.cmList = h('div', { class: 'cm-list' });
      this.bodies.comments.append(this.notesBox, this.cmList);
    }

    destroy() {
      window.removeEventListener('pagehide', this.onHide);
    }

    /**
     * The page is going away (reload, tab closed) and an answer may still be waiting for its save: send it
     * now, in a request that outlives the page. No `rev`: this is the last chance, so the typed text wins.
     */
    flushOnHide() {
      const view = this.view;
      if (view.dead || !view.detail || view.readonly) return;
      for (const ref of this.items.values()) {
        if (!ref.dirty && !ref.saving) continue;
        ref.save.cancel();
        try {
          fetch(AV.url(view.apiBase + '/decisions'), {
            method: 'POST',
            keepalive: true,
            headers: { 'X-Artifacts-Token': AV.token, 'Content-Type': 'application/json' },
            body: JSON.stringify({ key: ref.key, text: ref.ta.value })
          }).catch(() => {});
        } catch (e) {
          /* nothing more can be done from a closing page */
        }
      }
    }

    setTab(name) {
      const only = this.view.isTemplate ? ['info'] : TABS;
      if (!only.includes(name)) name = only[0];
      this.tab = name;
      for (const n of TABS) {
        const on = n === name;
        this.tabBtns[n].hidden = !only.includes(n);
        this.tabBtns[n].classList.toggle('is-on', on);
        this.tabBtns[n].setAttribute('aria-selected', on ? 'true' : 'false');
        this.bodies[n].hidden = !on;
      }
      // Textareas can only be measured once their tab is visible.
      if (name === 'changelog') this.markChangesSeen();
      if (name === 'decisions') for (const ref of this.items.values()) autosize(ref.ta);
      return name;
    }

    /** Patch everything from view.detail without touching focused inputs. */
    update() {
      const d = this.view.decisions;
      const open = this.view.comments.filter(c => !c.resolved).length;
      this.counts.decisions.textContent = d && d.total ? d.answered + '/' + d.total : '';
      this.counts.comments.textContent = open || '';
      this.counts.comments.classList.toggle('is-open', open > 0);
      this.renderDecisions();
      this.renderComments();
      this.renderInfo();
      this.renderChanges();
    }

    // ---- decisions -------------------------------------------------------------------------
    renderDecisions() {
      const view = this.view;
      const d = view.decisions;
      const body = this.bodies.decisions;
      if (view.isTemplate) return;
      if (!this.decBuilt) {
        this.decBuilt = true;
        this.decTitle = h('h2', { class: 'pn-h' });
        this.decProg = h('span', { class: 'dc-prog' });
        this.decBar = h('i');
        this.decIntro = h('div', { class: 'dc-intro' });
        this.decList = h('div', { class: 'dc-list' });
        this.decOpenEmpty = h(
          'div',
          { class: 'dc-open-empty', role: 'status', hidden: true },
          h('b', null, t('dec.noOpen')),
          h('span', { class: 'hint' }, ' ' + t('dec.noOpenHint'))
        );
        this.decEmpty = h(
          'div',
          { class: 'pn-empty', hidden: true },
          h('p', null, t('dec.none')),
          h('p', { class: 'hint' }, t('dec.noneHint'))
        );
        this.decHead = h(
          'div',
          { class: 'dc-head' },
          h('div', { class: 'dc-headrow' }, this.decTitle, this.decProg),
          h('div', { class: 'dc-bar' }, this.decBar),
          this.decIntro
        );
        body.appendChild(this.decHead);
        body.appendChild(this.decEmpty);
        body.appendChild(this.decOpenEmpty);
        body.appendChild(this.decList);
        body.appendChild(this.buildReview());
      }
      const exists = !!(d && d.exists && d.items && d.items.length);
      this.decHead.hidden = !exists;
      this.decEmpty.hidden = exists;
      this.decList.hidden = !exists;
      if (exists) {
        this.decTitle.textContent = d.title || t('panel.decisions');
        this.decProg.textContent = t('dec.progress', { a: d.answered, n: d.total });
        this.decBar.style.width = (d.total ? (d.answered / d.total) * 100 : 0) + '%';
        this.decHead.classList.toggle('is-done', d.total > 0 && d.answered >= d.total);
        // `intro_text` is the server's plain version; a server without it only sends the Markdown `intro`.
        const intro = introParagraphs(d.intro_text != null ? d.intro_text : d.intro);
        clear(this.decIntro);
        for (const para of intro) this.decIntro.appendChild(h('p', null, AV.inlineMd(para, true)));
        this.decIntro.hidden = !intro.length;
        const seen = new Set();
        const lanes = new Map(); // container → elements it must hold, in order
        const lane = c => lanes.get(c) || lanes.set(c, []).get(c);
        // Only what is still pending: a decision already answered and sent leaves the panel (it lives in the
        // «Resueltas» section of the file and in «What changed in vN»). One whose written answer still
        // waits for the agent's reply stays, so nothing the reviewer wrote goes unanswered.
        const waiting = new Set(d.needs_reply || []);
        d.items.forEach((it, i) => {
          if (it.round && !waiting.has(it.key)) return;
          const id = seen.has(it.key) ? it.key + '#' + i : it.key;
          seen.add(id);
          let ref = this.items.get(id);
          if (!ref) {
            ref = this.buildItem(it);
            this.items.set(id, ref);
          }
          this.patchItem(ref, it);
          lane(this.decList).push(ref.el);
        });
        for (const [id, ref] of this.items) {
          if (!seen.has(id)) {
            ref.el.remove();
            this.items.delete(id);
          }
        }
        for (const [box, els] of lanes) {
          els.forEach((el, i) => {
            if (box.children[i] !== el) box.insertBefore(el, box.children[i] || null);
          });
        }
        const hasRounds = (d.rounds || []).length > 0;
        const noOpen = hasRounds && !d.open_total;
        this.decOpenEmpty.hidden = !noOpen;
        this.decHead.hidden = noOpen; // no «0 of 0» bar: there is nothing to answer
      }
      this.patchReview();
    }

    /** «What changed in vN»: screens the version touched, with the decision behind each, and the agent's replies. */
    renderChanges() {
      const c = this.view.changes;
      if (this.view.isTemplate) return;
      if (!this.chBox) {
        this.chBox = h('section', { class: 'ch' });
        this.bodies.changelog.appendChild(this.chBox);
      }
      const box = this.chBox;
      // Dot on the tab while this version's changes have not been opened yet (stored per artifact).
      const unseen =
        !!c && (this.view.detail.artifact || {}).status === 'review' && this.view.stored.seenChanges !== c.version;
      this.counts.changelog.textContent = unseen ? '●' : '';
      this.counts.changelog.classList.toggle('is-open', unseen);
      this.tabBtns.changelog.title = unseen ? t('changes.unseen') : '';
      if (this.tab === 'changelog' && unseen) this.markChangesSeen();
      clear(box);
      if (!c) {
        const single = (this.view.detail.versions || []).length <= 1;
        box.appendChild(h('p', { class: 'hint' }, t(single ? 'changes.first' : 'changes.unrecorded')));
        return;
      }
      box.appendChild(h('h3', null, t('changes.title', { n: c.version })));
      const screens = c.screens || [];
      if (screens.length) {
        const ul = h('ul', null);
        for (const s of screens) {
          const known = this.view.screens.find(x => x.key === s.file);
          const name = known ? (known.label ? known.label + ' · ' : '') + (known.title || s.file) : s.file;
          const who = (s.because || []).map(b => b.key).join(', ');
          const head =
            known && s.kind !== 'removed'
              ? h('button', { class: 'ch-screen', type: 'button', onclick: () => this.view.openFocus(s.file) }, name)
              : h('b', null, name);
          ul.appendChild(
            h(
              'li',
              null,
              head,
              s.kind === 'removed'
                ? ' (' + t('changes.removed') + ')'
                : s.kind === 'new'
                  ? ' · ' + t('changes.tagNew')
                  : '',
              h('span', { class: 'ch-why' }, who ? t('changes.because', { keys: who }) : t('changes.noCause'))
            )
          );
        }
        box.appendChild(ul);
      } else {
        box.appendChild(h('p', { class: 'hint' }, t('changes.none')));
      }
      const resolved = c.resolved || [];
      if (resolved.length) {
        box.appendChild(h('b', { class: 'hint' }, t('changes.resolved')));
        const ul = h('ul', { class: 'ch-resolved' });
        for (const r of resolved) {
          ul.appendChild(
            h(
              'li',
              null,
              h('b', null, r.key + ' · ' + r.title + ': '),
              r.answer || '',
              r.text ? h('span', { class: 'ch-why' }, (r.status ? this.replyWord(r.status) + ': ' : '') + r.text) : null
            )
          );
        }
        box.appendChild(ul);
      }
      const replies = (c.replies || []).filter(r => !resolved.some(x => x.key === r.key));
      if (replies.length) {
        box.appendChild(h('b', { class: 'hint' }, t('changes.replies')));
        const ul = h('ul', null);
        for (const r of replies)
          ul.appendChild(h('li', null, h('b', null, r.key + ' · ' + this.replyWord(r.status) + ': '), r.text));
        box.appendChild(ul);
      }
    }

    markChangesSeen() {
      const c = this.view.changes;
      if (!c || this.view.stored.seenChanges === c.version) return;
      this.view.stored.seenChanges = c.version;
      AV.store.set('view:' + this.view.path, this.view.stored);
      this.counts.changelog.textContent = '';
      this.counts.changelog.classList.remove('is-open');
      this.tabBtns.changelog.title = '';
    }

    replyWord(status) {
      return t(
        status === 'done'
          ? 'dec.agentDone'
          : status === 'no_fit'
            ? 'dec.agentNoFit'
            : status === 'explained'
              ? 'dec.agentExplained'
              : 'dec.agentNotDone'
      );
    }

    buildItem(it) {
      const ref = { key: it.key, item: it, dirty: false, saving: false, base: it.text || '', opts: [] };
      ref.title = h('h3', { class: 'dc-title' });
      ref.done = h('span', { class: 'dc-done', title: t('dec.answered'), hidden: true }, icon('check', 14));
      ref.ctx = h('p', { class: 'dc-ctx' });
      ref.optBox = h('div', { class: 'dc-opts' });
      ref.ta = h('textarea', {
        class: 'in dc-ta',
        rows: '1',
        placeholder: t('dec.write'),
        'aria-label': t('dec.writeFor', { key: it.key })
      });
      ref.status = h('span', { class: 'dc-status', 'aria-live': 'polite' });
      ref.write = h('div', { class: 'dc-write' }, ref.ta, ref.status);
      ref.reply = h('div', { class: 'dc-replies', hidden: true });
      ref.el = h(
        'section',
        { class: 'dc-item', dataset: { key: it.key } },
        h('header', { class: 'dc-h' }, h('span', { class: 'dc-key' }, it.key), ref.title, ref.done),
        ref.ctx,
        ref.optBox,
        ref.write,
        ref.reply
      );
      ref.save = AV.debounce(() => this.saveText(ref), 800);
      ref.ta.addEventListener('input', () => {
        ref.dirty = true;
        ref.status.textContent = '';
        ref.status.className = 'dc-status';
        autosize(ref.ta);
        ref.save();
      });
      ref.ta.addEventListener('blur', () => {
        if (ref.dirty) ref.save.flush();
      });
      return ref;
    }

    patchItem(ref, it) {
      const ro = this.view.readonly;
      ref.item = it;
      ref.title.textContent = it.title || '';
      ref.el.classList.toggle('is-answered', !!it.answered);
      ref.done.hidden = !it.answered;
      clear(ref.ctx).appendChild(AV.inlineMd(it.context || ''));
      ref.ctx.hidden = !it.context;

      const options = it.options || [];
      if (ref.opts.length !== options.length) {
        clear(ref.optBox);
        ref.opts = options.map((o, i) => {
          const label = h('b', { class: 'dc-olabel' });
          const text = h('span', { class: 'dc-otext' });
          const btn = h(
            'button',
            {
              class: 'dc-opt',
              type: 'button',
              onclick: () => this.toggleOption(ref, i)
            },
            h('span', { class: 'dc-box' }, icon('check', 14)),
            h('span', { class: 'dc-obody' }, label, text)
          );
          ref.optBox.appendChild(btn);
          return { btn, label, text };
        });
      }
      options.forEach((o, i) => {
        const r = ref.opts[i];
        r.label.textContent = o.label || '';
        r.label.hidden = !o.label;
        clear(r.text).appendChild(AV.inlineMd(o.text || ''));
        r.btn.classList.toggle('is-on', !!o.checked);
        r.btn.classList.toggle('is-rec', /^recom/i.test(o.label || ''));
        r.btn.setAttribute('aria-pressed', o.checked ? 'true' : 'false');
        r.btn.disabled = ro;
      });
      ref.optBox.hidden = !options.length;

      // The agent's reply to a written answer (done / not done / does not fit): never a silent change.
      clear(ref.reply);
      const replies = it.replies || [];
      for (const r of replies) {
        ref.reply.appendChild(
          h(
            'div',
            { class: 'dc-reply' + (r.status === 'done' ? '' : ' is-no') },
            h('b', null, t('dec.agentSays', { what: this.replyWord(r.status) })),
            r.text
          )
        );
      }
      if (!replies.length && it.round && it.has_text && (it.text || '').trim()) {
        ref.reply.appendChild(h('div', { class: 'dc-reply is-wait' }, t('dec.agentPending')));
      }
      ref.reply.hidden = !ref.reply.childNodes.length;

      ref.write.hidden = !it.has_text || (ro && !it.text);
      ref.ta.readOnly = ro;
      // While a save is on its way the box holds what was sent: only the result of that save may replace it.
      if (!ref.dirty && !ref.saving) {
        ref.base = it.text || '';
        if (document.activeElement !== ref.ta && ref.ta.value !== ref.base) ref.ta.value = ref.base;
      }
      autosize(ref.ta);
    }

    toggleOption(ref, i) {
      if (this.view.readonly) return;
      const mine = ref.item.options[i];
      const want = !mine.checked;
      // Optimistic: the answer shows at once; the server reply (or a failure) settles it.
      ref.opts.forEach((r, j) => {
        const on = j === i ? want : want ? false : r.btn.classList.contains('is-on');
        r.btn.classList.toggle('is-on', on);
        r.btn.setAttribute('aria-pressed', on ? 'true' : 'false');
      });
      // After a conflict the option is looked up again at the same place, and it must still be the one that
      // was clicked: an option added or removed above it would otherwise send the click to another answer.
      const same = fresh => {
        const o = fresh.options && fresh.options[i];
        return o && (o.label || '') === (mine.label || '') && (o.text || '') === (mine.text || '') ? o : null;
      };
      this.post(
        {
          key: ref.key,
          option_index: i,
          checked: want,
          expected_label: mine.label || '',
          expected_text: mine.text || ''
        },
        {
          retry: fresh => !!same(fresh) && same(fresh).checked !== want,
          done: fresh => !!same(fresh) && same(fresh).checked === want
        }
      ).then(res => {
        if (res === 'conflict') AV.toast(t('dec.reloaded'));
      });
    }

    async saveText(ref) {
      if (!ref.dirty || this.view.readonly) return;
      ref.dirty = false;
      ref.saving = true;
      const sent = ref.ta.value;
      const base = ref.base;
      ref.status.className = 'dc-status';
      ref.status.textContent = t('dec.saving');
      const res = await this.post(
        { key: ref.key, text: sent },
        {
          retry: fresh => (fresh.text || '') === base,
          done: fresh => (fresh.text || '') === sent
        }
      );
      ref.saving = false;
      if (res === 'ok') {
        ref.base = ref.item.text || '';
        if (!ref.dirty) {
          ref.status.textContent = t('dec.saved');
          this.patchItem(ref, ref.item); // now the box may follow the file again
        }
      } else {
        ref.dirty = true; // keep what was typed; the next edit tries again
        ref.status.className = 'dc-status is-warn';
        ref.status.textContent = res === 'conflict' ? t('dec.conflict') : t('dec.notSaved');
      }
    }

    /**
     * Decision writes go one at a time so each carries the latest `rev`. After a conflict, `on.retry(fresh)`
     * says whether the write can be sent again over the block as the file has it now, and `on.done(fresh)`
     * whether the file already says what was asked.
     */
    post(body, on) {
      const run = this.queue.then(() => this.send(body, on, 0));
      this.queue = run.catch(() => {});
      return run;
    }

    async send(body, on, attempt) {
      const view = this.view;
      try {
        const r = await api('POST', view.apiBase + '/decisions', Object.assign({ rev: view.decisions.rev }, body));
        view.setDecisions(r.decisions);
        return 'ok';
      } catch (e) {
        if (e.status === 409 && e.data && e.data.decisions) {
          view.setDecisions(e.data.decisions);
          const fresh = (e.data.decisions.items || []).find(x => x.key === body.key);
          if (!fresh) return 'conflict';
          if (attempt === 0 && on.retry(fresh)) return this.send(body, on, 1);
          return on.done(fresh) ? 'ok' : 'conflict';
        }
        AV.toast(AV.errText(e), 'error');
        if (!view.dead) this.renderDecisions(); // drop the optimistic state
        return 'error';
      }
    }

    // ---- review ----------------------------------------------------------------------------
    buildReview() {
      this.rvCurrent = h('div', { class: 'rv-current', hidden: true });
      this.rvNote = h('textarea', {
        class: 'in',
        rows: '2',
        placeholder: t('review.note'),
        'aria-label': t('review.note'),
        oninput: () => autosize(this.rvNote)
      });
      this.rvHint = h('p', { class: 'hint' });
      // Two ways out, like a design chat: send changes (a new version comes back) or approve what you see.
      // Nobody is told until one of them is pressed. The old «proceed» (apply unseen changes and move on)
      // is no longer offered: approving must mean the reviewer saw the final design.
      this.rvBtns = {};
      const mk = (outcome, cls) => {
        this.rvBtns[outcome] = h(
          'button',
          {
            class: 'btn ' + cls,
            type: 'button',
            title: t('review.' + outcome + 'Hint'),
            onclick: () => this.sendReview(outcome)
          },
          h('span', null, t('review.' + outcome))
        );
        return this.rvBtns[outcome];
      };
      this.rvSent = h('p', { class: 'hint rv-sent', hidden: true });
      this.rvForm = h(
        'div',
        { class: 'rv-form' },
        this.rvNote,
        this.rvHint,
        h('div', { class: 'rv-actions' }, mk('revise', ''), mk('approved', '')),
        this.rvSent
      );
      this.rv = h(
        'section',
        { class: 'rv' },
        h('h3', { class: 'pn-h' }, t('review.title')),
        this.rvCurrent,
        this.rvForm
      );
      return this.rv;
    }

    patchReview() {
      const view = this.view;
      const r = view.artifact.review;
      const d = view.decisions;
      this.rvForm.hidden = view.readonly;
      this.rv.hidden = view.readonly && !r;
      clear(this.rvCurrent);
      this.rvCurrent.hidden = !r;
      if (r) {
        this.rvCurrent.appendChild(
          h(
            'div',
            { class: 'rv-verdict' },
            AV.statusChip(r.verdict === 'approved' || r.verdict === 'proceed' ? 'approved' : 'changes'),
            h('span', { class: 'rv-outcome' }, t('review.' + (r.verdict === 'changes' ? 'revise' : r.verdict))),
            h('span', { class: 'hint' }, [r.author, AV.fmtDate(r.at, true)].filter(Boolean).join(', '))
          )
        );
        if (r.note) this.rvCurrent.appendChild(h('p', { class: 'rv-note' }, r.note));
      }
      const left = d && d.total ? d.total - d.answered : 0;
      // Missing answers are only a warning: the buttons still send. All answered: suggest sending.
      const ready = !!(d && d.total) && left === 0;
      const openComments = view.comments.filter(c => !c.resolved).length;
      const hints = [
        left > 0 ? t('review.unanswered', { n: left }) : ready ? t('review.ready') : '',
        openComments > 0 ? t('review.approvePending') : ''
      ].filter(Boolean);
      this.rvHint.textContent = hints.join(' ');
      this.rvHint.hidden = !hints.length;
      this.rvForm.classList.toggle('is-ready', ready);
      this.showSent();
      for (const [outcome, btn] of Object.entries(this.rvBtns)) {
        const label = t('review.' + outcome);
        btn.firstChild.textContent = left > 0 ? label + ' · ' + t('review.missing', { n: left }) : label;
      }
    }

    showSent() {
      const m = this.view.rvSentMsg;
      this.rvSent.textContent = m ? m.text : '';
      this.rvSent.hidden = !m;
      this.rvSent.classList.toggle('is-error', !!(m && m.error));
    }

    // The outcome of the delivery of one submission (from the response or from the "delivery" event).
    showDelivery(sub, fromResponse) {
      const view = this.view;
      (view.rvDelivered = view.rvDelivered || {})[sub.id] = sub;
      if (!fromResponse && view.rvPendingId !== sub.id) return; // not the press this panel is waiting for
      view.rvPendingId = null;
      // A fenced viewer (started by an agent inside a kanban worker) leaves the card to that agent: not an error.
      const fenced = (sub.delivery || []).filter(x => !x.ok && x.fenced);
      const failed = (sub.delivery || []).filter(x => !x.ok && !x.fenced);
      // A command that had nobody to wake (no live session) is neither a failure nor a delivery.
      const skipped = (sub.delivery || []).filter(x => x.ok && x.skipped);
      const via = (sub.delivery || []).filter(x => x.ok && !x.skipped).map(x => x.channel);
      let msg = t('review.sent', { what: t('review.' + (sub.outcome === 'changes' ? 'revise' : sub.outcome)) });
      if (fenced.length) msg += ' ' + t('review.cardByAgent');
      if (failed.length)
        msg += ' ' + failed.map(x => t('review.deliveryFailed', { via: x.channel, why: x.detail })).join(' ');
      else if (fenced.length) {
        /* said above */
      } else if (via.length) msg += ' ' + t('review.deliveredVia', { via: via.join(', ') });
      else if (skipped.length) msg += ' ' + t('review.notWoken');
      else msg += ' ' + t('review.inboxOnly');
      // kept on the view: a live update can rebuild the panel before this returns
      view.rvSentMsg = { text: msg, error: failed.length > 0 };
      this.showSent();
      AV.toast(msg, failed.length ? 'error' : undefined);
    }

    setSending(on) {
      for (const btn of Object.values(this.rvBtns)) btn.disabled = on;
    }

    async sendReview(verdict) {
      const view = this.view;
      this.setSending(true);
      // A decision answer still being typed must reach the file before the snapshot is taken.
      for (const ref of this.items.values()) if (ref.dirty) ref.save.flush();
      await this.queue;
      try {
        const r = await api('POST', view.apiBase + '/review', { verdict, note: this.rvNote.value.trim() });
        this.rvNote.value = '';
        autosize(this.rvNote);
        view.setDetail(r);
        // The server answers as soon as the submission is saved and delivers in the background; the result
        // arrives as a "delivery" event (it may even have arrived before this response).
        const sub = r.submission || { delivery: [] };
        const done = (view.rvDelivered || {})[sub.id];
        if (sub.pending && !done) {
          view.rvSentMsg = {
            text: t('review.sent', { what: t('review.' + verdict) }) + ' ' + t('review.delivering'),
            error: false
          };
          view.rvPendingId = sub.id;
          this.showSent();
          AV.toast(view.rvSentMsg.text);
        } else this.showDelivery(done || sub, true);
      } catch (e) {
        AV.toast(AV.errText(e), 'error');
      } finally {
        this.setSending(false);
      }
    }

    /** "Changes on this screen": the notes of the screen open in focus mode or selected on the canvas. */
    renderNotes() {
      const view = this.view;
      if (view.isTemplate) return;
      const s = view.screenByKey(view.currentKey());
      const notes = (s && s.notes) || [];
      clear(this.notesBox);
      this.notesBox.hidden = !s;
      if (!s) return;
      this.notesBox.append(
        h(
          'h2',
          { class: 'pn-h nt-h' },
          t('notes.title'),
          notes.length ? h('span', { class: 'pn-n' }, ' ' + notes.length) : null
        ),
        s.label || s.title ? h('p', { class: 'nt-for' }, (s.label ? s.label + ' · ' : '') + (s.title || s.key)) : null,
        notes.length ? AV.notesList(notes) : h('p', { class: 'hint' }, t('notes.none'))
      );
    }

    // ---- comments --------------------------------------------------------------------------
    renderComments() {
      const view = this.view;
      const body = this.cmList;
      if (view.isTemplate) return;
      this.renderNotes();
      clear(body);
      const all = view.comments;
      if (!all.length) {
        body.appendChild(
          h(
            'div',
            { class: 'pn-empty' },
            h('p', null, t('comments.none')),
            view.readonly ? null : h('p', { class: 'hint' }, t('comments.noneHint')),
            view.readonly
              ? null
              : h(
                  'button',
                  { class: 'btn', type: 'button', onclick: () => view.setCommentMode(true) },
                  icon('comment'),
                  h('span', null, t('top.comment'))
                )
          )
        );
        return;
      }
      const resolved = all.filter(c => c.resolved).length;
      const tools = h(
        'div',
        { class: 'cm-tools' },
        h('span', { class: 'hint' }, t('comments.summary', { open: all.length - resolved, n: all.length }))
      );
      if (resolved) {
        const cb = h('input', {
          type: 'checkbox',
          checked: view.hideResolved,
          onchange: () => view.setHideResolved(cb.checked)
        });
        tools.appendChild(h('label', { class: 'check' }, cb, t('comments.hideResolved')));
      }
      body.appendChild(tools);

      const known = new Set(view.allScreens.map(s => s.key));
      const groups = view.allScreens.map(s => ({ key: s.key, label: s.label, title: s.title }));
      const orphan = all.filter(c => !known.has(c.screen));
      if (orphan.length) {
        for (const k of new Set(orphan.map(c => c.screen))) groups.push({ key: k, label: '?', title: k, gone: true });
      }
      for (const g of groups) {
        let list = all.filter(c => c.screen === g.key);
        if (view.hideResolved) list = list.filter(c => !c.resolved);
        if (!list.length) continue;
        list.sort((a, b) => a.resolved - b.resolved || parseInt(AV.pinNo(a.id), 10) - parseInt(AV.pinNo(b.id), 10));
        body.appendChild(
          h(
            'section',
            { class: 'cm-group' },
            h(
              'h3',
              { class: 'cm-h' },
              h('span', { class: 'fr-badge' }, g.label || '•'),
              h('span', null, g.title || g.key),
              g.gone ? h('span', { class: 'fr-tag' }, t('comments.screenGone')) : null
            ),
            h(
              'ul',
              { class: 'cm-list' },
              list.map(c => {
                const n = (c.replies || []).length;
                return h(
                  'li',
                  null,
                  h(
                    'button',
                    {
                      class: 'cm' + (c.resolved ? ' is-resolved' : ''),
                      type: 'button',
                      disabled: !!g.gone,
                      onclick: () => view.jumpToComment(c.id)
                    },
                    h('span', { class: 'pin is-static' + (c.resolved ? ' is-resolved' : '') }, AV.pinNo(c.id)),
                    h(
                      'span',
                      { class: 'cm-body' },
                      h('span', { class: 'cm-text' }, c.text || ''),
                      h(
                        'span',
                        { class: 'cm-meta' },
                        h('span', null, c.author || ''),
                        h('span', null, AV.fmtDate(c.created)),
                        h(
                          'span',
                          { class: 'cm-vp', title: t('viewport.' + (c.viewport === 'mobile' ? 'mobile' : 'desktop')) },
                          icon(c.viewport === 'mobile' ? 'mobile' : 'desktop', 13)
                        ),
                        n ? h('span', null, t('comments.replies', { n })) : null,
                        c.resolved ? h('span', { class: 'cm-res' }, t('comment.resolved')) : null
                      )
                    )
                  )
                );
              })
            )
          )
        );
      }
    }

    // ---- info ------------------------------------------------------------------------------
    /** The kanban card that asked for this artifact: shown with a way to unlink it, or two fields to link one. */
    cardField(a, links, ro) {
      const view = this.view;
      if (a.kanban) {
        return [
          h('code', null, a.kanban.board + ' / ' + a.kanban.task_id),
          links.kanban
            ? h(
                'a',
                { class: 'lnk', href: links.kanban, target: '_blank', rel: 'noopener' },
                t('info.openBoard'),
                icon('external', 13)
              )
            : null,
          ro
            ? null
            : h(
                'button',
                {
                  class: 'btn is-quiet if-unlink',
                  type: 'button',
                  title: t('info.unlinkHint'),
                  onclick: async e => {
                    e.currentTarget.disabled = true;
                    await view.patchArtifact({ kanban: null }, t('info.cardUnlinked'));
                    if (!view.dead) this.renderInfo(true);
                  }
                },
                t('info.unlink')
              )
        ];
      }
      if (ro) return h('span', { class: 'hint' }, t('info.noCard'));
      const board = h('input', {
        class: 'in',
        type: 'text',
        name: 'board',
        maxlength: '80',
        placeholder: t('info.boardPh'),
        'aria-label': t('info.boardPh'),
        autocomplete: 'off',
        spellcheck: 'false',
        autocapitalize: 'off'
      });
      const task = h('input', {
        class: 'in',
        type: 'text',
        name: 'task',
        maxlength: '80',
        placeholder: t('info.cardPh'),
        'aria-label': t('info.cardPh'),
        autocomplete: 'off',
        spellcheck: 'false',
        autocapitalize: 'off'
      });
      const save = h('button', { class: 'btn', type: 'submit', disabled: true }, t('info.link'));
      const sync = () => {
        save.disabled = !board.value.trim() || !task.value.trim();
      };
      board.addEventListener('input', sync);
      task.addEventListener('input', sync);
      const form = h(
        'form',
        {
          class: 'if-card',
          onsubmit: async e => {
            e.preventDefault();
            const kanban = { board: board.value.trim(), task_id: task.value.trim() };
            if (!kanban.board || !kanban.task_id) return;
            save.disabled = true;
            const ok = await view.patchArtifact({ kanban }, t('info.cardLinked'));
            if (view.dead) return;
            if (ok) this.renderInfo(true);
            else sync();
          }
        },
        board,
        task,
        save
      );
      for (const el of [board, task]) {
        el.addEventListener('keydown', e => {
          if (e.key !== 'Escape') return;
          e.stopPropagation();
          el.blur();
        });
      }
      return [form, h('span', { class: 'hint if-cardhint' }, t('info.cardHint'))];
    }

    /**
     * Rebuilt from scratch on every change, except while a field in it is being typed in (the title, a card,
     * a version label): then it waits until the field is left. `force` rebuilds anyway.
     */
    renderInfo(force) {
      const view = this.view;
      const body = this.bodies.info;
      const active = document.activeElement;
      if (!force && active && body.contains(active) && active.tagName === 'INPUT') {
        if (!this.infoStale) {
          this.infoStale = true;
          active.addEventListener(
            'blur',
            () => {
              // Wait for the click or Tab that took the focus away to land first.
              setTimeout(() => {
                if (!this.infoStale || view.dead) return;
                this.infoStale = false; // if another field of the tab has the focus now, wait for that one
                this.renderInfo();
              }, 0);
            },
            { once: true }
          );
        }
        return;
      }
      this.infoStale = false;
      const a = view.artifact;
      const ro = view.readonly;
      const links = view.detail.links || {};
      const row = (label, ...value) => h('div', { class: 'if-row' }, h('dt', null, label), h('dd', null, value));
      clear(body);

      const share = links.self || location.origin + AV.unbase(location.pathname); // never the frame token
      const dl = h('dl', { class: 'if' });
      if (!ro) {
        const input = h('input', {
          class: 'in if-title',
          type: 'text',
          maxlength: '120',
          value: a.title || '',
          'aria-label': t('info.title'),
          title: t('info.titleHint'),
          autocomplete: 'off',
          spellcheck: 'false'
        });
        const commit = () => {
          const v = input.value.trim();
          if (!v) input.value = a.title || '';
          else if (v !== (a.title || '')) view.renameTo(v);
        };
        input.addEventListener('blur', commit);
        input.addEventListener('keydown', e => {
          if (e.key === 'Enter') {
            e.preventDefault();
            input.blur();
          } else if (e.key === 'Escape') {
            e.stopPropagation();
            input.value = a.title || '';
            input.blur();
          }
        });
        dl.appendChild(row(t('info.title'), input));
      }
      if (view.isTemplate) {
        dl.appendChild(row(t('info.status'), h('span', { class: 'chip st-template' }, t('status.template'))));
      } else {
        dl.appendChild(row(t('info.status'), AV.statusChip(a.status)));
      }
      dl.appendChild(row(t('info.project'), a.project || '—'));
      if (a.created) dl.appendChild(row(t('info.created'), AV.fmtDate(a.created)));
      if (a.updated) dl.appendChild(row(t('info.updated'), AV.fmtDate(a.updated, true)));
      dl.appendChild(
        row(
          t('info.path'),
          h(
            'span',
            { class: 'if-copy' },
            h('code', null, a.path || ''),
            h(
              'button',
              {
                class: 'ibtn',
                type: 'button',
                'aria-label': t('info.copyPath'),
                title: t('info.copyPath'),
                onclick: () => AV.copyText(a.path || '')
              },
              icon('copy')
            )
          )
        )
      );
      if (!view.isTemplate) {
        dl.appendChild(row(t('info.card'), this.cardField(a, links, ro)));
        const tp = a.template && a.template.project;
        dl.appendChild(
          row(
            t('info.template'),
            tp
              ? h('a', { class: 'lnk', href: '/t/' + encodeURIComponent(tp), 'data-link': '' }, tp)
              : h('span', { class: 'hint' }, t('info.noTemplate'))
          )
        );
      }
      dl.appendChild(
        row(
          t('info.share'),
          h(
            'span',
            { class: 'if-copy' },
            h('code', null, share),
            h(
              'button',
              {
                class: 'ibtn',
                type: 'button',
                'aria-label': t('info.copyLink'),
                title: t('info.copyLink'),
                onclick: () => AV.copyText(share)
              },
              icon('copy')
            )
          )
        )
      );
      body.appendChild(dl);
      if (view.isTemplate) {
        // Where each frozen screen came from (the frame labels on the canvas carry the same as a tooltip).
        const list = h('ul', { class: 'tpl-screens' });
        for (const s of view.screens) {
          const info = view.templateInfo(s.key) || {};
          list.appendChild(
            h(
              'li',
              null,
              h(
                'button',
                { class: 'ver', type: 'button', onclick: () => view.openFocus(s.key) },
                h('span', { class: 'fr-badge' }, s.label || '•'),
                h('span', { class: 'ver-n' }, s.title || s.key),
                h('span', { class: 'ver-meta' }, info.captured ? AV.fmtDate(info.captured) : '')
              ),
              info.source
                ? h('code', { class: 'tpl-src', title: t('tpl.source', { url: info.source }) }, info.source)
                : null
            )
          );
        }
        body.appendChild(
          h(
            'section',
            { class: 'if-sec' },
            h('h3', { class: 'pn-h' }, t('tpl.screens')),
            list,
            h('p', { class: 'hint' }, t('info.templateNote'), ' ', h('code', null, 'hermes artifacts template capture'))
          )
        );
        return;
      }

      // versions
      const versions = view.detail.versions || [];
      const list = h('ul', { class: 'ver-list' });
      const item = (n, label, meta, chip) =>
        h(
          'li',
          null,
          h(
            'button',
            {
              class: 'ver' + (view.version === n ? ' is-on' : ''),
              type: 'button',
              'aria-current': view.version === n ? 'true' : null,
              onclick: () => view.setVersion(n)
            },
            h('span', { class: 'ver-n' }, label),
            h('span', { class: 'ver-meta' }, meta),
            chip
          )
        );
      list.appendChild(item(null, t('version.current'), '', null));
      for (const v of versions.slice().reverse()) {
        list.appendChild(
          item(
            v.n,
            t('version.n', { n: v.n }),
            [AV.fmtDate(v.at, true), v.label].filter(Boolean).join(' — '),
            v.status ? AV.statusChip(v.status) : null
          )
        );
      }
      const sec = h('section', { class: 'if-sec' }, h('h3', { class: 'pn-h' }, t('info.versions')), list);
      if (view.version == null) {
        if (this.versionForm) {
          const input = h('input', {
            class: 'in',
            type: 'text',
            maxlength: '80',
            placeholder: t('version.labelPh'),
            'aria-label': t('version.labelPh')
          });
          const save = h('button', { class: 'btn is-primary', type: 'submit' }, t('version.save'));
          const form = h(
            'form',
            {
              class: 'ver-form',
              onsubmit: async e => {
                e.preventDefault();
                save.disabled = true;
                try {
                  const r = await api('POST', view.apiBase + '/versions', { label: input.value.trim() });
                  this.versionForm = false;
                  view.setVersions(r.versions || []);
                  this.renderInfo(true);
                  AV.toast(t('version.saved'));
                } catch (err) {
                  save.disabled = false;
                  AV.toast(AV.errText(err), 'error');
                }
              }
            },
            input,
            h(
              'button',
              {
                class: 'btn is-quiet',
                type: 'button',
                onclick: () => {
                  this.versionForm = false;
                  this.renderInfo(true);
                }
              },
              t('cancel')
            ),
            save
          );
          input.addEventListener('keydown', e => {
            if (e.key === 'Escape') {
              e.stopPropagation();
              this.versionForm = false;
              this.renderInfo(true);
            }
          });
          sec.appendChild(form);
          requestAnimationFrame(() => input.focus());
        } else {
          sec.appendChild(
            h(
              'button',
              {
                class: 'btn',
                type: 'button',
                onclick: () => {
                  this.versionForm = true;
                  this.renderInfo();
                }
              },
              icon('plus'),
              h('span', null, t('version.save'))
            )
          );
        }
      }
      body.appendChild(sec);

      if (!view.readonly && Object.keys(view.layout || {}).length) {
        body.appendChild(
          h(
            'section',
            { class: 'if-sec' },
            h('h3', { class: 'pn-h' }, t('info.layout')),
            h('p', { class: 'hint' }, t('info.layoutNote')),
            h(
              'button',
              { class: 'btn', type: 'button', onclick: () => view.resetLayout() },
              icon('reset'),
              h('span', null, t('info.resetLayout'))
            )
          )
        );
      }
    }
  }

  AV.Panel = Panel;
})();
