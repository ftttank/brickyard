/* brickyard console: a view over the family's files. All state comes from GET /api/state;
   every button is one POST that writes through the existing modules. No framework, no CDN. */
'use strict';

const $ =(sel, el = document) => el.querySelector(sel);
const S = { state: null, now: Date.now() / 1000, sig: {}, attachInst: null, attachSig: '', flash: null, busy: false,
  steps: {}, openSteps: new Set(), openAudit: new Set(), openMsgs: new Set(), openCards: new Set(), more: { done: [] } };

// ------------------------------------------------------------------ utils
function esc(s) {
  return String(s == null ? '' : s).replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
}
// R8918 (the user, R8914): which <details> is open is page state, kept here and nowhere else: data-k -> open, only
// for the ones the user set unlike their default (the toggle listener). A redraw writes it into the html (fold), so
// the new html is already right and a patch (morph) just follows it: no patch rule keeps or restores `open`, and a
// node idiomorph reuses for another block takes that block's state. Every <details> a redraw draws gets fold(key,
// default open) with a key fixed to what it shows (card + message + block), never to its position.
const FOLD = new Map();
function fold(k, def) {
  const o = FOLD.has(k) ? FOLD.get(k) : !!def;
  return ` data-k="${esc(k)}"${def ? ' data-kd="1"' : ''}${o ? ' open' : ''}`;
}
// R17054: a finger is the main pointer (a phone, a tablet). Its keyboard has no Shift+Enter, so Enter is a new line in
// a text box there and the button sends (isSubmitKey); the placeholders then do not speak of Enter (noEnter).
const TOUCH = typeof matchMedia === 'function' && matchMedia('(hover: none) and (pointer: coarse)').matches;
function noEnter(s) { return TOUCH ? s.replace(/ ?\(Enter (?:sends|submits), Shift\+Enter new line\)/, '').replace('(Enter sends; ', '(') : s; }
function ticks(s) {   // `code` spans in server text (already escaped first)
  return esc(s).replace(/`([^`]+)`/g, '<code>$1</code>');
}
// Agent text (results, notes, questions, replies) is markdown: render pipe tables, **bold** and `code` (board R198).
// Everything is escaped first; only tags made here are inserted. Other lines stay as text (pre-wrap keeps breaks).
function mdInline(s) {
  return cardLinks(ticks(s).replace(/\*\*([^*]+)\*\*/g, '<b>$1</b>'));
}
// R4160: a card id in agent text (R477, N479 … same set as board.ITEM_ID_RE) opens that card in the card drawer:
// a notice's "see R477" reaches a card the Tasks column does not list (one an agent posted to itself). Runs on
// escaped html; not after '/', '#', '=', '.', '-' or a word char, so ids inside urls and file names stay text.
// R13077 (the user, R13074): ids are each board's own sequence (every board counts from 1), so a card of another
// family is written `<family>:R123` (other-family:R6986) and opens on that family's board; a bare id is a card
// of the board the text was written on: this page's family, or LINK_FAM while the drawer draws another family's card.
// A prefix that is no family the picker knows (`note:R12`) is text and the id stays bare.
const CARD_ID = /(?<![\w/#=.\-:])(?<!\]\()(?:([A-Za-z0-9][\w-]*):)?([RDCPNI]\d+)\b/g;   // not a markdown link's target either
let LINK_FAM = '';
function knownFam(f) {
  const fams = (S.state && S.state.families) || [];
  return !fams.length || fams.some(x => x.name === f);
}
function ownFam(f) { return !f || f === (S.state && S.state.family); }
function qid(id) { return LINK_FAM && !ownFam(LINK_FAM) ? LINK_FAM + ':' + id : id; }   // a bare id, where it is
function cardA(key, text) { return `<a class="cardref" href="#${key}" data-card="${key}">${text}</a>`; }
function cardLinks(html) {
  return html.replace(CARD_ID, (m, fam, id) => {
    if (!fam) return cardA(qid(id), id);
    if (!knownFam(fam)) return fam + ':' + cardA(qid(id), id);
    return cardA(ownFam(fam) ? id : fam + ':' + id, m);
  });
}
function idsText(s) { return cardLinks(esc(s)); }   // a plain line (a title) with its card ids linked
// R6841: a result names other cards by id only ("R6228 … R6694 confirms …"), which reads as nothing to a user who
// does not remember them. refTitles() puts the named card's title next to its linked id: R6694「turnaudit …」, cut
// to REF_W columns (a CJK char = 2), the whole title in the hover, a click opens the card like the id does. Once
// per id per result; not for the result's own card (`self`, a `<family>:` id for another family's card);
// not inside `code` or a ``` block. Titles come from GET /api/titles (any card of this board, archived ones too,
// a `<family>:` id from that family's board;
// /api/state lists only the user's tasks): an id not asked yet is asked in one batch, and the page redraws when
// the answer holds a title. '' = the board has no such card: the id stays as it is.
const REF = { titles: new Map(), want: new Set(), timer: 0 };
const REF_W = 32, REF_BATCH = 300;
const REF_A = /``<code>[\s\S]*?<\/code>``|<code>[\s\S]*?<\/code>|<a class="cardref" href="#((?:[\w-]+:)?[RDCPNI]\d+)" data-card="\1">[^<]*<\/a>/g;
function refClip(t) {
  let w = 0, n = 0;
  for (const ch of t) {
    w += ch.codePointAt(0) > 0x2e7f ? 2 : 1;
    if (w > REF_W) return t.slice(0, n).trimEnd() + '…';
    n += ch.length;
  }
  return t;
}
function refTitles(html, self) {
  const seen = new Set();
  return html.replace(REF_A, (m, id) => {
    if (!id || id === self || seen.has(id)) return m;   // no id = a code span: left as it is
    const t = REF.titles.get(id);
    if (t === undefined) { REF.want.add(id); if (!REF.timer) REF.timer = setTimeout(refFetch, 30); }
    if (!t) return m;
    seen.add(id);
    return m + `<a class="cardref reftitle" href="#${id}" data-card="${id}" title="${esc(t)}">「${esc(refClip(t))}」</a>`;
  });
}
async function refFetch() {
  REF.timer = 0;
  const ids = [...REF.want].slice(0, REF_BATCH);
  ids.forEach(i => REF.want.delete(i));
  if (REF.want.size) REF.timer = setTimeout(refFetch, 30);
  let got;
  try { got = (await api('/api/titles?ids=' + ids.join(','))).titles || {}; } catch (e) { return; }   // asked again on a later draw
  ids.forEach(i => REF.titles.set(i, got[i] || ''));
  if (!Object.keys(got).length || !S.state) return;
  S.sig = {}; render();                                     // every column again, now with the titles
  if (!$('#card').hidden) { S.cardSig = ''; loadCard(); }
}
function mdCells(line) {
  let s = line.trim();
  if (s.startsWith('|')) s = s.slice(1);
  if (s.endsWith('|') && !s.endsWith('\\|')) s = s.slice(0, -1);
  return s.split(/(?<!\\)\|/).map(c => c.trim().replace(/\\\|/g, '|'));
}
function md(s) {
  const lines = String(s == null ? '' : s).split('\n'), out = [];
  const quoted = l => /^\s*>\s?/.test(l);
  const strip = l => l.replace(/^\s*>\s?/, '');
  const isRow = l => /^\s*\|.*\|\s*$/.test(l);
  const isSep = l => /^\s*\|?\s*:?-{2,}:?\s*(\|\s*:?-{2,}:?\s*)*\|?\s*$/.test(l);
  let text = [];
  const flush = () => { if (text.length) { out.push(mdInline(text.join('\n'))); text = []; } };
  for (let i = 0; i < lines.length; i++) {
    const q = quoted(lines[i]), cur = q ? strip(lines[i]) : lines[i], nxt = lines[i + 1];
    if (isRow(cur) && nxt != null && quoted(nxt) === q && isSep(q ? strip(nxt) : nxt)) {
      const head = mdCells(cur), rows = [];
      let j = i + 2;
      while (j < lines.length && quoted(lines[j]) === q && isRow(q ? strip(lines[j]) : lines[j])) {
        rows.push(mdCells(q ? strip(lines[j]) : lines[j])); j++;
      }
      if (text.length && text[text.length - 1] === '') text.pop();   // the table is a block: no blank line before it
      flush();
      const tr = (cells, tag) => '<tr>' + cells.map(c => `<${tag}>${mdInline(c)}</${tag}>`).join('') + '</tr>';
      out.push(`<div class="mdt${q ? ' quoted' : ''}"><table><thead>${tr(head, 'th')}</thead><tbody>` +
        rows.map(r => tr(r, 'td')).join('') + '</tbody></table></div>');
      i = j - 1;
      if (lines[j] === '') i = j;                                      // and none after it
      continue;
    }
    text.push(lines[i]);
  }
  flush();
  return out.join('');
}
// self = the id of the card whose result this is (R6841, refTitles): titles go beside ids in the answer only, the
// folded records keep plain linked ids.
// kp (R8918) = the key of the place this result is drawn (card + message); each fold adds its block name to it.
// No kp (tests, nothing redraws it): no key.
const resK = (kp, b) => kp ? fold(kp + '-' + b) : '';
// Plain text an agent or the board wrote (a card's body, a cancel reason): markdown with the named cards' titles.
function resMd(s, self) { return refTitles(md(s), self); }
// R9109-4 (the user, R9109, authorized R9214): a result comes from the server as its rounds of fields, oldest first
// (board_text.result_view / event_view): conclusion, explain, basis [{fact, from, overturns}], checklist (a tree: the user's
// acceptance and limits, to-dos `under` them, R16513; an older round: flat {id, what, after})], dropped [{id, why}], changes, recheck, knowledge; `more` = text the board wrote around
// them (a settled wait's header and child results); `item` = the checklist item a code card was posted for, on a
// round with changes. The page draws them in that order and splits no text: the old text form (the [details]
// block) is read on the Python side only (legacy_fields). Each block below the explain is folded (R8707) and keeps
// its state by key (R8918).
function resBox(cls, kp, b, label, html) {
  return html ? `<details class="${cls}"${resK(kp, b)}><summary>${label}</summary><div class="note">${html}</div></details>` : '';
}
function resTable(head, rows) {
  const tr = (cells, tag) => '<tr>' + cells.map(c => `<${tag}>${c}</${tag}>`).join('') + '</tr>';
  return `<div class="mdt"><table><thead>${tr(head, 'th')}</thead><tbody>${rows.map(r => tr(r, 'td')).join('')}</tbody></table></div>`;
}
// R7964: the facts this round rests on, each beside where it was read (an old round's basis: one fact, its
// sources as the `from`, or none)
function resBasis(r, kp) {
  const bs = (r.basis || []).filter(b => b && (b.fact || b.from));
  return bs.length ? resBox('resbasis', kp, 'basis', 'basis', resTable(['fact', 'from'], bs.map(b =>
    [md(b.fact || '') + (b.overturns ? ` <span class="why">(overturns ${md(b.overturns)})</span>` : ''), md(b.from || '')]))) : '';
}
// R8588: a Plan card's things to do, each beside the card it comes from (the `R<card>` of `R<card>-<n>`).
// R9665: an item is id + what (+ after); the where / why / done columns show only for a list stored before
// that still holds them.
// R10083: the choices settled for an item (`decided`) stay folded under its what, one line each.
function resDecided(c, kp) {
  const ds = (c.decided || []).filter(Boolean);
  return ds.length ? `<details class="resdecided"${resK(kp, 'decided-' + c.id)}><summary class="muted small">decided (${ds.length})</summary><ul>${
    ds.map(d => `<li>${md(d)}</li>`).join('')}</ul></details>` : '';
}
// R12148-3: the cause an item carries (the five fields of a fix, or why it is not one), folded like decided
const CAUSE_LABELS = [['wrong', 'wrong judgment'], ['first', 'who first knows the answer'], ['lost', 'why it did not get there'],
                      ['delete', 'what the fix deletes'], ['repro', 'repro that fails now']];
function resCause(c, kp) {
  const k = c.cause || {};
  if (k.not_a_fix) return `<div class="muted small">not a fix: ${md(k.not_a_fix)}</div>`;
  if (!k.wrong) return '';
  return `<details class="resdecided"${resK(kp, 'cause-' + c.id)}><summary class="muted small">cause</summary><ul>${
    CAUSE_LABELS.map(([f, l]) => `<li>${l}: ${md(k[f] || '')}</li>`).join('')}</ul></details>`;
}
function resItems(items, self, kp) {
  const old = ['where', 'why', 'done'].filter(k => items.some(c => c[k]));
  const head = ['item', 'from', 'what'].concat(old.map(k => k === 'done' ? 'done when' : k), ['after']);
  return refTitles(resTable(head, items.map(c => [
    `<code>${esc(c.id)}</code>`, md(String(c.id || '').replace(/-\d+$/, '')), md(c.what || '') + resDecided(c, kp) + resCause(c, kp)].concat(
    old.map(k => md(c[k] || '')), [(c.after || []).map(a => `<code>${esc(a)}</code>`).join(', ')]))), self);
}
// R16513: a Plan card's checklist as a tree: the limits, each acceptance with its to-dos under it (none yet: said
// so), then the shared preparation. A list from before it (no `kind`) is drawn as the flat table above.
function resTree(items, self, kp) {
  const row = (c, label) => `<b>${label}</b> <code>${esc(c.id)}</code> ${md(c.what || '')}`
    + (c.also && c.also.length ? ` <span class="muted small">also for ${c.also.map(a => `<code>${esc(a)}</code>`).join(', ')}</span>` : '')
    + (c.after && c.after.length ? ` <span class="muted small">after ${c.after.map(a => `<code>${esc(a)}</code>`).join(', ')}</span>` : '')
    + (c.open ? `<div class="resopen">open question: ${md(c.open)}</div>` : '') + resDecided(c, kp) + resCause(c, kp);
  const todos = ts => ts.length ? `<ul>${ts.map(t => `<li>${row(t, 'to-do')}</li>`).join('')}</ul>` : '';
  const under = id => items.filter(t => t.kind === 'todo' && t.under === id);
  const none = a => {
    const by = items.filter(t => (t.also || []).includes(a.id));
    return `<div class="muted small">${by.length ? 'served by ' + by.map(t => `<code>${esc(t.id)}</code>`).join(', ') : 'no to-do yet'}</div>`;
  };
  const shared = under('shared');
  return refTitles('<ul class="restree">'
    + items.filter(c => c.kind === 'limit').map(c => `<li>${row(c, 'limit')}</li>`).join('')
    + items.filter(c => c.kind === 'acceptance').map(c => `<li>${row(c, 'acceptance')}${todos(under(c.id)) || none(c)}</li>`).join('')
    + (shared.length ? `<li><b>shared</b>${todos(shared)}</li>` : '') + '</ul>', self);
}
function resCount(items) {
  const n = k => items.filter(c => c.kind === k).length, open = items.filter(c => c.open).length;
  return [[n('acceptance'), 'acceptance'], [n('limit'), 'limit'], [n('todo'), 'to-do'], [open, 'open']]
    .filter(([k]) => k).map(([k, l]) => `${k} ${l}`).join(', ');
}
function resChecklist(r, self, kp) {
  const items = r.checklist || [], drops = r.dropped || [];
  if (!items.length && !drops.length) return '';
  const d = drops.length ? `<div>dropped: ${md(drops.map(x => (x.id ? x.id + ': ' : '') + (x.why || '')).join('; '))}</div>` : '';
  const tree = items.some(c => c.kind);
  return resBox('reschecklist', kp, 'list', `checklist${items.length ? ` (${tree ? resCount(items) : items.length})` : ''}`,
                (!items.length ? '' : tree ? resTree(items, self, kp) : resItems(items, self, kp)) + d);
}
// R9109-4: a code card shows the checklist item it was posted for right above what it changed
function resChanges(r, self, kp) {
  if (!r.changes) return '';
  const it = r.item ? `<div class="resitem">for checklist item</div>${resItems([r.item], self, kp)}` : '';
  return resBox('reschanges', kp, 'changes', 'changes', it + md(r.changes));
}
// R16517: the plan's limits and acceptance checked one by one when it is finished: what the user judges, so it is
// shown, not folded; only a short result (one line per card) folds it under its count
const CHECK_STATES = { met: 'met', unmet: 'not met', unverified: 'cannot be verified yet' };
function resAccept(r, self, kp, short) {
  const cs = r.acceptance || [];
  if (!cs.length) return '';
  const label = Object.keys(CHECK_STATES).map(s => [cs.filter(c => c.state === s).length, CHECK_STATES[s]])
    .filter(([n]) => n).map(([n, l]) => `${n} ${l}`).join(', ');
  const table = refTitles(resTable(['', 'what you asked for', 'result', 'evidence'], cs.map(c => [
    esc(c.kind || ''), `${md(c.what || '')} <code>${esc(c.id)}</code>`,
    `<b${c.state === 'met' ? '' : ' class="resopen"'}>${esc(CHECK_STATES[c.state] || c.state)}</b>`, md(c.evidence || '')])), self);
  return short ? resBox('resaccept', kp, 'accept', `acceptance check (${label})`, table)
    : `<div class="resaccept"><b>acceptance check</b> (${label})${table}</div>`;
}
// R6927: short (a conclusion stands on its own line): the explain opens on a click (`more`); else it is shown
function resRound(r, self, kp, short) {
  const ex = [r.explain, r.more].filter(Boolean).join('\n\n');
  const head = short && r.conclusion
    ? refTitles(md(r.conclusion), self) + (ex ? `<details class="resrest"${resK(kp, 'more')}><summary>more</summary>${refTitles(md(ex), self)}</details>` : '')
    : refTitles(md([r.conclusion, ex].filter(Boolean).join('\n\n')), self);
  return head + resAccept(r, self, kp, short) + resBasis(r, kp) + resChecklist(r, self, kp) + resChanges(r, self, kp)
    + resBox('resrecheck', kp, 'recheck', 'recheck', r.recheck ? md(r.recheck) : '')
    + resBox('resknow', kp, 'knowledge', 'knowledge', r.knowledge ? md(r.knowledge) : '');
}
// R6617: the rounds the card gave before it came back fold under one line; the latest is drawn as above
function resFields(rounds, self, kp, short) {
  const rs = (rounds || []).filter(Boolean);
  if (!rs.length) return '';
  const last = resRound(rs[rs.length - 1], self, kp, short);
  if (rs.length < 2) return last;
  const early = rs.slice(0, -1).map((r, i) => `<div class="muted">round ${i + 1}</div>` + resRound(r, self, kp && kp + '-r' + i, false)).join('');
  return last + `<details class="researlier"${resK(kp, 'earlier')}><summary>earlier rounds (${rs.length - 1})</summary>${early}</details>`;
}
// A card's result: its rounds of fields, else (a cancelled card's reason, a text with no rounds) the plain text
function resAny(o, self, kp, short) {
  return resFields(o && o.rounds, self, kp, short) || (o && o.result ? resMd(o.result, self) : '');
}
function ageText(t) {
  let s = Math.max(0, Math.round(S.now - t));
  if (s < 60) return s + 's';
  if (s < 3600) return Math.floor(s / 60) + 'm';
  if (s < 86400) { const h = Math.floor(s / 3600), m = Math.floor((s % 3600) / 60); return h + 'h' + (m && h < 10 ? String(m).padStart(2, '0') + 'm' : ''); }
  return Math.floor(s / 86400) + 'd';
}
// R8649: a card a member sent (R8369: the server puts member=<name> in its trigger record) says who: " · by alice".
// Takes a task (trigger.member) or a /api/card row (member); a card without it gets '' and looks as before.
function byMember(c) {
  const m = c && (c.member || (c.trigger && c.trigger.member));
  return m ? ` · <span class="by" title="sent by member ${esc(m)}">by ${esc(m)}</span>` : '';
}
// R1236: the numbers that move with the clock have their own logic. /api/state carries timestamps only (no
// "seconds since / until now"), so it stays the same, and a 304, while nothing really changed. Each such
// number is drawn as <span data-tk="kind" data-t="timestamp">, and tick() rewrites those spans once a second
// from the page's own clock: no poll result and no redraw of a column is needed for a number to move.
// Kinds: ago = time since t ('12s', '5m', '2h05m', '3d'), for = time since t as a duration ('12m'),
// left = time until t ('4h00m', 'expired'), due = 'in 12m' / 'passed'. New clock number: tk(), not S.now.
const TK = {
  ago: ageText, for: t => dur(S.now - t), left: t => dur(t - S.now),
  due: t => t - S.now > 0 ? 'in ' + dur(t - S.now) : 'passed',
};
function tk(kind, t) { return t == null ? '—' : `<span data-tk="${kind}" data-t="${Number(t)}">${TK[kind](Number(t))}</span>`; }
function age(t) { return tk('ago', t); }
function tick() {
  if (!S.state) return;
  S.now = S.state.now + (Date.now() - S.nowAt) / 1000;
  document.querySelectorAll('[data-tk]').forEach(el => {
    const fn = TK[el.dataset.tk]; if (!fn) return;
    const s = fn(Number(el.dataset.t)), n = el.firstChild;
    if (el.textContent === s) return;
    if (n && n.nodeType === 3 && !n.nextSibling) n.nodeValue = s; else el.textContent = s;   // same text node: a selection stays
  });
}
function dur(s) { if (s == null) return '—'; s = Math.round(s); if (s < 0) return 'expired'; if (s < 3600) return Math.floor(s / 60) + 'm'; return Math.floor(s / 3600) + 'h' + String(Math.floor((s % 3600) / 60)).padStart(2, '0') + 'm'; }
function usd(x) { return x == null ? '—' : '$' + Number(x).toFixed(2); }
function pct(x) { return x == null ? '—' : Math.round(x) + '%'; }
function badge(text, cls) { return `<span class="badge b-${esc(cls || text)}">${esc(text)}</span>`; }
function toast(msg, err, ms) {
  const t = $('#toast'); t.textContent = msg; t.className = 'show' + (err ? ' err' : '');
  clearTimeout(toast._t); toast._t = setTimeout(() => { t.className = ''; }, ms || (err ? 6000 : 2600));
}
// Enter submits, Shift+Enter is a newline; Enter while an IME is composing (Chinese, Japanese …) only picks
// the candidate. keyCode 229 covers browsers that fire keydown before compositionstart.
// On a touch screen a text box's Enter is a new line (R17054).
function isSubmitKey(e) {
  if (TOUCH && e.target.tagName === 'TEXTAREA') return false;
  return e.key === 'Enter' && !e.shiftKey && !e.altKey && !e.isComposing && e.keyCode !== 229;
}
function store(k, v) { try { if (v === undefined) return JSON.parse(localStorage.getItem('ab.' + k)); localStorage.setItem('ab.' + k, JSON.stringify(v)); } catch (e) { return null; } }

// The console inside VS Code (?embed=vscode) runs in a sandboxed webview frame, where confirm(), prompt() and
// alert() return at once and new windows are blocked. There it draws those dialogs in the page, and hands links
// and copies to the frame around it (the extension opens http(s) links in the browser). Only a VS Code webview
// parent turns this on, and messages go to that origin alone: a web page that frames the console keeps the
// browser's own dialogs and receives nothing.
const PARENT = (() => {
  const a = location.ancestorOrigins;   // empty for a top-level page; [0] is the direct parent
  return a && a.length && /^vscode-webview:\/\//.test(a[0]) ? a[0] : '';
})();
const EMBED = PARENT && new URLSearchParams(location.search).get('embed') || '';
let askDone = null;   // settles the open page dialog
function pageDialog(msg, input, alertOnly) {   // -> Promise: the field's text ('' without one) on OK, null on Cancel / Esc
  if (askDone) closeAsk(false);
  const dlg = $('#ask-dlg'), inp = $('#ask-input');
  $('#ask-msg').textContent = msg;
  inp.hidden = input == null; inp.value = input == null ? '' : input;
  $('#ask-cancel').hidden = !!alertOnly;
  return new Promise(resolve => {
    askDone = resolve;
    dlg.showModal();
    (input == null ? $('#ask-ok') : inp).focus();
  });
}
function closeAsk(ok) {
  const done = askDone, dlg = $('#ask-dlg');
  askDone = null;
  if (dlg.open) dlg.close();
  if (done) done(ok ? $('#ask-input').value : null);
}
function ask(msg) { return EMBED ? pageDialog(msg).then(v => v !== null) : Promise.resolve(confirm(msg)); }
function askText(msg, value) { return EMBED ? pageDialog(msg, value) : Promise.resolve(prompt(msg, value)); }
function tell(msg) { return EMBED ? pageDialog(msg, null, true) : Promise.resolve(alert(msg)); }
function toFrame(msg) { if (PARENT) window.parent.postMessage(msg, PARENT); }

// R1537: which board family this tab shows (?family=<name> in the page URL; none = the console's own).
const FAMILY = new URLSearchParams(location.search).get('family') || '';
function famPath(path) {
  return FAMILY ? path + (path.includes('?') ? '&' : '?') + 'family=' + encodeURIComponent(FAMILY) : path;
}
// R16741 (R16611-14): the console looks at the token only, so every call carries one (authFetch).
// - A page opened at the computer the console runs on (a loopback address) asks the console for that computer's own
//   token (POST /api/local_token, server.py); it stays in memory. It asks again when a call answers 401. Where the
//   console does not give it (a board shown through a tunnel that looks local), the kept token below is used.
// - Elsewhere: the token of this device, kept in this browser (this origin only), or the one in the link it was
//   opened with, #token=<token> (R8369).
// S.me, from the reply header X-AB-Me: who the console takes this page for: 'local' (the owner at the computer),
// 'owner' (another device of the owner: app.css hides what works at the computer only, html[data-me]), 'member'.
const AT_COMPUTER = /^(localhost|127(\.\d+){3}|\[::1\])$/.test(location.hostname || '');
const LINK_TOKEN = (() => {
  const m = /[#&]token=([^&]+)/.exec(location.hash || '');
  if (!m) return '';
  store('token', decodeURIComponent(m[1])); history.replaceState(null, '', location.pathname + location.search);
  return decodeURIComponent(m[1]);
})();
// R16742: a registered device keeps one token per family; the owner's works on every family of this console, so one
// kept for another family will do (server.py _who)
function keptToken() {
  const one = store('token.' + FAMILY);
  if (one) return one;
  let keys = [];
  try { keys = Object.keys(localStorage).filter(k => k.startsWith('ab.token.')); } catch (e) { /* storage off */ }
  return keys.map(k => store(k.slice(3))).find(t => /^abo_/.test(t || '')) || store('token') || '';
}
const AUTH = { token: '', got: null };
function getToken(again) {
  if (!AUTH.got || again) AUTH.got = (async () => {
    if (AT_COMPUTER && !LINK_TOKEN) {
      try {
        const r = await fetch('/api/local_token', { method: 'POST', headers: { 'X-AB-UI': '1' } });
        if (r.ok) { AUTH.token = (await r.json()).token; return; }
      } catch (e) { /* the console is down: the call itself says so */ }
    }
    AUTH.token = LINK_TOKEN || keptToken();
  })();
  return AUTH.got;
}
async function authFetch(path, opt) {
  await getToken();
  const go = () => fetch(path, Object.assign({}, opt, { headers: Object.assign({ 'X-AB-Page': '1' },
    AUTH.token ? { Authorization: 'Bearer ' + AUTH.token } : {}, (opt && opt.headers) || {}) }));
  const used = AUTH.token;
  let r = await go();
  if (r.status === 401 && AT_COMPUTER) {   // started while the console was down, or its token is a new one
    if (AUTH.token === used) await getToken(true);
    if (AUTH.token && AUTH.token !== used) r = await go();
  }
  const me = r.headers && r.headers.get('X-AB-Me');
  if (me && me !== S.me) { S.me = me; document.documentElement.dataset.me = me; }
  return r;
}
async function api(path, body) {
  const opt = body === undefined ? {} : { method: 'POST', headers: { 'Content-Type': 'application/json', 'X-AB-UI': '1' }, body: JSON.stringify(body) };
  S.inflight = (S.inflight || 0) + 1;   // R1816: no self-reload while an action is on its way
  let r;
  try { r = await authFetch(famPath(path), opt); } finally { S.inflight--; }
  let data = null;
  try { data = await r.json(); } catch (e) { data = { error: 'bad response (' + r.status + ')' }; }
  if (!r.ok) throw new Error(data && data.error || ('HTTP ' + r.status));
  return data;
}
async function act(path, body, okMsg) {
  try {
    const res = await api(path, body);
    if (okMsg) { const m = typeof okMsg === 'function' ? okMsg(res) : okMsg; if (m) toast(m); }
    // R15720 (R15706-2): the action is done when its reply is in. The columns follow by themselves: the write moves the
    // board (a push line) or a local file in state_sig, so a conditional read, not awaited, brings it; the old awaited
    // read without an etag rebuilt the whole state (~1.4 s, 2MB) before the button let go.
    pullState();
    if (!$('#card').hidden) { S.cardSig = ''; loadCard(); }   // R13079: a button pressed in the drawer shows there now
    return res;
  } catch (e) { toast(e.message, true); return null; }
}
// R2717: a record of what sent a post / answer / attach turn, sent along as `trigger` and kept on the board event
// (ab show: "trigger: …"; task card meta: "sent by …"). Only a record: nothing here decides whether to send.
// how = enter | click | submit; for an Enter that clicks a button (Quote / answer boxes) the click carries the
// Enter's record (TRIG.key, set just before btn.click()). ms_* = ms since the last IME compositionend / input
// event / page load; composer_age_ms = since the New task box was opened.
const TRIG = { load: Date.now(), compEnd: 0, input: 0, key: null };
document.addEventListener('compositionend', () => { TRIG.compEnd = Date.now(); }, true);
['input', 'keydown', 'paste', 'drop'].forEach(ev => document.addEventListener(ev, () => { TRIG.input = Date.now(); }, true));
function sendTrigger(e, how, extra) {
  const now = Date.now(), t = { how: how || (e && e.type === 'keydown' ? 'enter' : e && e.type) || 'unknown' };
  if (e) {
    t.isTrusted = !!e.isTrusted;
    if (e.type === 'keydown') Object.assign(t, { key: e.key, repeat: !!e.repeat, isComposing: !!e.isComposing, keyCode: e.keyCode });
    if (e.type === 'click') t.detail = e.detail;   // 0 = not a pointer click (keyboard on the button, or btn.click())
  }
  Object.assign(t, {
    ms_since_compositionend: TRIG.compEnd ? now - TRIG.compEnd : -1, ms_since_last_input: TRIG.input ? now - TRIG.input : -1,
    ms_since_page_load: now - TRIG.load, visibility: document.visibilityState, hasFocus: document.hasFocus(),
  }, extra || {});
  return t;
}
// the click a keydown Enter caused through btn.click(): -> the Enter's own record (with the click's isTrusted)
function clickTrigger(e) {
  const k = TRIG.key; TRIG.key = null;
  if (k && Date.now() - k.at < 1000) { const t = Object.assign({}, k.t, { via_click: true }); return t; }
  return sendTrigger(e, 'click');
}
// the task card meta: " · sent by enter (untrusted, repeat, 40ms after IME end)"; the full record on hover
function trigTxt(tr) {
  if (!tr || !tr.how) return '';
  const f = [];
  if (tr.isTrusted === false) f.push('untrusted');
  if (tr.repeat) f.push('key repeat');
  if (tr.via_click) f.push('via button');
  if (tr.ms_since_compositionend >= 0 && tr.ms_since_compositionend < 2000) f.push(`${tr.ms_since_compositionend}ms after IME end`);
  if (tr.visibility && tr.visibility !== 'visible') f.push(tr.visibility);
  if (tr.hasFocus === false) f.push('window unfocused');
  const all = Object.entries(tr).map(([k, v]) => `${k}=${v}`).join(' ');
  return ` · <span title="${esc(all)}">sent by ${esc(tr.how)}${f.length ? ' (' + esc(f.join(', ')) + ')' : ''}</span>`;
}

// R1220: a redraw patches the nodes that differ (idiomorph) and leaves the rest in place, so a text selection,
// a half-made click, focus and the caret survive it. This replaced swapping innerHTML plus the holds that
// kept a column from redrawing while the user typed, selected or held a button in it (R1431, R1209).
// Not changed by a patch: a node marked data-keep (filled by other code: #power). A <details>' `open` comes from the
// html like any attribute (R8918: FOLD + fold() put the user's choice there; the old rule "never remove `open`"
// made the state follow node positions, R8902). Without the library (the node test harness) it swaps innerHTML.
// R6533: ignoreActiveValue only while a form field has focus: idiomorph skips the focused node's children, so
// a just-clicked button (focused) kept its old text ("Expand" after it expanded the card) until focus moved.
const MORPH = { morphStyle: 'innerHTML', ignoreActiveValue: true, callbacks: {
  beforeNodeMorphed: (old) => !(old.dataset && old.dataset.keep),
} };
function morph(el, html) {
  if (typeof Idiomorph === 'undefined') { el.innerHTML = html; return; }
  const f = document.activeElement, field = !!f && /^(INPUT|TEXTAREA|SELECT)$/.test(f.tagName);
  Idiomorph.morph(el, html, { ...MORPH, ignoreActiveValue: field });
}
// A column: also keep what the user typed or picked in its [data-k] fields (the html never carries it), and
// focus + caret when the focused field itself had to be re-created (a card that moved).
function rerender(el, html) {
  const vals = {}; let focus = null, a = 0, b = 0;
  el.querySelectorAll('[data-k]').forEach(f => { vals[f.dataset.k] = f.value; });
  const ae = document.activeElement;
  if (ae && el.contains(ae) && ae.dataset && ae.dataset.k) { focus = ae.dataset.k; a = ae.selectionStart; b = ae.selectionEnd; }
  const picked = [...el.querySelectorAll('input[data-row]:checked')].map(x => [x.name, x.value]);   // per-row choices
  morph(el, html);
  picked.forEach(([n, v]) => { const x = el.querySelector(`input[name="${CSS.escape(n)}"][value="${CSS.escape(v)}"]`); if (x) x.checked = true; });
  el.querySelectorAll('[data-k]').forEach(f => {
    if (f.tagName !== 'DETAILS' && vals[f.dataset.k] != null && f.value !== vals[f.dataset.k]) f.value = vals[f.dataset.k];
  });
  el.querySelectorAll('select.model').forEach(refillEffort);   // R14186-1: the effort sliders from the kept model + value
  if (focus) {
    const f = el.querySelector(`[data-k="${CSS.escape(focus)}"]`);
    if (f && f !== document.activeElement) { f.focus(); try { f.setSelectionRange(a, b); } catch (e) { } }
  }
}

// R1431: the one hold left. An IME's uncommitted pinyin lives in the focused field's composition, not in
// .value; a patch does not touch that field, but a card that changes place is re-inserted and that drops
// the composition. So a column is not redrawn while a composition is open in it (until the word is
// committed; the next poll catches up, its sig was not stored).
let composing = false;
document.addEventListener('compositionstart', () => { composing = true; });
document.addEventListener('compositionend', () => { composing = false; });
function composingIn(el) { return !!(composing && el && el.contains(document.activeElement)); }

// ------------------------------------------------------------------ reading the state
// R14211: read when the console says something changed (pushConnect below), never on a timer.
// R1220: the read is conditional. The server answers If-None-Match with 304 while the state is the same
// (ui/server.py state_reply); then nothing is redrawn (the clock numbers move by tick(), R1236). A forced
// refresh (after the user's own action) sends no etag, so the server rebuilds.
async function fetchState(force, signal) {
  const r = await authFetch(famPath('/api/state'), { signal, headers: !force && S.etag ? { 'If-None-Match': S.etag } : {} });
  if (r.status === 304) return null;
  let data = null;
  try { data = await r.json(); } catch (e) { data = { error: 'bad response (' + r.status + ')' }; }
  if (r.status === 401) enrollShow();
  if (!r.ok) throw new Error(data && data.error || ('HTTP ' + r.status));
  enrollHide();
  S.etag = r.headers.get('ETag');
  return data;
}
async function refresh(force, signal) {
  if (S.busy && !force) return;
  S.busy = true;
  try {
    const st = await fetchState(force, signal);
    if (signal?.aborted) return;
    if (!st) $('#hstat').innerHTML = '';   // 304: the same state
    else {
      S.state = st; S.now = st.now; S.nowAt = Date.now();
      liveState(st);
      if (S.me === 'local') coopDot(st);   // R8635-2; R16741: only the computer decides a join request
      render(force);
      tick();   // what render() left alone (an unchanged column, the attach log) gets the new clock too
    }
    S.lost = false;
    maybeReload();
  } catch (e) {
    if (signal?.aborted) return;
    const gone = e instanceof TypeError;
    S.lost = gone;
    $('#hstat').innerHTML = !gone ? `${badge('error', 'error')} ${esc(e.message)}` : lostLine();
  } finally { S.busy = false; }
}

// ------------------------------------------------------------------ registering this device (R16742)
// The server answered 401: it does not know this browser. The page then asks for a name and a device name (and the
// Cooperate code when the request comes from outside the owner's tailnet: /api/join/info says), sends a join request
// with a credential made here, and waits for the owner's answer (held calls, so it shows at once). The credential
// stays in this browser's storage, so a closed or reloaded page goes on waiting. Not for a shared board (its token
// is kept by this machine's console).
const ENROLL = { on: false, waiting: false };
function enrollHide() {
  if (!ENROLL.on || ENROLL.waiting) return;
  ENROLL.on = false; $('#enroll').hidden = true; document.body.classList.remove('enrolling');
}
async function enrollShow() {
  if (ENROLL.on || FAMILY.startsWith('shared:')) return;
  ENROLL.on = true;
  // a device let in to another family with a code from the bare address: that family is where it belongs
  const went = !FAMILY && !store('enroll') && store('enrolled');
  if (went) { gotoFamily(went); return; }
  document.body.classList.add('enrolling'); $('#enroll').hidden = false;
  $('#enroll-why').textContent = AUTH.token ? 'This device has no access to this board (any more): it was revoked, or not used for 90 days. Ask again below.'
    : 'This board does not know this device yet. Its owner approves the request on their computer.';
  enrollForm('');
  if (store('enroll')) return enrollWait();
  try { $('#enroll-code-row').hidden = !(await api('/api/join/info', {})).code_needed; }
  catch (e) { $('#enroll-code-row').hidden = false; }
}
// waiting = true: the request is on its way, only its state shows
function enrollForm(msg, waiting) {
  $('#enroll-fields').hidden = !!waiting; $('#enroll-again').hidden = !waiting;
  $('#enroll-msg').textContent = msg;
}
async function enrollSend(e) {
  e.preventDefault();
  const device = $('#enroll-device').value.trim(), code = $('#enroll-code').value.trim();
  const cred = [...crypto.getRandomValues(new Uint8Array(24))].map(b => b.toString(16).padStart(2, '0')).join('');
  store('probe', 1);
  if (store('probe') !== 1) { enrollForm('This browser keeps no data for this page (a private window?), so it could not stay registered. Open it in a normal window.'); return; }
  const btn = $('#enroll-send'); btn.disabled = true;
  try {
    const r = await api('/api/join/apply', Object.assign({ device, credential: cred, family: FAMILY || null }, $('#enroll-code-row').hidden ? {} : { code }));
    store('enroll', { credential: cred, family: r.family, device });
  } catch (err) { enrollForm(err.message); return; } finally { btn.disabled = false; }
  enrollWait();
}
async function enrollWait() {
  if (ENROLL.waiting) return;
  ENROLL.waiting = true;
  let pause = 2000;
  const rest = ms => new Promise(ok => setTimeout(ok, ms));
  try {
    for (;;) {
      const q = store('enroll');
      if (!q) return;
      const ask = { credential: q.credential, family: q.family };
      try {
        enrollForm(`Waiting for the owner to let "${q.device}" in. Keep this page open, or come back later.`, true);
        // held with `peek`: a connection that dies while a phone sleeps loses no token; then one short call takes it
        let r = await api('/api/join/claim', { ...ask, hold_s: 25, peek: true });
        if (r.state === 'approved') r = await api('/api/join/claim', ask);
        if (!store('enroll')) return;        // forgotten meanwhile
        if (r.token) return enrolled(q, r.token);
        pause = 2000;
        if (r.state === 'pending') { if (!r.hold_s) await rest(5000); continue; }
        store('enroll', null);
        enrollForm({ rejected: 'The owner turned the request down.', claimed: 'The access was handed out once and did not arrive here: ask again.' }[r.state]
          || 'The request is gone (nobody answered it in time). Ask again.');
        return;
      } catch (err) {
        enrollForm(`${err.message}. Trying again…`, true);
        await rest(pause); pause = Math.min(pause * 2, 60000);
      }
    }
  } finally { ENROLL.waiting = false; }
}
function enrolled(q, token) {
  store('token.' + q.family, token); store('enroll', null);
  if (!FAMILY) store('enrolled', q.family);
  if (FAMILY === q.family) location.reload(); else gotoFamily(q.family);
}
async function enrollForget() {
  if (!(await ask('Forget this request? The owner may still see it; you can send a new one.'))) return;
  store('enroll', null); location.reload();
}

// ------------------------------------------------------------------ live update (R1816)
// /api/state carries `console: {boot, ui, stale}` (ui/server.py BOOT). ui = hash of the page files: a merge
// into the checkout the console runs from changes it, and the page reloads itself once the user is idle
// (reloadHold), after saving what is typed in the page's fields (saveDrafts; restoreDrafts puts it back).
// Until then the header says a new version waits, with a Reload now button.
const IDLE_MS = 15000;   // no typing for this long = idle
let lastInput = 0;
['input', 'keydown', 'compositionstart', 'paste', 'drop'].forEach(ev => document.addEventListener(ev, () => { lastInput = Date.now(); }, true));
function liveState(st) {
  const c = st.console || {};
  if (S.boot && c.boot && c.boot !== S.boot && !c.stale) toast('Console restarted');
  S.boot = c.boot || S.boot; S.stale = !!c.stale;
  if (!S.ui) S.ui = c.ui;
  else if (c.ui && c.ui !== S.ui) S.newUi = c.ui;
}
// -> why a reload must wait ('' = go): typing / an IME composition, an action in flight, an open dialog or the
// settings drawer, images attached to a new task or a quote (kept in memory only)
function reloadHold() {
  if (composing || Date.now() - lastInput < IDLE_MS) return 'you are typing';
  if (S.inflight) return 'an action is running';
  if (document.querySelector('dialog[open]')) return 'a dialog is open';
  if (!$('#settings').hidden) return 'settings are open';
  if (Object.values(boxImages).some(l => l && l.length)) return 'images are attached';   // R14492: every box's
  return '';
}
function maybeReload() {
  if (!S.newUi) return;
  const why = reloadHold();
  if (!why) return reloadNow();
  clearTimeout(S.reloadT); S.reloadT = setTimeout(maybeReload, IDLE_MS);   // R14211: no poll comes back to look
  $('#hstat').innerHTML = `${badge('new version', 'waiting')} reloads when idle (${esc(why)}) <button id="btn-reload" class="small">Reload now</button>`;
}
function reloadNow() { saveDrafts(); location.reload(); }
function saveDrafts() {
  const d = {};
  document.querySelectorAll('[data-k]').forEach(f => { if (f.tagName !== 'DETAILS' && f.value) d[f.dataset.k] = f.value; });
  const ae = document.activeElement;
  store('reload', { t: Date.now(), d, fold: [...FOLD], cards: [...S.openCards], attach: $('#attach-text').value,
    focus: ae && ae.dataset && ae.dataset.k || null, scroll: [scrollX, scrollY] });
}
function restoreDrafts() {
  const r = store('reload');
  if (!r) return;
  try { localStorage.removeItem('ab.reload'); } catch (e) { }
  if (Date.now() - (r.t || 0) > 10 * 60 * 1000) return;   // an old leftover, not this reload
  (r.cards || []).forEach(id => S.openCards.add(id));
  (r.fold || []).forEach(([k, o]) => FOLD.set(k, o));
  (r.open || []).forEach(k => FOLD.set(k, true));   // a record saved by the page before R8918
  if ((r.cards || []).length || (r.fold || []).length || (r.open || []).length) render(true);
  document.querySelectorAll('[data-k]').forEach(f => {
    const k = f.dataset.k;
    if (f.tagName !== 'DETAILS' && r.d && r.d[k] != null && !f.value) f.value = r.d[k];
  });
  document.querySelectorAll('select.model').forEach(refillEffort);   // R14186-1
  if (r.attach && !$('#attach-text').value) $('#attach-text').value = r.attach;
  if (r.focus) { const f = document.querySelector(`[data-k="${CSS.escape(r.focus)}"]`); if (f) f.focus(); }
  if (r.scroll) scrollTo(r.scroll[0], r.scroll[1]);
}
document.addEventListener('click', e => { if (e.target && e.target.id === 'btn-reload') reloadNow(); });
// R1537: one console for every board family next to this one; picking one reloads the page on ?family=.
// R3277: a custom dropdown instead of a native <select>: each row shows a power dot (running / paused /
// terminated / not started), the name, the state in words and a Needs-you pill; the Manage actions moved
// behind a small gear button next to it.
const FAM_POWER = { running: 'Running', paused: 'Paused', terminated: 'Terminated', never_ticked: 'Not started' };
// R3296: the state word is gone (the dot says it; the word stays as the dot's tooltip), and the gear menu
// is gone: New / Rename / Delete are three small icon buttons right next to the picker.
const FAM_ICONS = {
  add: '<svg class="pi" viewBox="0 0 16 16" aria-hidden="true" focusable="false"><rect x="7" y="2.5" width="2" height="11" rx="1"/><rect x="2.5" y="7" width="11" height="2" rx="1"/></svg>',
  rename: '<svg class="pi" viewBox="0 0 16 16" aria-hidden="true" focusable="false"><path d="M11.3 1.9a1.3 1.3 0 0 1 1.8 0l1 1a1.3 1.3 0 0 1 0 1.8L5.6 13.2 2 14l.8-3.6zM3.9 11l-.4 1.5 1.5-.4z"/></svg>',
  remove: '<svg class="pi" viewBox="0 0 16 16" aria-hidden="true" focusable="false"><path d="M6 1.5h4l.5 1H14v1.5H2V2.5h3.5zM3 5h10l-.8 9.1a1 1 0 0 1-1 .9H4.8a1 1 0 0 1-1-.9zm3 2v6h1.2V7zm2.8 0v6H10V7z"/></svg>',
  // R8635-3: join a board someone else hosts (an arrow into a door)
  join: '<svg class="pi" viewBox="0 0 16 16" aria-hidden="true" focusable="false"><path d="M8.5 2H13a1 1 0 0 1 1 1v10a1 1 0 0 1-1 1H8.5v-1.5h4v-9h-4z"/><path d="M6.2 4.2 10 8l-3.8 3.8-1.1-1.1 1.9-1.9H1.5V7.2h5.5L5.1 5.3z"/></svg>',
};
// R8635-3: the applicant's side of Cooperate. st.joining (members.joining_status) = this family's request to join a
// board hosted elsewhere: none | pending (check on manual or enabled refresh) | joined (no chip: the family
// picker lists "<host family> · shared", R10564-1/-6) | rejected | unknown | lost (a chip with the reason).
const JOIN_CHIP = { pending: ['Join: waiting for approval', 'waiting'], rejected: ['Join refused', 'error'],
  unknown: ['Join request gone', 'error'], lost: ['Join token lost', 'error'] };
function joinChip(j) {
  if (!j || j.state === 'none' || j.state === 'joined') return '';
  const [word, cls] = JOIN_CHIP[j.state] || [j.state, 'idle'];
  const tip = `${j.name || ''} → ${j.url || ''}${j.error ? '\n' + j.error : ''}\nClick to ${j.state === 'pending' ? 'cancel the request' : 'dismiss'}`;
  return `<button class="badge b-${cls} join-chip" id="join-chip" title="${esc(tip)}">${esc(word)}</button>`;
}
async function joinPost(body) {
  try { return await api('/api/joining', body); } catch (e) { toast(e.message, true); return null; }
}
async function joinPoll(st) {
  const j = st.joining;
  if (!j || j.state !== 'pending' || S.joinBusy) return;
  S.joinBusy = true;
  try {
    const r = await api('/api/joining', { op: 'check' });
    const s = r && r.joining && r.joining.state;
    if (s && s !== 'pending') {
      toast(s === 'joined' ? `Approved: you are a member as ${r.joining.name}. Pick "${r.joining.family || 'the host family'} · shared" in the family list (top left).` :(r.joining.error || 'Join: ' + s), s !== 'joined');
      refresh(true);
    }
  } catch (e) { /* the host may be offline: the chip's tooltip shows the error after the next check */ }
  finally { S.joinBusy = false; }
}
async function joinClick(st) {
  const j = st.joining || { state: 'none' };
  if (j.state === 'pending') {
    if (await ask(`Cancel the request to join ${j.url} as ${j.name}?`)) { await joinPost({ op: 'forget' }); refresh(true); }
    return;
  }
  if (j.state === 'joined') {
    if (await ask(`This family is a member of ${j.url} as ${j.name}.\nLeave it here? (The host keeps you listed until its owner revokes you.)`)) { await joinPost({ op: 'forget' }); refresh(true); }
    return;
  }
  $('#join-code').value = ''; $('#join-device').value = j.name || ''; $('#join-dlg').showModal(); $('#join-code').focus();
}
// R13527: the count is Tasks' Needs you + Alerts (warn/error alerts, held actions, unhosted questions)
function famNyTitle(f) {
  if (f.alerts == null) return 'Needs you + Alerts';
  return `Needs you ${f.needs_you - f.alerts} · Alerts ${f.alerts}`;
}
function famRow(f) {
  const pw = f.power || 'unknown';
  // R10564-3: a shared board's count comes from its host; null = not asked yet or the host is not reachable
  const ny = f.needs_you == null ? (f.shared ? '' : '<span class="fam-ny muted" title="Counting…">…</span>')
    : `<span class="fam-ny${f.needs_you ? ' hot' : ''}" title="${esc(famNyTitle(f))}">${f.needs_you}</span>`;
  const word = FAM_POWER[f.power] || '';
  return `<span class="fam-dot ${esc(pw)}"${word ? ` title="${esc(word)}" aria-label="${esc(word)}"` : ''}></span>` +
    `<span class="fam-name">${esc(f.label || f.name)}</span>${ny}`;
}
function famMenusClose(except) {
  ['#family-menu'].forEach(s => { const m = $(s); if (m && m !== except) m.hidden = true; });
}
function renderFamilies(st) {
  const fams = st.families || [];
  const el = $('#family');
  const sig = JSON.stringify([st.family, fams.map(f => [f.name, f.label, f.home, f.current, f.needs_you, f.alerts, f.power]), st.joining, !!st.member]);
  if (el.dataset.sig === sig) return;
  el.dataset.sig = sig;
  if (!fams.length) { el.textContent = st.family; return; }
  const cur = fams.find(f => f.current) || fams[0];
  const open = $('#family-menu') && !$('#family-menu').hidden;   // a poll redraw keeps an open list open
  // R563: manage = new family, rename / delete the one shown (not the console's home)
  const lock = cur.home ? ' disabled title="This console runs from this family; it cannot be renamed or deleted here"'
    : cur.shared ? ' disabled title="A shared board lives on its host; leave it with the Join button of the family that joined"' : '';
  el.innerHTML =
    `<button id="family-pick" class="fam-btn" aria-haspopup="listbox" title="Board family: ${esc(FAM_POWER[cur.power] || '')}">` +
    `${famRow(cur)}<span class="fam-caret">▾</span></button>` +
    `<div id="family-menu" class="fam-menu" role="listbox"${open ? '' : ' hidden'}>` + fams.map(f =>
      `<button class="fam-item${f.current ? ' current' : ''}${f.shared ? ' shared' : ''}" role="option" data-fam="${esc(f.home ? '' : f.name)}"` +
      `${f.shared ? ` title="${esc(f.shared.url)} as ${esc(f.shared.name)}"` : ''}` +
      `${f.current ? ' aria-selected="true"' : ''}>${famRow(f)}</button>`).join('') + `</div>` +
    `<span id="family-manage" class="fam-ops">` +
    `<button class="power-btn fam-op" data-famop="add" aria-label="New family" title="New family…">${FAM_ICONS.add}</button>` +
    `<button class="power-btn fam-op" data-famop="rename"${lock || ` title="Rename ${esc(cur.name)}…"`} aria-label="Rename ${esc(cur.name)}">${FAM_ICONS.rename}</button>` +
    `<button class="power-btn fam-op" data-famop="remove"${lock || ` title="Delete ${esc(cur.name)}…"`} aria-label="Delete ${esc(cur.name)}">${FAM_ICONS.remove}</button>` +
    (st.member ? '' : `<button class="power-btn fam-op" id="join-btn" aria-label="Join a shared board" title="Join a board someone else hosts (code from its owner)…">${FAM_ICONS.join}</button>`) +
    `</span>` + (st.member ? '' : joinChip(st.joining));
  $('#family-pick').addEventListener('click', e => {
    e.stopPropagation(); const m = $('#family-menu'); famMenusClose(m); m.hidden = !m.hidden;
  });
  el.querySelectorAll('[data-fam]').forEach(b => b.addEventListener('click', () => {
    famMenusClose(); if (!b.classList.contains('current')) gotoFamily(b.dataset.fam);
  }));
  el.querySelectorAll('[data-famop]').forEach(b => b.addEventListener('click', () => {
    famMenusClose(); familyAction(b.dataset.famop, cur);
  }));
  const jb = $('#join-btn'); if (jb) jb.addEventListener('click', () => { famMenusClose(); joinClick(S.state); });
  const jc = $('#join-chip'); if (jc) jc.addEventListener('click', async () => {
    const j = S.state.joining || {};
    if (j.state === 'pending') return joinClick(S.state);
    if (await ask(`${j.error || 'Join: ' + j.state}\nDismiss it?`)) { await joinPost({ op: 'forget' }); refresh(true); }
  });
}
document.addEventListener('click', e => { if (!e.target.closest || !e.target.closest('#family')) famMenusClose(); });
document.addEventListener('keydown', e => { if (e.key === 'Escape') famMenusClose(); });
function gotoFamily(name) {
  const u = new URL(location.href);
  if (name) u.searchParams.set('family', name); else u.searchParams.delete('family');
  location.href = u.toString();
}
// R563: add / rename / delete a plan family (POST /api/family; the server refuses a family that is still running).
async function familyPost(body) {
  try { return await api('/api/family', body); } catch (e) { toast(e.message, true); return null; }
}
async function familyAction(op, cur) {
  if (op === 'add') { $('#fam-name').value = ''; $('#fam-goal').value = ''; $('#fam-dlg').showModal(); $('#fam-name').focus(); return; }
  if (op === 'rename') {
    const nw = ((await askText(`Rename the plan family "${cur.name}" to:\n(its folder and its workload are renamed; it must be terminated and have no open tasks)`, cur.name)) || '').trim();
    if (!nw || nw === cur.name) return;
    const r = await familyPost({ op, name: cur.name, new: nw });
    if (r) gotoFamily(r.name);
    return;
  }
  if (op === 'remove') {
    if (!(await ask(`Delete the plan family "${cur.name}"?\nIts folder is moved to _trash next to it (move it back to restore). Its policy.json section is removed too (a copy is kept in that _trash folder), and so are its clean, merged worktrees and its watchdog task. It must be terminated first.`))) return;
    const r = await familyPost({ op, name: cur.name });
    if (r) { await tell(r.message); gotoFamily(''); }
  }
}
// R2267/R2286 (plan A): the family power buttons — pause / terminate / start-or-resume.
// R2359: rendered at the right end of the Daemon card's title row (renderSessions puts the #power
// container there), no longer in the header. Enabled/disabled and the start button's text follow
// st.power.state (views.power_state).
// R2359: proper inline SVG icons (currentColor, viewBox 0 0 16 16) instead of unicode characters.
const POWER_ICONS = {
  pause: '<svg class="pi" viewBox="0 0 16 16" aria-hidden="true" focusable="false"><rect x="4" y="3" width="3" height="10" rx="1"/><rect x="9" y="3" width="3" height="10" rx="1"/></svg>',
  terminate: '<svg class="pi" viewBox="0 0 16 16" aria-hidden="true" focusable="false"><rect x="3.5" y="3.5" width="9" height="9" rx="1.5"/></svg>',
  start: '<svg class="pi" viewBox="0 0 16 16" aria-hidden="true" focusable="false"><polygon points="4,3 13,8 4,13"/></svg>',
};
function renderPower(st) {
  const p = st.power || {};
  const el = $('#power');
  if (!el) return;
  // R11444: the "may I shut down?" sentence is no longer here (R11163 put it here and squeezed the card title to
  // one letter per line); it is in the Daemon card's summary line (daemonSummary), right under these buttons.
  const sig = JSON.stringify([p.state, p.can_pause, p.can_terminate, p.can_start, p.start_label]);
  if (el.dataset.sig === sig) return;
  el.dataset.sig = sig;
  if (!p.state) { el.innerHTML = ''; return; }
  const dis = v => v ? '' : ' disabled';
  const startLabel = p.start_label || 'Start';
  // R2345/R2359: compact SVG icon buttons on the right — pause / terminate / start. aria-label keeps the text.
  el.innerHTML =
    `<button class="power-btn" data-pause="1"${dis(p.can_pause)} aria-label="Pause" title="Pause this family">${POWER_ICONS.pause}</button>` +
    `<button class="power-btn" data-terminate="1"${dis(p.can_terminate)} aria-label="Terminate" title="Terminate this family's daemon">${POWER_ICONS.terminate}</button>` +
    `<button class="power-btn" data-start="1"${dis(p.can_start)} aria-label="${esc(startLabel)}" title="${esc(startLabel)} this family's daemon">${POWER_ICONS.start}</button>`;
}
function render(force) {
  const st = S.state;
  document.title = `${st.family} · brickyard`;
  renderFamilies(st);
  header(st);
  const parts = {
    tasks:() => renderTasks(st), waiting: () => renderWaiting(st), sessions: () => renderSessions(st),
  };
  for (const [k, fn] of Object.entries(parts)) {
    // R11161/R11164: the sessions column shows overview.train (Daemon card) and overview.instances (each row's step); the whole overview is in its sig
    const sig = JSON.stringify(k === 'tasks' ? [st.tasks, S.filter, S.scope, sharedBoard(st)] : k === 'waiting' ? st.waiting : [st.sessions, st.gateway, st.mcp, st.overview || null]);
    if (!force && composingIn($('#' + k))) continue;   // R1431: not under an open IME composition
    if (force || sig !== S.sig[k]) { S.sig[k] = sig; fn(); }
  }
  // R2359: the #power container lives in the Daemon card's head (rendered by renderSessions),
  // so fill it after the sessions column is rendered. A redraw leaves it alone (data-keep, R1220);
  // renderPower refills it when the power state changes or the node is new.
  renderPower(st);
  attachOptions(st);
  manualBar(st);
  panesBar(st);
  if (!force &&!$('#card').hidden) loadCard();   // R4160: an open card follows the board (R14211: on each change; act() reloads it itself)
  // R15720: the new card may come with the next read (act no longer waits for one): the flash waits for it
  if (S.flash) { const c = document.getElementById('task-' + S.flash); if (c) { c.classList.add('flash'); c.scrollIntoView({ block: 'nearest' }); S.flash = null; } }
}

// R17054: on a narrow page (app.css, max-width 640px) the two columns are two panes, one shown at a time: under each
// other, the alerts and the questions no task hosts came after every task. This bar switches them and counts what
// waits in each (Needs you; Alerts); html[data-pane] says which one shows. A wide page never shows the bar.
const PANES = { tasks: 'Tasks', sess: 'Alerts &amp; sessions' };
const paneY = {};   // pane -> where it was scrolled to
function panesBar(st) {
  let el = $('#panes');
  if (!el) {
    el = document.createElement('nav');
    el.id = 'panes'; el.setAttribute('role', 'tablist'); el.setAttribute('aria-label', 'Show');
    $('main.cols').before(el);
    el.addEventListener('click', e => { const b = e.target.closest('button'); if (b) showPane(b.dataset.pane); });
  }
  const cur = document.documentElement.dataset.pane || 'tasks';
  const n = { tasks: (st.tasks.counts || {}).needs_you, sess: st.waiting.count };
  morph(el, Object.entries(PANES).map(([k, label]) => `<button type="button" role="tab" data-pane="${k}" aria-selected="${k === cur}">${label}` +
    `${n[k] ? ` <span class="pill hot">${n[k]}</span>` : ''}</button>`).join(''));
}
function showPane(k) {
  const root = document.documentElement, cur = root.dataset.pane || 'tasks';
  if (k === cur) { scrollTo(0, 0); return; }
  paneY[cur] = scrollY; root.dataset.pane = k;
  panesBar(S.state); scrollTo(0, paneY[k] || 0);
}
// R17054: the on-screen keyboard covers the page's lower part without making the page shorter. --kb = how much it
// covers: the drawers end above it and the page can scroll past it (app.css); then the box being typed in is moved up
// until its send button shows, as far as its text box stays in view.
function keyboardFit(v) {
  const kb = v.scale > 1.01 ? 0 : Math.max(0, Math.round(innerHeight - v.height - v.offsetTop));   // zoomed in: not a keyboard
  document.documentElement.style.setProperty('--kb', kb + 'px');
  const ta = document.activeElement;
  if (kb < 100 || !ta || ta.tagName !== 'TEXTAREA') return;
  const box = ta.closest('.cbox, .q, .chatform'), btn = box && $('[data-send-box], [data-answer], [type=submit]', box);
  if (!btn) return;
  const by = Math.min(btn.getBoundingClientRect().bottom + 8 - (v.offsetTop + v.height), ta.getBoundingClientRect().top - v.offsetTop - 60);
  if (by > 0) (ta.closest('.chat') || window).scrollBy(0, by);
}

// R11071 data (/api/state `overview`, views_now.overview), drawn in the sessions column since R11167 removed the
// "Now" block above the columns: the instance rows' step badges (R11164), the Daemon card's train (R11161) and
// shutdown line (R11163). These two helpers are what those cards share.
const NOW_STEP_CLS = { work: 'running', tests: 'running', precheck: 'running', deliver: 'waiting', park: 'waiting',
  merge: 'waiting', restart: 'waiting', wait: 'waiting', starting: 'running', stopping: 'stopping', idle: 'idle' };
function nowCard(c) {
  if (!c || !c.id) return '<span class="muted">no card</span>';
  return `<a class="cardref" href="#${esc(c.id)}" data-card="${esc(c.id)}">${esc(c.id)}</a>${c.title ? ' ' + esc(refClip(c.title)) : ''}`;
}

// R2105: the daemon status that used to be the top line lives in the Daemon card only (it repeated it);
// the header keeps the family name, the buttons, and an 'offline' note when the console cannot reach its server
function header(st) {
  $('#hstat').innerHTML = '';
}
// R11444 (the user: the Daemon card read worse than the removed Now block): its first line is that block's
// one-line summary again: the merge (stage + expected end, or when the next one is and how long one takes); how
// many cards wait; may I shut down (green / warn colour). R11462: no instance count (the workload rows list them)
// and the next round only here ("next at 01:50 (every 30m)", overview.train.next is the brief form), not again below.
function daemonSummary(st) {
  const o = st.overview;
  if (!o) return '';
  const tr = o.train || {}, w = o.waits || {}, sd = o.shutdown || {};
  const hm = t => new Date(t * 1000).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' });
  const sum = [];
  if (tr.running) sum.push(`${badge('merging', 'running')} ${tr.stage_label ? `<b>${esc(tr.stage_label)}</b>, ` : ''}` +
    (tr.eta_at ? (tr.eta_at > S.now ? `expected to end <b>${hm(tr.eta_at)}</b> (${tk('due', tr.eta_at)})` : 'running longer than usual')
      : `started ${tk('for', tr.since)} ago`));
  else sum.push('no merge running' + (tr.next ? ` · next ${esc(tr.next)}` : '') +
    (tr.typical_s ? ` · a train takes about ${esc(dur(tr.typical_s))}` : ''));
  if (w.total) sum.push(`<b>${w.total}</b> card(s) waiting`);
  if (sd.text) sum.push(`<span class="shutdown ${sd.safe ? 'safe' : 'unsafe'}" title="Can this machine be shut down safely now?">${esc(sd.text)}</span>`);
  return `<div class="kv daemon-sum">${sum.map(b => `<span>${b}</span>`).join('')}</div>`;
}
// R15724: what the system does, in the words of its parts, one line each: the proposer (when it last handed the
// start / scale proposals for new cards to the owner executor), the executor (running, and what it does now), and
// the daemon only when something is wrong with it (terminated, down, one step slow or stuck). No next check and no
// last tick: new cards are the proposer's, not the next tick's, and the executor ticks only when rung.
function daemonLines(d) {
  const lines = [];
  const p = d.proposals;
  if (p) {
    const ps = p.proposals || [];
    const ready = ps.reduce((n, x) => n + (x.ready || 0), 0);
    const wls = [...new Set(ps.map(x => x.workload).filter(Boolean))];
    lines.push(`proposals: last handed to the executor <b>${age(p.t)} ago</b>` +
      (ready ? ` (${ready} ready card(s)${wls.length ? ' of ' + wls.map(esc).join(', ') : ''})` : ''));
  }
  const ox = d.owner_executor;
  if (ox) {
    const now = !ox.step ? '' : ox.step.name === 'idle' ? ' · idle'
      : ` · working: <b>${esc(ox.step.name)}</b> for ${age(ox.step.since)}`;
    lines.push(`executor: ${ox.running ? (ox.restarting ? badge('restarting', 'warn') : `running <b>pid ${esc(String(ox.pid))}</b>${now}`)
      : 'not running (the daemon starts instances)'}`);
  }
  // R10370-1: down (red) only when no process holds run.lock; a long step is shown, not called down (the watchdog
  // restarts it only when one step runs past stuck_s, 30m). R46: terminated on purpose is not an error: no red
  if (d.terminated) lines.push(`daemon: ${badge('terminated', 'idle')}`);
  else if (d.late) lines.push(`daemon: ${badge(d.last_tick ? 'daemon down' : 'never ticked', 'error')}` +
    (d.last_tick ? ` <span class="tick-late">last tick <b>${age(d.last_tick)} ago</b></span>` : ''));
  // R16111-1 (R16140): idle is never slow / stuck; it is red only when rung (or its wake time came) and no wake since
  else if (d.step && d.step.unwoken)
    lines.push(`daemon: ${badge('rung, not woken', 'error')} ${d.step.unwoken.why === 'rung' ? 'rung' : 'due to wake'} <b>${age(d.step.unwoken.at)} ago</b>, no wake since`);
  else if (d.step && (d.step.slow || d.step.stuck))
    lines.push(`daemon: ${badge(d.step.stuck ? 'stuck' : 'slow step', d.step.stuck ? 'error' : 'warn')} <b>${esc(d.step.name)}</b> running for ${age(d.step.since)}`);
  return lines.map(l => `<div class="kv daemon-line"><span>${l}</span></div>`).join('');
}
// the Daemon card's status lines that are not in its key/value row: alarms, merges, restarts
function daemonExtras(st) {
  const d = st.sessions.daemon;
  const bits = [];
  // the daemon's own state (terminated / down / slow or stuck step) is its line in daemonLines (R15724)
  // R1575: a turn hit the plan usage limit: no start or turn until the window resets
  if (d.plan_limit) bits.push(`${badge('plan limit', 'error')} resumes <b>${new Date(d.plan_limit.until * 1000).toLocaleTimeString([], {hour: '2-digit', minute: '2-digit'})}</b>`);
  // R610: a merge in flight / why a stale console or daemon has not restarted yet (else it looks stuck)
  // R11161: the whole train from /api/state overview.train (start, stage and how long in it, expected end, each
  // branch's card), not just the first branch "+N more" of sessions.daemon.merging
  const o = st.overview || {}, tr = o.train || {};
  // R11444: the stage and expected end are in the summary line (daemonSummary); here the rest of the train
  if (tr.running) {
    const hm = t => new Date(t * 1000).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' });
    const brs = (tr.branches || []).map(b => `<code>${esc(b.branch)}</code> ${nowCard(b.card)}`).join(' · ');
    bits.push(`merge started <b>${hm(tr.since)}</b> (${tk('for', tr.since)} ago)` +
      (tr.stage_label ? ` · in <b>${esc(tr.stage_label)}</b> for ${tk('for', tr.stage_since)}` : '') +
      (tr.typical_s ? ` · a train takes about ${esc(dur(tr.typical_s))}` : ' · no recent train to estimate the end from') +
      (brs ? `<br>${(tr.branches || []).length} branch(es): ${brs}` : ''));
  }
  for (const [p, why] of Object.entries(d.restart_why || {})) if (why) bits.push(`${p} restart: ${esc(why)}`);
  // R747: of the tasks waiting with a commit, how many are on master already and how many still wait for the merge
  const mc = {};
  for (const t of (st.tasks && st.tasks.tasks) || []) if (t.waiting && t.waiting.merge) mc[t.waiting.merge] = (mc[t.waiting.merge] || 0) + 1;
  const mbits = Object.keys(MERGE_LABEL).filter(k => mc[k]).map(k => `${MERGE_LABEL[k][0]} <b>${mc[k]}</b>`);
  if (mbits.length) bits.push(`in Waiting: ${mbits.join(' · ')}`);
  return bits.length ? `<div class="kv">${bits.map(b => `<span>${b}</span>`).join('')}</div>` : '';
}

// ------------------------------------------------------------------ tasks column
const TASK_BUCKETS = {   // value: [label, empty text]; order and meaning match views.BUCKETS
  // R2063: needs_you also holds finished cards whose result is unread (the card's 'unread' badge marks those)
  // R2085: in the order a task goes through; R2086: Queued / Working / Waiting are one In progress bucket,
  // the card's stage badge (queued / working / waiting) tells which
  in_progress: ['In progress', 'Nothing queued, being worked on or waiting.'],
  needs_you: ['Needs you', 'Nothing to answer or read.'], done: ['Done', 'Nothing read yet.'],
};
// a saved filter from before a bucket went away still works: R2063 unread -> needs_you, R2064 cancelled -> done,
// R2086 queued / working / waiting -> in_progress
const OLD_BUCKETS = { unread: 'needs_you', cancelled: 'done', queued: 'in_progress', working: 'in_progress', waiting: 'in_progress' };
// R747: where a waiting task's commit stands (views.merge_status): [label, badge class, tooltip]
const MERGE_LABEL = {
  merged: ['merged', 'active', 'on master, loads at the next restart'], merging: ['merging', 'waiting', 'in this merge batch; goes into master once the full suite passes'],
  in_plan: ['merged into plan (not live)', 'waiting', "in its plan's branch; goes into master with the whole plan (R16254)"],
  queued: ['queued to merge', 'question', 'not on master yet: the merge queue takes it once its instance is idle'],
  failed: ['merge failed', 'error', 'the merge queue could not land it; a repair card has it (R13204)'], missing: ['not merged', 'error', 'not on master, and no rewritten or redone commit found'],
  unknown: ['cannot tell', 'error', 'no exact record of the commit this card landed as: the daemon will not guess (R12137)'],
};
function mergeBadge(m) {
  const l = MERGE_LABEL[m];
  return l ? `<span title="${esc(l[2])}">${badge(l[0], l[1])}</span>` : 'commit';
}
// R635: the filter is multi-select: S.filter is a list of buckets, shown is their union
function loadFilter() {
  const v = store('filter');
  const want = (Array.isArray(v) ? v : [v]).map(b => OLD_BUCKETS[b] || b)
    .filter((b, i, a) => b in TASK_BUCKETS && a.indexOf(b) === i);   // an old single value still works
  S.filter = want.length ? want : ['needs_you'];
  S.scope = store('scope') === 'mine' ? 'mine' : 'everyone';   // R10270: default All
}
function renderFilter(counts) {
  const sel = Object.keys(TASK_BUCKETS).filter(b => S.filter.includes(b));   // keep bucket order
  const n = sel.reduce((s, b) => s + (counts[b] || 0), 0);
  $('#task-filter > summary').innerHTML = (sel.length === Object.keys(TASK_BUCKETS).length ? 'All' :
    sel.length > 2 ? `${esc(TASK_BUCKETS[sel[0]][0])} +${sel.length - 1}` : sel.map(b => esc(TASK_BUCKETS[b][0])).join(' + ')) + ` (${n})`;
  $('#task-filter .msel-menu').innerHTML = Object.entries(TASK_BUCKETS).map(([b, [label]]) =>
    `<label><input type="checkbox" value="${b}"${S.filter.includes(b) ? ' checked' : ''}> ${esc(label)} <span class="n">${counts[b] || 0}</span></label>`).join('');
  // R2084: the two pick-all / pick-needs-you shortcut buttons under the boxes are gone; tick the boxes instead
}
function setFilter(list) {
  S.filter = list.length ? list : ['needs_you'];   // never empty: an empty column looks broken
  store('filter', S.filter); render(true);
}
// R10270 (R10238-3): the Mine / All switch beside New task, only on a shared board (the owner with Cooperate on, or a
// member's page); default All, the choice kept in this browser. Mine = the threads this person started (the server's
// task.people: every sender up the Quote / parent chain; '' = the host's owner) plus every Needs-you card.
function sharedBoard(st) { return !!(st.member || (st.cooperate && st.cooperate.enabled)); }
function scopeMine(st) { return sharedBoard(st) && S.scope === 'mine'; }
function inScope(st, t) { return !scopeMine(st) || t.bucket === 'needs_you' || (t.people || []).includes(st.member || ''); }
function renderTasks(st) {
  // R596 / R611: disjoint buckets the server assigns (views.task_bucket)
  // R1036: the server sends Done / Cancelled one page at a time; older pages the user loaded live in S.more
  const base = st.tasks.tasks, seen = new Set(base.map(t => t.id));
  const extra = FOLDED_BUCKETS.flatMap(b => S.more[b].filter(t => !seen.has(t.id) && t.bucket === b));
  const scope = $('#task-scope');
  scope.hidden = !sharedBoard(st); scope.value = S.scope;
  const list = base.concat(extra).filter(t => S.filter.includes(t.bucket) && inScope(st, t));
  const all = st.tasks.counts || {};
  const counts = !scopeMine(st) ? all :
    ((st.tasks.people_counts || {})[st.member || ''] || { needs_you: all.needs_you || 0 });
  renderFilter(counts);
  const empty = S.filter.length === 1 ? (TASK_BUCKETS[S.filter[0]] || [])[1] || '' : 'Nothing in the picked groups.';
  const more = FOLDED_BUCKETS.filter(b => S.filter.includes(b)).map(b => {
    const left = Math.max(0, (counts[b] || 0) - list.filter(t => t.bucket === b).length);
    return left ? `<button class="small ghost more" data-more="${b}">More ${esc(TASK_BUCKETS[b][0])} (${left} left)</button>` : '';
  }).join('');
  // R13170: never hand taskCard itself to map: map passes the index as taskCard's `drawer`, so every card but the first drew
  // as a drawer card (always open, no Expand toggle)
  const html = (list.map(t => taskCard(t)).join('') ||
    `<div class="empty">${empty} Press <b>+ New task</b> to add one.</div>`) + more;
  rerender($('#tasks'), html);   // R14492: a Quote box's image chips are in its html (composerBox), no redraw after
}
async function loadMore(b) {
  // offset = the first page the poll carries + every page loaded since; a card that moved pages in between is
  // dropped as a duplicate here and in renderTasks
  const shown = new Set(S.state.tasks.tasks.map(t => t.id).concat(S.more[b].map(t => t.id)));
  const limit = S.state.tasks.limit || 30;
  S.moreOff = S.moreOff || { done: 0 };
  try {
    const r = await api(`/api/tasks?page=${encodeURIComponent(b)}&offset=${limit + S.moreOff[b]}&limit=${limit}`);
    S.moreOff[b] += r.tasks.length;
    S.more[b] = S.more[b].concat(r.tasks.filter(t => !shown.has(t.id)));
  } catch (e) { toast(`Could not load more: ${e.message}`, true); }
  renderTasks(S.state);
}
// R904: finished-and-read cards (Done / Cancelled) are one line until you open them: rendering every one of them
// in full (thread, quote box) on each poll made the column lag once Done was ticked
const FOLDED_BUCKETS = ['done'];   // R2064: read cancelled cards fold into Done too
// R15720 (R15706-2): a Done card in /api/state is folded only (`lite`, views_tasks.folded_card). Expanding it fetches the
// full card (GET /api/card, the drawer's card) once per `updated_seq` of the card; the column redraws when it is in.
// -> {card} once in, {error} when the fetch failed (tried again on the card's next change), {} while it loads.
const FULL = new Map();   // id -> {seq: the updated_seq it was fetched for, card | error}
function fullCard(t) {
  const f = FULL.get(t.id);
  if (f && f.seq === t.updated_seq) return f;
  const mine = { seq: t.updated_seq };
  FULL.set(t.id, mine);
  const done = v => { if (FULL.get(t.id) === mine) { Object.assign(mine, v); if (S.state) renderTasks(S.state); } };   // a newer fetch took over: drop
  api('/api/card?id=' + encodeURIComponent(t.id)).then(c => done({ card: c.task }), e => done({ error: e.message }));
  return mine;
}
// R2537: a sub-item's completion status -> badge label + css class (b-<class>)
const SUB_LBL = { done: 'done', cancelled: 'cancelled', working: 'working', queued: 'queued', waiting: 'waiting', needs_you: 'needs you',
  awaiting_merge: 'awaiting merge', merge_failed: 'merge failed',   // R8198
  in_plan: 'merged into plan (not live)' };   // R16254
const SUB_CLS = { done: 'done', cancelled: 'cancelled', working: 'running', queued: 'open', waiting: 'waiting', needs_you: 'question',
  awaiting_merge: 'waiting', merge_failed: 'error', in_plan: 'waiting' };
// R16254 (R16191): a plan card whose changes are not live yet (plans.pending_line): the cards it waits on, those that
// wait for your answer named apart; '' once it landed
function planLine(p) {
  if (!p) return '';
  const ids = l => l.map(i => cardLinks(esc(i))).join(', ');
  const w = [p.blocking.length ? `waiting on ${ids(p.blocking)}` : '',
    p.waiting_user.length ? `<b>waiting on your answer: ${ids(p.waiting_user)}</b>` : ''].filter(Boolean).join(' · ');
  return `<div class="meta">plan: ${p.ready ? 'landing with the next train' : 'not live yet' + (w ? ': ' + w : '')}</div>`;
}
function subBadge(status, member) { return (status === 'queued' && member) ? memberBadge(member) : badge(SUB_LBL[status] || status, SUB_CLS[status]); }
// R9168; R14501: red when the board service says that member's executor is offline / never came (queue.executor)
function memberBadge(m, ex) {
  return ex === 'gone' ? badge(`${m} is no longer a member`, 'error')   // R16744
    : ex === 'offline' ? badge(`${m}'s executor offline`, 'error') : ex === 'never' ? badge(`${m}'s executor never ran`, 'error')
    : badge(`waiting for ${m}'s runner`, 'open');
}
// R14213: the model and effort each instance that worked the card ran on (board `runs`, oldest first)
function runsTxt(runs) {
  return 'ran on ' + runs.map(r => `<b>${esc(r.model || 'CLI default model')}</b> · effort <b>${esc(r.effort || 'CLI default')}</b>` +
    (runs.length > 1 ? ` <span class="id">(${esc(r.instance || '?')})</span>` : '')).join('; ');
}
// R13079: `drawer` = the card drawer draws it (loadCard): always expanded, no Expand toggle, its own html ids and
// Quote box key (the same card can be open in Tasks too); `t.own === false`: not one of your tasks (an agent's card,
// a notice): no Quote / Rewind / Cancel, which take only your tasks; Mark read only when the board offers it (unread)
function taskCard(t, drawer) {
  drawer = drawer === true;   // R13170: only an explicit true is the drawer (a map index once slipped in here)
  // you answered a question on it and the asker has not acted on the answer yet: still open from your side (R202)
  const fu = t.followups || [];
  const subLive = t.state === 'done' && t.progress && t.progress.live.length;   // R1987: done only once its follow-ups are
  const state = t.unrouted ? 'unrouted' : (fu.length && (t.state === 'done' || t.state === 'cancelled')) ? 'open' : subLive ? 'working' : t.waiting ? 'waiting' : t.stage === 'queued' ? 'queued' : t.state;
  // R2086: in the merged In progress bucket this badge is what tells queued / working / waiting apart
  // R8198: done on a branch the merge queue has not landed yet: delivered, not live
  // R9168: a member's card never runs on this machine: it waits for that member's runner
  const stateBadge = (state === 'queued' && t.assignee) ? memberBadge(t.assignee, t.queue && t.queue.stuck && t.queue.executor) : state === 'queued' ? badge('queued', 'open')
    : (state === 'done' && t.merge === 'pending') ? badge('delivered · awaiting merge', 'waiting')
    : (state === 'done' && t.merge === 'failed') ? badge('delivered · merge failed', 'error')
    : (state === 'done' && t.in_plan) ? badge(`merged into plan ${t.in_plan} (not live)`, 'waiting')   // R16254
    : t.kind === 'notice' ? '' : badge(state);   // R2053: a notice stays 'open' forever: no state badge
  const own = t.own !== false;
  // R5379/R5407: every card has the toggle and starts folded in every column; S.openCards = the ones you unfolded
  const opened = drawer || S.openCards.has(t.id);
  const tog = drawer ? '' : `<button class="small ghost" data-expand="${esc(t.id)}">${opened ? 'Collapse' : 'Expand'}</button>`;
  const kind = own ? '' : esc(t.kind || '') + ' ';
  const head = `<div class="head"><span class="title">${esc(t.title)}</span>${modifyBadge(t)}${t.host_for ? `<span title="This computer works this card for ${esc(t.host_for)}, with ${esc(t.host_for)}'s rights on the board">${badge('run by the host', 'open')}</span>` : ''}${stateBadge}${t.unread ? badge('unread', 'question') : ''}<span class="id">${kind}${esc(qid(t.id))}${byMember(t)}${!opened ? ' · ' + age(t.t) + ' ago' : ''}</span>${tog}</div>`;
  const cid = `${drawer ? 'd' : ''}task-${esc(t.id)}`;
  if (!opened) return `<div class="card task folded" id="${cid}">${head}</div>`;
  if (t.lite) {   // R15720: /api/state sends a Done card folded only; its full card is fetched on expand (fullCard)
    const f = fullCard(t);
    if (!f.card) return `<div class="card task" id="${cid}">${head}<div class="meta">${f.error ? 'could not load the card: ' + esc(f.error) : 'loading…'}</div></div>`;
    t = Object.assign({}, f.card, { bucket: t.bucket, stage: t.stage, unread: t.unread });
  }
  const out = [`<div class="card task${t.unread ? ' unread' : ''}" id="${cid}">`, head];
  const routeTxt = t.unrouted ? `<b>unrouted</b>: ${ticks(t.route.reason)}` :
    `→ <b>${esc(t.to)}</b> · ${esc(t.route.how)}${t.route.reason ? ': ' + ticks(t.route.reason) : ''}`;
  out.push(`<div class="meta">${routeTxt} · ${age(t.t)} ago${t.parent ? ' · parent ' + cardLinks(esc(t.parent)) : ''}${t.type ? ' · #' + esc(t.type) : ''}${t.runs && t.runs.length ? '' : (t.model ? ' · ' + esc(t.model) : '') + (t.effort ? ' · effort ' + esc(t.effort) : '')}${trigTxt(t.trigger)}</div>`);
  if (t.runs && t.runs.length) out.push(`<div class="meta">${runsTxt(t.runs)}</div>`);
  // R1987: one line for the sub-items (children / follow-ups); you deal with this card only
  const pg = t.progress;
  if (pg && pg.total) {
    // R2537: list every sub-item with its completion badge, not just the live ones, so done / working /
    // needs-you / waiting each shows at a glance; the count is the one-line summary
    // R2917: each id jumps to where that sub-item sits in the timeline below (thread entry / question box)
    const rows = (pg.items || []).map(s => `<a href="#sub-${esc(t.id)}-${esc(s.id)}"><b>${esc(s.id)}</b></a> ${subBadge(s.status)}`).join(' · ');
    out.push(`<div class="meta progress">subtasks ${pg.done}/${pg.total} done${rows ? ' · ' + rows : ''}</div>`);
  }
  out.push(planLine(t.plan));
  if (fu.length) out.push(`<div class="meta">${badge('follow-up', 'claimed')} you answered ${fu.map(f => `<b>${esc(f.id)}</b>`).join(', ')}; waiting for <b>${esc(fu[0].from)}</b> to act on it</div>`);
  if (t.quoted && t.quoted.length) out.push(quotedHtml(t));
  else if (t.text && t.text.trim() !== t.title.trim()) {
    // R13079: an agent's card or a notice: its text is what it says (your task: you wrote it), so it starts open
    out.push(`<details${fold(`txt-${t.id}`, !own)}><summary>full text</summary><div class="text">${md(t.text)}</div></details>`);
  }
  if (t.unrouted) {
    const cands = t.route.candidates || [];
    out.push(`<div class="choices">${cands.map(c => `<button class="small" data-route="${esc(t.id)}" data-to="${esc(c)}">→ ${esc(c)}</button>`).join('')}</div>`);
  }
  if (t.queue) out.push(queueLine(t.queue));
  if (t.claim) {
    const c = t.claim;
    out.push(`<div class="meta">${badge('working', 'running')} <b>${esc(c.instance_name || c.instance)}</b>` +
      // R7702: 'idle' here read as "waiting for you" while it worked through its own background jobs
      // R8254: the daemon's status of the instance (c.activity); the instance's own status file state otherwise
      `${c.activity ? ' · ' + (c.activity.state === 'background' ? bgLine(c.activity) : esc(c.activity.state)) : c.status_state ? ' · ' + esc(c.status_state) : ''}${c.context_pct != null ? ' · ctx ' + pct(c.context_pct) : ''}` +
      ` · since ${age(c.since)} · lease ${tk('left', c.lease_until)}${c.status_note ? ' · “' + esc(c.status_note) + '”' : ''}</div>`);
    if (c.eta) out.push(`<div class="meta">${etaLine(c.eta)}</div>`);
  }
  // not live yet (board R300): handed on, half done, or merged and waiting for a restart
  if (t.waiting) {
    const w = t.waiting;
    const wHead = `${badge('waiting', 'question')} <b>not live yet</b>`;
    // R2353: when a wait with a deadline goes back to open by itself
    const wDl = w.deadline_at != null ? ` · back to open ${tk('due', w.deadline_at)} if unmet` : '';
    out.push(`<div class="waitbox">${wHead} · since ${age(w.since)} ago${wDl}` +
      `${w.commit ? ' · ' + mergeBadge(w.merge) + ' <code>' + esc(w.commit) + '</code>' : ''}` +
      // R9806: held 2h+ by a card whose branch has not merged: the line is red and names that card
      `<ul>${w.pending.map(p => `<li${p.held ? ' class="err"' : ''}>waiting on ${esc(p.text)}${p.why ? ` <span class="why">· ${esc(p.why)}</span>` : ''}</li>`).join('') || '<li>nothing pending; settles on the next board write</li>'}</ul>` +
      // R579: the commit it waits for never reached master (and no rebased / redone copy of it was found)
      ((w.missing || []).length ? `<div class="err"><b>Awaited commit ${w.missing.map(s => `<code>${esc(s)}</code>`).join(', ')} is not on master</b>: not merged, and no rewritten or redone commit found; this item will not go live by itself</div>` : '') +
      // R12137: nothing exact says whether the running code has this card's change: listed, never guessed
      (w.unknown ? `<div class="err"><b>Cannot tell whether the running code has this change</b>: ${esc(w.unknown)}. It stays waiting until someone points the wait at the commit on master (<code>ab wait … --commit &lt;sha&gt;</code>)</div>` : '') +
      `</div>`);   // the result once live is the wait bubble in the thread (R654)
  }
  // R2917: sub-items (children, questions to you) sit in the thread at the time they were posted (views.task_thread
  // who=child / who=question), so the card reads oldest to newest; no separate "handed on" list above it
  out.push(threadHtml(t));
  // a done task shows its result in the thread (done / wait bubble); fall back to the item's result otherwise
  const shown = (t.thread || []).some(x => x.kind === 'done' || x.kind === 'wait');
  if (t.state === 'done' && !shown) out.push(`<div class="result">${resAny(t, qid(t.id), `res-${qid(t.id)}`) || '(done, no result text)'}</div>`);
  if (t.state === 'cancelled') out.push(`<div class="result cancelled">cancelled${t.result ? ': ' + esc(t.result) : ''}</div>`);
  const mi = t.merge_info;   // R8198: where the delivered branch stands, and the step the board runs after it lands
  if (mi && t.state === 'done') {
    const where = mi.state === 'failed' ? `merge failed${mi.fix ? `, repair in ${esc(mi.fix)}` : ''}`
      : mi.in_plan ? `merged into plan ${cardLinks(esc(mi.in_plan))} (not live)`   // R16254
      : mi.state === 'merged' ? 'merged into the base'
      : mi.state === 'dropped' ? `not merged (dropped${mi.superseded_by ? `, superseded by ${esc(mi.superseded_by)}` : ''}): ${esc(mi.reason || '')}`   // R8746
      : 'delivered, waiting for the merge queue to land it';
    const step = mi.after_merge ? ` · after the merge: ${esc(mi.after_merge)}${mi.followup ? ` (posted as ${esc(mi.followup)})` : ''}` : '';
    out.push(`<div class="meta">branch <code>${esc(mi.branch || '?')}</code>: ${where}${step}</div>`);
  }
  if (t.commits && t.commits.length) {   // R2917: bookkeeping, at the bottom
    // R2953: one row per commit in the card's own font (was a bare <pre>: the browser's default monospace at another
    // size). A line is gittrack.describe's "<repo>  <sha10>  <subject>": only the sha is code, the repo goes last.
    const cRow = l => {
      const [repo, sha, ...rest] = String(l).split('  ');
      return rest.length ? `<li><code>${esc(sha)}</code> ${esc(rest.join('  '))} <span class="why">· ${esc(repo)}</span></li>` : `<li>${esc(l)}</li>`;
    };
    out.push(`<details${fold(`commits-${t.id}`)}><summary>commits (${t.commits.length})</summary><ul class="children">${t.commits.map(cRow).join('')}</ul></details>`);
  }
  if (own && (t.state === 'open' || t.state === 'claimed') && !t.waiting) {
    out.push(`<div class="row"><span class="grow"></span><button class="ghost small" data-cancel="${esc(t.id)}">Cancel task</button></div>`);
  }
  // R771: a task waiting to go live (ab wait) already has its result: it can be quoted too
  if (own && (t.state === 'done' || t.state === 'cancelled' || t.waiting)) out.push(followUp(t, drawer));
  else if (!own && t.unread) out.push(`<div class="row"><span class="grow"></span><button class="small ok" data-read="${esc(t.id)}">Mark read</button></div>`);
  out.push('</div>');
  return out.join('');
}
// R654: the task's rounds as a conversation (views.task_thread). Your notes start a new round and sit on the
// right; the instance's notes / wait / result on the left; bookkeeping (claim, lease renewals, read, ...) is one
// gray line per run. Earlier rounds fold so the latest one is what you see.
// R8918: what a thread message is, fixed for its life (never its position): its html id (idiomorph pairs nodes by id,
// so a message inserted or dropped above does not shift the rest) and the key prefix of the folds inside it.
// note / wait / done: the board event's seq; a posted item, a child, a question: its card id.
function msgKey(x) {
  if (x.who === 'system') return 's' + x.t;
  if (x.who === 'child' || x.who === 'question' || x.kind === 'item') return x.id;
  if (x.kind === 'xresult') return 'x' + (x.family ? x.family + ':' : '') + x.id;
  return x.seq != null ? 'e' + x.seq : 't' + x.t;
}
function msgHtml(x, t, qmap) {
  const mk = `m-${t.id}-${msgKey(x)}`, mid = ` id="${esc(mk)}"`;
  if (x.who === 'system') return `<div class="msg sys"${mid}>${age(x.t)} ago · ${esc(x.text)}</div>`;
  if (x.who === 'question') return qmap[x.id] ? `<div id="sub-${esc(t.id)}-${esc(x.id)}">${questionBox(qmap[x.id], 'tq')}</div>` : '';
  if (x.who === 'child') {
    // R2917 (was the "handed on / split into" list, R654/R2282): one line where the sub-item was posted, its result
    // folded under it; a question to you that has no question box here says "asked you" / "your answer"
    const c = (t.children || []).find(k => k.id === x.id);
    if (!c) return '';
    // R4121 (user, R4123): the recheck card the board posted (R3464): its conclusion, at the time it came in, open
    if (c.recheck && c.result) {
      return `<div class="msg agent res child" id="sub-${esc(t.id)}-${esc(c.id)}"><div class="who">recheck conclusion <b>${esc(c.id)}</b> ${subBadge(c.status)} · ${age(x.t)} ago</div>` +
        `<div class="body">${resAny(c, c.id, mk, true)}</div></div>`;
    }
    return `<div class="msg agent child" id="sub-${esc(t.id)}-${esc(c.id)}"><div class="who">${c.asks_user ? badge('asked you', 'question') + ' ' : ''}handed on <b>${cardLinks(esc(c.id))}</b> → ${esc(c.to)} ${subBadge(c.status, c.assignee)} ${idsText(c.title)} · ${age(x.t)} ago${c.eta ? ' ' + etaLine(c.eta) : ''}</div>` +
      // R6927: a sub-card's conclusion stands on its own line, the rest of its result folded under it
      (c.conclusion && !c.cancelled_by ? `<div class="body">${resAny(c, c.id, mk, true)}</div>`
        : c.result ? `<details${fold(`cres-${t.id}-${c.id}`)}><summary>${c.cancelled_by ? `cancelled by ${c.cancelled_by === 'user' ? 'you' : esc(c.cancelled_by)}` : c.asks_user ? 'your answer' : 'result'}</summary><div class="note">${c.cancelled_by ? resMd(c.result, c.id) : resAny(c, c.id, mk)}</div></details>` : '') + `</div>`;
  }
  if (x.who === 'user') return `<div class="msg user"${mid}><div class="who">you · note ${esc(x.seq)} · ${age(x.t)} ago</div><div class="body">${md(x.text)}</div></div>`;
  const who = `${esc(x.instance || x.by || '')}${x.instance && x.by && x.instance !== x.by ? ' (' + esc(x.by) + ')' : ''}`;
  // R9109-4: done / wait / xresult come with their round of fields (`rounds`); R13077: an xresult's ids of its own
  // board come as `<family>:R12` (Board._deliver_result), so they get titles like any other
  const xid = x.family ? x.family + ':' + x.id : x.id;
  let head, body = x.kind === 'done' || x.kind === 'wait' ? resFields(x.rounds, qid(t.id), mk, true)
    : x.kind === 'xresult' ? resFields(x.rounds, xid, mk) : x.text ? md(x.text) : '';
  // R4121 (user, R4123): a result another family posted back (its card was not posted from this board), in full
  if (x.kind === 'xresult') head = `result from <b>${cardLinks(esc(xid))}</b>`;
  else if (x.kind === 'wait') head =`${who} · finished its part, live once ${esc((x.on || []).join(', '))}${x.commit ? ' · <code>' + esc(x.commit) + '</code>' : ''}`;
  // R6617: after a wait the card came back; the result adds to what you already read above: one folded line for that
  else if (x.kind === 'done') head = `${who} · result` + (x.given ? ` · <span class="muted">adds to the ${x.given} earlier result(s) above; new part only</span>` : '');
  else if (x.kind === 'item') {
    // R2053: a notice is an FYI with no done/cancel lifecycle, its state stays 'open' forever: no state badge
    head = `${esc(x.item_kind)} <b>${cardLinks(esc(x.id))}</b> from ${esc(x.by)} → ${esc(x.to)}${x.item_kind === 'notice' ? '' : ' ' + badge(x.state)} · ${idsText(x.title)}`;
    const xr = x.result ? resAny(x, x.id, mk + '-r') : '';
    body = (x.text ? resMd(x.text, x.id) : '') + (xr ? `<div class="note">result: ${xr}</div>` : '');
    // R1389: a daemon notice (merged / restarted / queue news) is bookkeeping: one line, its text opens on a click.
    // R1438: a daemon request too (a [merge] conflict handed to an instance, with its long result): work for an
    // instance, not text for you; the head line keeps its state badge.
    // R1955: the same for an item an instance posted while on this task (a work order to itself or a peer, e.g. one
    // posted without --parent and cancelled): only one an instance addressed to you stays open.
    // R2002: the daemon's own notices are addressed to you (restart / merged) and still fold: R1955 had dropped them
    if ((x.by === 'daemon' || x.to !== 'user') && body) {
      return `<details class="msg agent ntc"${mid}${fold(`ntc-${t.id}-${x.id}`)}><summary class="who">${head} · ${age(x.t)} ago</summary><div class="body">${body}</div></details>`;
    }
  } else head = `${who} · note`;
  return `<div class="msg agent${x.kind === 'done' || x.kind === 'wait' || x.kind === 'xresult' ? ' res' : ''}"${mid}><div class="who">${head} · ${age(x.t)} ago</div>${body ? `<div class="body">${body}</div>` : ''}</div>`;
}
// R1764: a Quote task shows the rounds it builds on (views.quote_rounds: live from the board, full text, oldest
// first) as ask / answer bubbles, then this task's own ask. R232: the text the Quote put into the body (the cut copy
// the instance reads via `ab show`) is not shown at all: the bubbles already hold the same rounds in full.
function quotedHtml(t) {
  const q = t.quoted, last = q.length - 1;
  const ask = (id, when, text) => `<div class="msg user"><div class="who">you · <b>${esc(id)}</b> · ${age(when)} ago</div><div class="body">${md(text)}</div></div>`;
  const rounds = q.map((r, i) => {
    const res = r.waiting ? 'result (not live yet)' : r.state === 'cancelled' ? 'cancelled' : 'result';
    const html = ask(r.id, r.t, r.asked || r.title) +
      `<div class="msg agent res"><div class="who"><b>${esc(r.id)}</b> · ${res} ${badge(r.waiting ? 'waiting' : r.state)}</div>` +
      `<div class="body">${resAny(r, r.id, `qr-${t.id}-${r.id}`) || '(no result text)'}</div></div>`;
    // R1154: every quoted round is folded (the directly quoted one too); only this task's own ask stays open
    return `<details class="round"${fold(`qr-${t.id}-${r.id}`)}><summary>${i === last ? 'quoted' : 'earlier'}: ${esc(r.id)} · ${esc(r.title)}</summary>${html}</details>`;
  }).join('');
  return `<div class="thread quoted">${rounds}<div class="round">this task</div>${ask(t.id, t.t, t.own_text || t.title)}</div>`;
}
function threadHtml(t) {
  const th = t.thread || [];
  if (!th.length) return '';
  const qmap = Object.fromEntries((t.questions || []).map(q => [q.id, q]));
  const rounds = [];
  for (const x of th) {
    if (!rounds.length || rounds[rounds.length - 1].n !== x.round) rounds.push({ n: x.round, items: [] });
    rounds[rounds.length - 1].items.push(x);
  }
  const last = rounds.length - 1;
  return `<div class="thread">${rounds.map((r, i) => {
    const html = r.items.map(x => msgHtml(x, t, qmap)).join('');
    if (rounds.length === 1) return html;
    const u = r.items.find(x => x.who === 'user'), rs = r.items.find(x => x.resumed);
    const cut = s => esc(String(s || '').slice(0, 60)) + (String(s || '').length > 60 ? '…' : '');
    // R1197: a round the board started by taking a wait back (resume / deadline / your answer) says so
    const label = `round ${i + 1}: ${u ? 'your note “' + cut(u.text) + '”' : rs ? 'resumed “' + cut(rs.text) + '”' : 'your request'}`;
    // an open question keeps its round unfolded so you can answer it
    const openQ = r.items.some(x => (x.who === 'question' && qmap[x.id] && ['open', 'claimed'].includes(qmap[x.id].state)) ||
      (x.who === 'child' && (t.children || []).some(k => k.id === x.id && k.status === 'needs_you')));
    if (i === last || openQ) return `<div class="round">${label}</div>${html}`;
    return `<details class="round"${fold(`rnd-${t.id}-${r.n}`)}><summary>${label} · ${r.items.filter(x => x.who !== 'system').length} messages</summary>${html}</details>`;
  }).join('')}</div>`;
}
// R652: elapsed time of a claimed item; red = stuck (far past the expected time, no activity), amber = slow / over.
// R4440: no estimates any more, so only the elapsed time (the color still grades it against eta_default)
function etaLine(e) {
  const lbl = { ok: '', over: ' · over estimate', slow: ' · slow (still active)', stuck: ' · may be stuck' }[e.level] || '';
  const quiet = e.level === 'slow' || e.level === 'stuck' ? ` · silent ${tk('for', e.last_t)}` : '';
  return `<span class="eta ${esc(e.level)}">elapsed ${tk('for', e.claim_t)}${lbl}${quiet}</span>`;
}
// R465: not claimed yet. Gray = just queued (age counted from `since` at every render, never stored); red = abnormal
function queueLine(q) {
  const ahead = q.ahead ? ` · ${q.ahead} ahead` : '';
  if (q.stuck) return `<div class="qline stuck">stuck ${age(q.since)} · ${ticks(q.stuck)}</div>`;
  return `<div class="qline">${q.member ? "waiting" : "queued"} ${age(q.since)}${ahead} · why: ${q.why.map(ticks).join('; ')}</div>`;
}
// finished task: mark read (leaves Active), quote (new task building on it), rewind (R2051/R2054: a git revert of
// its commits by the program, no agent, no redo; a conflict comes back as a warning under Alerts)
const REWIND_STATE = { queued: 'undo queued for the merge queue', merging: 'undo being merged', merged: 'undone (merged)',
  conflict: 'undo refused: conflict', tests_failed: 'undo refused: tests failed', merge_failed: 'undo not merged', failed: 'undo not possible' };
function followUp(t, drawer) {
  // R13079: the drawer's box has its own key (data-src)
  const k = `${drawer ? 'd' : ''}fu-${t.id}`;
  const busy = t.rewind === 'queued' || t.rewind === 'merging';
  const rw = t.state === 'done' && !busy && t.rewind !== 'merged'
    ? `<button class="small" data-rewind="${esc(t.id)}" title="Revert this task's own commits (and its sub-items') through the merge queue. No agent, no redo. A conflict only warns you, listing the lines.">Rewind</button>` : '';
  const rst = t.rewind ? `<div class="meta">${badge(t.rewind, busy ? 'claimed' : t.rewind === 'merged' ? 'done' : 'cancelled')} ${esc(REWIND_STATE[t.rewind] || t.rewind)}</div>` : '';
  // R14492: the same box as New task (composerBox), only its parameters differ. R3576: the Quote's own switch, never
  // the quoted task's authorization; R8385: Plan when the quoted task is a Plan, else Default.
  return rst + `<details class="followup"${fold(`d-${k}`)}><summary>quote</summary>` + quoteDupNote(t) +
    composerBox({ key: k, send: 'quote', qid: t.id, rows: 2, small: true, modify: t.discuss ? 'discuss' : '',
      placeholder: 'Quote: what to do next with this result (Enter sends; empty + Plan = go with its recommendation; empty + Allow changes = make what it proposed).',
      label: 'Quote', title: 'Send this as a new task that quotes the result' }) + `</details>` +
    (t.unread || rw ? `<div class="row"><span class="grow"></span>${rw}${t.unread ? `<button class="small ok" data-read="${esc(t.id)}">Mark read</button>` : ''}</div>` : '');
}
// R14492 (R14389-1): ONE box for New task and Quote: text, images (R2820/R2855), Changes / Model / Effort, send and
// clear after the send. The two differ only in these parameters: o.key (the box's key: its fields' data-k, its
// images in boxImages), o.send ('task' -> /api/submit, 'quote' -> /api/quote of o.qid), o.rows, o.small, o.modify
// (the switch to start on), o.model / o.effort (a New task draft's picks; else Default, R8141), o.born
// (composer_age_ms, R2717), o.placeholder, o.label / o.title (the send button), o.discard (a Discard button).
// Every field carries data-k, so a column redraw (rerender) and a self-reload (saveDrafts) keep what is in it;
// every event is delegated (the boxes' events block), so a redraw that re-creates the box loses nothing.
// Images live here (JS, not the DOM: the Quote's card re-renders every poll; too big for localStorage), by box key.
const boxImages = {};   // box key -> [{ name, data: a data URL }]
function boxChips(key) {
  return (boxImages[key] || []).map((im, i) => `<span class="imgchip"><img src="${im.data}" alt=""><span class="nm">${esc(im.name)}</span>` +
    `<button type="button" class="rm" data-rmimg="${esc(key)}" data-i="${i}" title="Remove">✕</button></span>`).join('');
}
function composerBox(o) {
  const k = esc(o.key), sm = o.small ? ' small' : '', mo = modelOptions(o.model || '');
  const eo = effortOptions(mo.sel, o.effort || '', ` data-k="${k}-effort"`);   // R4221; R14186-1: a slider
  return `<div class="cbox" data-box="${k}" data-send="${o.send}"${o.qid ? ` data-qid="${esc(o.qid)}"` : ''}${o.born ? ` data-born="${o.born}"` : ''}>` +
    `<textarea rows="${o.rows || 2}" data-k="${k}" data-enter="1" placeholder="${esc(noEnter(o.placeholder || ''))}"></textarea>` +
    `<div class="imgchips"${(boxImages[o.key] || []).length ? '' : ' hidden'}>${boxChips(o.key)}</div>` +
    `<input type="file" class="imgfile" accept="image/png,image/jpeg,image/gif,image/webp" multiple hidden>` +
    `<div class="row"><button class="ghost${sm} addimg" type="button" data-addimg="${k}" title="Attach images (or paste / drop them here)">📎 Image</button>` +
    modifySelect(`data-k="${k}-mod"`, o.modify || '') +   // R3576/R7652
    `<select class="model small" data-k="${k}-model" aria-label="Model" title="Model for the new task"${mo.ms.length ? '' : ' hidden'}>${mo.html}</select>` +
    `<span class="effort-pick small" title="Reasoning effort for the new task (only the levels the model takes)"${eo.ls.length ? '' : ' hidden'}>${eo.html}</span>` +
    `<span class="grow"></span>` + (o.discard ? `<button class="ghost${sm}" type="button" data-discard="${k}">Discard</button>` : '') +
    `<button class="${sm.trim()} primary" type="button" data-send-box="${k}" data-src="${k}" data-enter-btn="1" title="${esc(o.title || '')}">${esc(o.label)}</button></div></div>`;
}
// R10271 (R10238-2, the user in R10266): a card already Quoted with Allow changes warns as soon as its Quote box is
// open, before the user sends another authorized Quote (two authorized Quotes split the same checklist twice,
// R10205). Only a warning, never a block: sometimes the user does want it redone another way.
function quoteDupNote(t) {
  const aq = t.authorized_quotes || [];
  if (!aq.length) return '';
  const st = q => q.state === 'done' ? 'done' : 'in progress';
  return `<div class="qline stuck" title="Another Quote with Allow changes makes the same items again; send it only if you want them redone.">` +
    `Already authorized by your Quote ${aq.map(q => `${esc(q.id)} (${st(q)})`).join(', ')}: it is making what this result proposes.</div>`;
}
function optionButtons(q, k) {
  return `<div class="options">${q.options.map(o => `<button class="opt${o.key === q.recommend ? ' rec' : ''}" data-pick="${esc(q.id)}" data-key="${esc(o.key)}" data-src="ans-${esc(k)}">` +
    `<span class="okey">${esc(o.key)}</span><span class="olabel">${esc(o.label)}${o.key === q.recommend ? ' <em>recommended</em>' : ''}</span>` +
    (o.desc ? `<span class="odesc">${esc(o.desc)}</span>` : '') + `</button>`).join('')}</div>`;
}
// R16744: a question asked for a member's card this computer works names who answers it: that member, or the owner
function askedOf(q) {
  if (!q.asks) return '';
  const me = (S.state && S.state.member) || '@owner';
  if (q.asks === me) return '';
  return me === '@owner' ? `Asked of ${q.asks}, who answers it in their own console. You may answer it too.` : 'Asked of the owner of this board: only they can answer it.';
}
function questionBox(q, scope) {
  const note = askedOf(q), shut = !!note && !!(S.state && S.state.member);
  const open = !shut && (q.state === 'open' || q.state === 'claimed');
  if (shut && (q.state === 'open' || q.state === 'claimed')) return `<div class="q"><div class="qt">${badge('question', 'question')} ${esc(q.title)} <span class="id">${esc(q.id)} · from ${esc(q.from)} · ${age(q.t)} ago</span></div>` +
    (q.body ? `<div class="qb">${md(q.body)}</div>` : '') + `<div class="qline">${esc(note)}</div></div>`;
  const k = `${scope}-${q.id}`;
  const lbl = open ? 'question' : q.followup ? 'answered · pending' : q.state;
  return `<div class="q${open ? '' : ' answered'}"><div class="qt">${badge(lbl, open ? 'question' : q.followup ? 'claimed' : 'done')} ${esc(q.title)} <span class="id">${esc(q.id)} · from ${esc(q.from)} · ${age(q.t)} ago</span></div>` +
    (q.body ? `<div class="qb">${md(q.body)}</div>` : '') + (open && note ? `<div class="qline">${esc(note)}</div>` : '') +
    (open ? (q.options && q.options.length ? optionButtons(q, k) : '') +
      // R2904: an option OR your own words, not both
      `<textarea rows="2" data-k="ans-${esc(k)}" data-enter="1" placeholder="${q.options && q.options.length ? 'Or none of these: write your own answer, doubt or question' : 'Your answer'}…${noEnter(' (Enter sends, Shift+Enter new line)')}"></textarea>` +
      // R7096 A: Allow changes (off by default) goes with the pick or the typed answer and is the only authorization.
      // R7652: none on a question asked for a Plan card (R8385: was "Discuss only"; the user set it so that it changes nothing)
      // R14079: the asker said every answer means changing code (`ab post --needs-changes`): say so where you answer
      (q.needs_changes && !q.discuss ? `<div class="qline needs-mod" title="The worker that asked will change code whichever answer you give. Without Allow changes ticked, your answer authorizes nothing and it can only propose.">Needs Allow changes: every answer here changes code. Tick it below, or the answer authorizes nothing.</div>` : '') +
      `<div class="row">` + (q.discuss ? `<span class="small muted" title="The task that asked is a Plan: an answer authorizes nothing. To have the plan made, Quote the finished task with Allow changes.">Plan</span>` : noCode() ? '' : `<label class="small modify" title="Ticked: this answer (an option or your words) also allows the task that asked to change what the family maintains (code, scripts, runbooks). Off: it only answers."><input type="checkbox" class="modify" data-amod="${esc(q.id)}"${answerModify[q.id] ? ' checked' : ''}> Allow changes</label>`) +
      `<span class="grow"></span><button class="primary small" data-answer="${esc(q.id)}" data-src="ans-${esc(k)}" data-enter-btn="1">Answer</button></div>`
      : qAnswer(q) + qReplies(q, k)) + `</div>`;
}
// R2216: your answer is its own bubble (same look as your notes), not a line in the question's text
function qAnswer(q) {
  // R5473: a cancelled question has no answer from you; its result is why it was cancelled, and by whom
  if (q.cancelled) {
    const c = q.cancelled, by = c.by === 'user' ? 'you' : esc(c.by);
    return `<div class="msg agent qcancel"><div class="who">cancelled by ${by}${c.t ? ` · ${age(c.t)} ago` : ''}</div>` +
      (c.reason ? `<div class="body">${md(c.reason)}</div>` : '') + `</div>`;
  }
  const when = q.answered_t ? ` · ${age(q.answered_t)} ago` : '';
  return `<div class="msg user qans"><div class="who">you · answer${when}</div><div class="body">${md(q.answer || '')}</div></div>`;
}
// R962: what was done with your answer shows right under it, in the box you answered in
function qReplies(q, k) {
  const rs = q.replies || [];
  if (!rs.length) return q.followup ? `<div class="qb qreply pending">Reply: no instance has picked up your answer yet</div>` : '';
  return rs.map(r => {
    const busy = r.state === 'open' || r.state === 'claimed';
    const st = r.waiting && r.waiting.length ? 'waiting' : r.state;
    const txt = r.result ? resAny(r, r.id, `rep-${k}-${r.id}`) : busy ? (r.state === 'open' ? 'Queued for an instance' : 'Working…') : '(no result text)';
    return `<div class="qb qreply"><div class="who"><b>Reply</b> ${badge(st)} <span class="id">${esc(r.id)}${r.by ? ' · ' + esc(r.by) : ''}</span></div>${txt}</div>`;
  }).join('');
}

// R3556/R3576: may the task change what its family maintains (board.may_modify). true / false = the switch it was
// posted with (or a later option pick on its question, R3663); null = not stated (no badge).
function modifyBadge(t) {
  if (t.discuss) return badge('plan', 'nomodify');   // R7652; R8385: "Discuss only" is named Plan
  if (t.modify === true) return badge('changes allowed', 'modify');
  if (t.modify === 'prompts') return badge('prompt changes only', 'modify');   // R16901: a review and its fixes
  if (t.modify === false) return badge('no changes', 'nomodify');
  return '';
}
// R7652 (the user, R7629): the New task / Quote switch has three settings: Default ('': no changes; the worker may
// ask for permission), Plan ('discuss': talk it over into a numbered plan, change nothing, ask for no permission;
// R8385: was named "Discuss only", the value stays 'discuss') and Allow changes ('allow': may change the code
// repos). The API gets false / "discuss" / true (actions._modify).
const MODIFY_TITLE = 'Default: no changes; the task may ask you for permission. Plan: it talks it over with you and writes a numbered plan, changes nothing, asks for no permission; Quote it with Allow changes to have the plan made, item by item. Allow changes: it may change the code repos.';
// R16744: no Allow changes for a member whose code the owner does not take (the host refuses it anyway, actions._allowed)
function noCode() { return !!(S.state && S.state.member && !S.state.can_code); }
function modifySelect(attr, cur) {
  const o = (v, l) => `<option value="${v}"${(cur || '') === v ? ' selected' : ''}>${l}</option>`;
  return `<select class="modify small" ${attr} aria-label="Changes" title="${MODIFY_TITLE}">${o('', 'Default')}${o('discuss', 'Plan')}${noCode() ? '' : o('allow', 'Allow changes')}</select>`;
}
// R8385 (the user, R8347): a Quote of a Plan card starts on Plan (followUp), so each round of planning needs no
// pick; going on to make it stays the user's own pick (Allow changes is never the default, R3576).
function modifyValue(v) { return v === 'allow' ? true : v === 'discuss' ? 'discuss' : false; }
const answerModify = {};  // R7096 A: question id -> its answer box's Allow changes switch (off unless ticked)
// R883: the worker model is picked per task, under the New task / Quote box (the adapter's list, from the
// state's daemon view). R8141: the three selects of a box (Changes, Model, Effort) look alike: class `small`, a
// first option '' named "Default…", and every new box (and a Quote box after its send) starts on it, no
// remembered pick.
function modelOptions(sel) {
  const d = (S.state && S.state.sessions && S.state.sessions.daemon) || {}, ms = d.models || [];
  return { ms, sel: ms.includes(sel) ? sel : '', html: `<option value="">Default (${d.model ? esc(d.model) : 'CLI'})</option>` +
    ms.map(m => `<option value="${esc(m)}"${m === sel ? ' selected' : ''}>${esc(m)}</option>`).join('') };
}
// R4221: the effort next to it offers only the levels the picked model takes (state `efforts`:
// {'*': any model, <model>: its own}); a pick that model lacks goes back to Default ('' = actions._task_effort's
// None, the adapter's default_effort). No levels (an adapter without effort): it hides.
// R14186-1: it is a slider, in the page itself (browser and VS Code alike): position 0 = Default, 1..n = the
// model's levels, the level's name beside it. The value sent stays a level name or '' -- it lives in the hidden
// `input.effort` (data-k on a Quote box, so a redraw keeps it); the slider is only placed from it (effortFill).
function effortLevels(model) {
  const d = (S.state && S.state.sessions && S.state.sessions.daemon) || {}, t = d.efforts || {};
  const ls = (model && t[model]) || t['*'] || [];
  return { ls, dflt: ls.includes(d.effort_default) ? d.effort_default : (ls[0] || '') };
}
function effortName(ls, dflt, pos) { return pos > 0 && ls[pos - 1] ? ls[pos - 1] : `Default${dflt ? ` (${dflt})` : ''}`; }
// -> { ls, html }: the inside of a `.effort-pick` (attr: e.g. the Quote box's data-k for the value)
function effortOptions(model, sel, attr = '') {
  const { ls, dflt } = effortLevels(model), pick = ls.includes(sel) ? sel : '', pos = pick ? ls.indexOf(pick) + 1 : 0;
  const name = esc(effortName(ls, dflt, pos));
  return { ls, html: `<input type="hidden" class="effort"${attr} value="${esc(pick)}">` +
    `<input type="range" class="effort-range" min="0" max="${ls.length}" step="1" value="${pos}" data-levels="${esc(ls.join(' '))}" data-dflt="${esc(dflt)}" aria-label="Effort" aria-valuetext="${name}">` +
    `<span class="effort-name">${name}</span>` };
}
// the slider was moved: its level (or '' at Default) into the value, its name beside it
function effortSlid(r) {
  const w = r.closest('.effort-pick'), ls = (r.dataset.levels || '').split(' ').filter(Boolean), pos = +r.value || 0;
  const h = w && $('input.effort', w); if (h) h.value = ls[pos - 1] || '';
  const name = effortName(ls, r.dataset.dflt || '', pos), n = w && $('.effort-name', w);
  if (n) n.textContent = name; r.setAttribute('aria-valuetext', name);
}
// put a `.effort-pick` right for `model` from its value: the same levels only move the slider (a drag in
// progress survives a redraw), other levels redraw it; a value the model lacks goes back to Default
function effortFill(w, model) {
  if (!w) return;
  const h = $('input.effort', w), r = $('input.effort-range', w), { ls } = effortLevels(model);
  if (h && r && r.dataset.levels === ls.join(' ')) {
    if (!ls.includes(h.value)) h.value = '';
    r.value = h.value ? ls.indexOf(h.value) + 1 : 0; effortSlid(r); return;
  }
  const eo = effortOptions(model, h ? h.value : '', h && h.dataset.k ? ` data-k="${esc(h.dataset.k)}"` : '');
  w.innerHTML = eo.html; w.hidden = !eo.ls.length;
}
// R4221: changing the model refills the effort beside it (New task and Quote boxes alike)
function refillEffort(mdl) { effortFill(mdl.parentElement && mdl.parentElement.querySelector('.effort-pick'), mdl.value); }
// composers: several open at once, drafts kept in this browser only
function composers() { return store('composers') || []; }
function saveComposers(list) { store('composers', list); }
// R14492: a New task box is composerBox with send 'task' (key `nt-<draft key>`), in a card under #composers,
// which no poll redraws; its draft (text, Changes, Model, Effort) is saved on every change (saveDraft, from the
// boxes' events block). R2024: no workload picker: one AI workload per family; `@workload` in the text picks one.
function addComposer(c) {
  const el = document.createElement('div');
  el.className = 'card composer'; el.dataset.key = c.key;
  el.innerHTML = composerBox({ key: 'nt-' + c.key, send: 'task', rows: 3, born: c.born || Date.now(),   // R2717
    modify: c.modify === true ? 'allow' : (c.modify || ''),   // true: a draft from before R7652
    model: c.model, effort: c.effort,   // R883 / R4221: the draft's picks, else Default (R8141)
    placeholder: 'Describe the task. Start with @workload to pick one, #type to tag it. (Enter submits, Shift+Enter new line)',
    label: 'Submit', title: 'Post this as a new task', discard: true });
  $('textarea', el).value = c.text || '';
  $('#composers').appendChild(el);
  return el;
}
function saveDraft(box) {
  const key = box.dataset.box.replace(/^nt-/, ''), l = composers(), x = l.find(y => y.key === key);
  if (!x) return;
  const eff = $('input.effort', box);
  Object.assign(x, { text: $('textarea', box).value, modify: $('select.modify', box).value, model: $('select.model', box).value,
    effort: eff ? eff.value : '' });
  saveComposers(l);
}
// R2820 / R2855: images attached to a box (📎 / paste / drop), sent as base64 data URLs; the server saves them to
// files and the worker reads the file. PNG/JPG/GIF/WebP only, up to 8 per task.
const MAX_IMAGES = 8;
function addBoxImages(key, files) {
  const imgs = [...(files || [])].filter(f => f.type && f.type.startsWith('image/'));
  if (!imgs.length) return;
  const arr = boxImages[key] || (boxImages[key] = []), room = MAX_IMAGES - arr.length;
  if (room <= 0) { toast(`At most ${MAX_IMAGES} images`, true); return; }
  if (imgs.length > room) toast(`At most ${MAX_IMAGES} images`, true);
  imgs.slice(0, room).forEach(f => {
    const rd = new FileReader();
    rd.onload = () => { arr.push({ name: f.name || 'image', data: String(rd.result) }); drawBoxChips(key); };
    rd.readAsDataURL(f);
  });
}
function drawBoxChips(key) {
  document.querySelectorAll(`.cbox[data-box="${CSS.escape(key)}"] > .imgchips`).forEach(c => {
    c.hidden = !(boxImages[key] || []).length; c.innerHTML = boxChips(key);
  });
}
function boxOf(key) { return document.querySelector(`.cbox[data-box="${CSS.escape(key)}"]`); }
// send what is in the box: New task -> /api/submit, Quote -> /api/quote (both endpoints as before)
async function sendBox(box, btn, e) {
  const key = box.dataset.box, quote = box.dataset.send === 'quote', ta = $('textarea', box), text = ta.value;
  const images = (boxImages[key] || []).map(im => ({ name: im.name, data: im.data }));
  const modify = modifyValue($('select.modify', box).value);   // R3576/R7652: true / false / 'discuss'
  const eff = $('input.effort', box), model = $('select.model', box).value || null, effort = eff && eff.value || null;   // R883 / R4221
  // R7440: images alone are enough (section `images-only` of actions.prompts.md); R3663: so is an empty Quote with Allow changes (actions.quote, `grant`)
  // R16196-1: and an empty Quote with Plan (actions.quote, `plan`: go with the recommendation); Default still refuses it
  if (!text.trim() && !images.length && !(quote && (modify === true || modify === 'discuss'))) {
    toast(quote ? 'Write what to do with this result first (or attach an image; empty + Plan = go with its recommendation, empty + Allow changes = make what it proposed)' : 'Empty task', true); return;
  }
  const trigger = Object.assign(clickTrigger(e), { focused: document.activeElement === ta, text_len: text.length },   // R2717
    quote ? {} : { composer_age_ms: Date.now() - (+box.dataset.born || TRIG.load) });
  const body = { text, modify, images, model, effort, trigger };
  btn.disabled = true;
  const r = quote ? await act('/api/quote', Object.assign({ id: box.dataset.qid }, body),   // R2638: the new card shows up flashed
    x => $('#card').offsetWidth >= innerWidth ? `Posted ${x.id}` : null)   // R17054: a phone's card drawer covers it, so say it
    : await act('/api/submit', Object.assign({ to: null }, body), x => x.to === 'user' ? `Posted ${x.id}: unrouted, pick a workload` : null);
  btn.disabled = false;
  if (!r) return;
  if (quote) clearBox(key); else removeComposer(key.replace(/^nt-/, ''));
  S.flash = r.id; render(true);
}
// R8141: after a send, text, images, Changes (back to what the box starts on), Model and Effort go back to Default
function clearBox(key) {
  delete boxImages[key];
  document.querySelectorAll(`.cbox[data-box="${CSS.escape(key)}"]`).forEach(box => {
    $('textarea', box).value = '';
    const mod = $('select.modify', box), dflt = [...mod.options].find(x => x.defaultSelected);
    mod.value = dflt ? dflt.value : '';
    const eff = $('input.effort', box); if (eff) eff.value = '';   // R14186-1: the value first, then the slider from it
    const mdl = $('select.model', box); mdl.value = ''; refillEffort(mdl);
  });
  drawBoxChips(key);
}
function newComposer() {
  const c = { key: Math.random().toString(36).slice(2, 10), text: '', to: '', born: Date.now() };
  const l = composers(); l.push(c); saveComposers(l);
  $('textarea', addComposer(c)).focus();
}
function removeComposer(key) {
  saveComposers(composers().filter(c => c.key !== key));
  delete boxImages['nt-' + key];
  const el = document.querySelector(`.composer[data-key="${CSS.escape(key)}"]`); if (el) el.remove();
}
// ------------------------------------------------------------------ alerts block (top of Sessions & processes)
// R9064: the "Waiting on you" column is gone. What only it showed -- held daemon actions (Approve / Reject),
// alerts, and questions no task card hosts -- sits here; unrouted tasks and hosted questions are in Tasks' Needs you.
// Nothing to show: the block is empty (no heading).
function renderWaiting(st) {
  const items = st.waiting.items;
  const n = st.waiting.count;
  const html = items.length ? `<div class="alerts-block"><div class="alerts-head">Alerts${n ? ` <span class="pill hot">${n}</span>` : ''}</div>` +
    items.map(waitCard).join('') + `</div>` : '';
  rerender($('#waiting'), html);
}
function waitCard(w) {
  if (w.type === 'question') return `<div class="card">${questionBox(w, 'wq')}${w.refs && w.refs.length ? `<div class="meta">about ${w.refs.map(esc).join(', ')}</div>` : ''}</div>`;
  if (w.type === 'alert') {
    return `<div class="card w-alert ${esc(w.level)}"><div class="head"><span class="title">${ticks(w.title)}</span>${badge(w.level, w.level === 'error' ? 'error' : w.level === 'info' ? 'info' : 'warn')}</div>` +
      `<div class="w-reason"${w.rewind ? ' style="white-space:pre-wrap"' : ''}>${ticks(w.reason)}</div>` +
      // R2051: a Rewind's conflict lines / result stay here until you mark them read
      ((w.actions || []).includes('rewind_read') ? `<div class="row"><span class="grow"></span><button class="small ok" data-rwread="${esc(w.rewind)}">Mark read</button></div>` : '') +
      // R4183: a notice to you that names none of your tasks: its id and the ids it names open the card drawer
      // (R4160: a.cardref click / #id), Mark read takes it off this column
      ((w.actions || []).includes('read') ? `<div class="row"><span class="muted small">${[w.card, ...(w.names || [])].map(i =>
        `<a class="cardref" href="#${esc(i)}" data-card="${esc(i)}">${esc(i)}</a>`).join(' · ')}</span><span class="grow"></span>` +
        `<button class="small ok" data-read="${esc(w.id)}">Mark read</button></div>` : '') +
      ((w.actions || []).includes('reconcile') ? `<div class="row"><button class="small" data-reconcile="1">Reconcile now</button></div>` : '') +
      // R652: an item far past its estimate: look at its instance, or stop it
      (w.instance && (w.attachable || w.stoppable) ? `<div class="row"><span class="grow"></span>` +
        (w.attachable ? `<button class="small" data-attach="${esc(w.instance)}">Attach</button>` : '') +
        (w.stoppable ? `<button class="small no" data-stop="${esc(w.instance)}" data-name="${esc(w.instance_name || w.instance)}">Stop</button>` : '') + `</div>` : '') + `</div>`;
  }
  // proposal / held daemon action
  const k = `note-${w.id}`;
  return `<div class="card"><div class="head"><span class="title">${ticks(w.title)}</span>${badge(w.type === 'held' ? 'held' : w.kind, w.type === 'held' ? 'held' : 'open')}</div>` +
    `<div class="meta"><code>${esc(w.id)}</code> · since ${age(w.t)}</div>` +
    (w.reason ? `<div class="w-reason">why: ${ticks(w.reason)}</div>` : '') +
    (w.action ? `<div class="w-reason">action: ${ticks(w.action)}</div>` : '') +
    (w.held ? `<div class="w-held">daemon holds it: ${ticks(w.held)}</div>` : '') +
    (w.decided ? `<div class="row">${badge(w.decided === 'approve' ? 'approved' : 'rejected', w.decided === 'approve' ? 'done' : 'cancelled')}<span class="muted small">recorded; the daemon uses it at its next tick</span></div></div>` : '') +
    (w.decided ? '' :
    `<details${fold(`d-${w.id}`)}><summary>note</summary><textarea rows="2" data-k="${esc(k)}" placeholder="Optional note for the decision log"></textarea></details>` +
    `<div class="row"><span class="grow"></span><button class="small no" data-decide="${esc(w.id)}" data-d="reject" data-src="${esc(k)}">Reject</button>` +
    `<button class="small ok" data-decide="${esc(w.id)}" data-d="approve" data-src="${esc(k)}">Approve</button></div></div>`);
}

// ------------------------------------------------------------------ sessions column
// Daemon summary → Workloads: per workload its sessions (each with the
// processes it owns), then its orphaned processes → queue → cost & health (R2024).
const HOW = {
  registered: 'registered with ab proc add',
  status: "the instance's own pid, from its status file",
  runtime: 'from the runtime handle: the process of the turn in flight, or a resident instance’s supervisor and agent process',
  discovered: 'found in the OS process table below a process this session owns',
};
// R9539: a member's /api/state has no sessions / workloads / attach / manual (memberview.py: they come from the
// owner's plan folder and _runtime); the column says so instead.
// R10582 (R10564-5): above that, the member's own runner on this machine: GET /api/runner, answered by the console
// the page came from, never forwarded (no ?family=); the host's console answers a member 403, so a page opened on
// the host shows no runner card. Only the local console can answer this.
// R14736 (R14532-2): with it, that executor's instances (GET /api/runner/sessions: its family folder read the way
// the owner's sessions are, views_sessions) and a read-only attach drawer on /api/runner/attach and /api/runner/steps
// (S.attachLocal). Fetched without ?family=: the local console answers, nothing goes to the host.
async function localApi(path) {
  const r = await authFetch(path);
  let data = null;
  try { data = await r.json(); } catch (e) { data = { error: 'bad response (' + r.status + ')' }; }
  if (!r.ok) throw new Error(data && data.error || ('HTTP ' + r.status));
  return data;
}
async function runnerPoll() {
  if (S.me === 'member') return;   // a member's page on the host: not its machine
  let r = null, rs = null;
  try { const res = await authFetch('/api/runner'); r = res.ok ? await res.json() : null; } catch (e) { r = null; }
  if (r && r.status) { try { rs = await localApi('/api/runner/sessions'); } catch (e) { rs = null; } }
  if (S.attachLocal && !$('#attach').hidden && S.attachInst) loadAttach();   // its turns move on each executor tick
  const sig = JSON.stringify([r, rs]);
  if (sig === S.runnerSig) return;
  S.runner = r; S.runnerSess = rs; S.runnerSig = sig;
  if (S.state && S.state.member) { memberSessions(); attachOptions(S.state); }
}
function runnerCard(r) {
  if (!r) return '';
  const st = r.status, head = `<div class="card"><div class="head"><span class="title">Your runner</span>`;
  if (!st) {
    return head + badge('not started', 'stopped') + '</div><div class="muted small">' +
      (r.configured ? `It has not run yet on this machine (${esc(r.config)}).`
        : `No runner on this machine: your cards wait until one runs here (config ${esc(r.config)}).`) +
      '</div><div class="muted small"><code>python -m brickyard.runner run</code></div></div>';
  }
  const c = st.contact, probs = Object.values(st.problems || {});
  const work = (st.working || []).map(id => cardLinks(esc(id))).join(', ');
  return head + (r.running ? badge('running') : badge('stopped')) + '</div>' +
    `<div class="kv"><span>working on <b>${work || 'nothing'}</b></span>` +
    `<span title="${esc(st.url || '')}">last call to the host ${c ? `<b>${c.ok ? 'ok' : 'failed'}</b> ${tk('ago', c.t)} ago` : '<b>none yet</b>'}</span>` +
    `<span>status written <b>${tk('ago', st.t)}</b> ago</span>` +
    (st.usd_per_day != null ? `<span>spent today <b>${usd(st.spent_today)}</b> / ${usd(st.usd_per_day)}</span>` : '') + '</div>' +
    (c && !c.ok ? `<div class="small">${esc(c.msg)}</div>` : '') +
    probs.map(m => `<div class="small">! ${esc(m)}</div>`).join('') +
    (r.running ? '' : `<div class="muted small">${st.stopped ? 'It was stopped.' : 'Its status file is stale: it is not running.'} Start it with <code>python -m brickyard.runner run</code></div>`) +
    '</div>';
}
// R14736: the executor's instances, one card per workload, each row the owner's session row (instBlock) without
// Stop / Clear (those act on the owner's daemon)
function runnerSessionsCard(rs) {
  const s = rs && rs.sessions;
  if (!s) return '';
  const wls = s.workloads.filter(w => w.instances.length);
  const n = wls.reduce((k, w) => k + w.instances.length, 0);
  const head = `<div class="card"><div class="head"><span class="title">Your instances</span><span class="pill">${n}</span>` +
    `<span class="muted small" title="${esc(rs.family_dir || '')}">on this machine · not sent to the host</span></div>`;
  if (!n) return head + '<div class="inst muted">no instance running</div></div>';
  return head + wls.map(w => (wls.length > 1 ? `<div class="sub">${esc(w.name)}</div>` : '') +
    w.instances.map(i => instBlock(Object.assign({}, i, { stoppable: false, clearable: false, history: true }), {})).join('')).join('') + '</div>';
}
function memberSessions() {
  if (S.runner === undefined) { S.runner = null; runnerPoll(); }
  rerender($('#sessions'), runnerCard(S.runner) + runnerSessionsCard(S.runnerSess) + `<div class="card"><div class="head"><span class="title">Daemon</span></div>` +
    `<div class="muted small">The board's sessions, workloads and daemon are the board owner's; a member sees the board only.</div></div>`);
}
function renderSessions(st) {
  if (st.member) return memberSessions();
  const s = st.sessions, d = s.daemon, out = [];
  // R11444: the head holds only the title (never wraps), the running badge and the power buttons; then the
  // summary line (daemonSummary), then what the loop does in words, spend and plan usage. No interval / run loop /
  // in-flight turn count / caps: internal numbers the badge and the session rows already say.
  out.push(`<div class="card"><div class="head"><span class="title nowrap">Daemon</span>${d.running === true ? badge('running') : d.running === false ? badge('stopped') : ''}` +
    `<span id="power" class="power" data-keep="1" aria-label="Family power"></span></div>` +
    daemonSummary(st) + daemonLines(d) +
    `<div class="kv">` +
    (d.usd_per_day != null ? `<span>spent today <b>${usd(d.spent_today)}</b> / ${usd(d.usd_per_day)}</span>` : '') +
    `<span title="Plan usage of the selected worker account, each limit the CLI reports: 5h = five-hour window, week = the whole account's weekly limit, week … = a separate weekly limit (e.g. one model's)">plan${d.account ? ' (' + esc(d.account) + ')' : ''} ${(d.plan_windows || []).length ? d.plan_windows.map(w => `${esc(w[0])} <b>${pct(w[1])}</b>`).join(' · ') : `<b>${d.plan_usage ? pct(d.plan_usage.pct) : '—'}</b>`}</span></div>` +
    daemonExtras(st) +
    `<div class="kv"><span>this console <b>pid ${esc(d.console.pid)}</b>${d.console.since ? ', up ' + age(d.console.since) : ''}</span></div>` +
    (d.proc_table_error ? `<div class="w-held">process table unavailable (${esc(d.proc_table_error)}): child processes are not discovered</div>` : '') +
    (d.has_policy ? '' : `<div class="w-reason">no policy file (~/.config/brickyard/policy.json): the daemon runs on built-in defaults (python -m brickyard.daemon init-policy writes one)</div>`) +
    // R3441: no daemon activity log here any more (nothing to watch; actions.jsonl keeps it)
    `</div>`);
  // R2105: one workload per family: no 'Workloads' heading, the card is titled 'Workload' (its name stays in the
  // card's meta); with several, the heading and the names come back. R207: workloads sit right under the daemon,
  // above the MCP / monitors / residual-worktree cards
  const oneWl = s.workloads.length === 1;
  // R2612: no Queue card any more. Its family counts (open / working / waiting / done / cancelled, lease
  // expiries, unread decisions) join the Workload card's desired line (one workload) or sit under the
  // Workloads heading (several); each running claim's title + lease left is in its session row (instBlock);
  // ready, unclaimed cards are Monitors rows ("waits for: a session to claim it").
  const q = s.queue;
  const claimInfo = Object.fromEntries(q.claims.map(c => [c.id, c]));
  // R2681: one fixed order, card lifecycle first (open -> working -> waiting -> done -> cancelled), then the
  // two alarms; with one workload its ready / blocked split goes inside 'open' (wlCard)
  const famSpans = (openExtra) => {
    const c = q.counts || {};
    const order = ['open', 'working', 'waiting', 'done', 'cancelled'];
    const keys = order.concat(Object.keys(c).filter(k => !order.includes(k)));
    return keys.map(k => `<span>${esc(k)} <b>${c[k] || 0}</b>${k === 'open' && openExtra ? openExtra : ''}</span>`).join('') +
      `<span>lease expiries <b>${q.expired}</b></span><span>unread decisions <b>${q.unread_decisions}</b></span>`;
  };
  if (!oneWl) out.push(`<h3>Workloads <span class="pill">${s.workloads.length}</span></h3><div class="kv">${famSpans('')}</div>`);
  for (const w of s.workloads) out.push(wlCard(w, st, oneWl, oneWl ? famSpans : null, claimInfo));
  out.push(mcpCard(st.gateway, st.mcp));   // R2625/R3134: read-only MCP box: gateway + direct servers (no buttons)
  out.push(monitorsCard(s));           // R2889: pure-Python conditions the daemon watches for parked cards
  out.push(residualWorktreesCard(s));  // R2928: long-residual instance worktrees the daemon kept (manual cleanup)
  const h = s.health;
  out.push(`<div class="card"><div class="head"><span class="title">Cost &amp; health</span></div><div class="kv"><span>events 24h <b>${h.events_24h}</b></span><span>posts <b>${h.posts_24h}</b></span><span>done <b>${h.done_24h}</b></span>` +
    `<span>live instances <b>${h.live_instances}</b></span><span>stale <b>${h.stale_instances}</b></span><span>tokens (live) <b>${h.tokens_live.toLocaleString()}</b></span>` +
    `<span>$ (live, cumulative) <b>${usd(h.usd_live)}</b></span>` +
    (h.knowledge ? `<span title="knowledge/ of this plan (no size cap, R2137)">knowledge <b>${(h.knowledge.bytes / 1024).toFixed(1)}KB · ${h.knowledge.files} files</b></span>` : '') + `</div>` +
    (h.spend_7d.length ? `<div class="kv">${h.spend_7d.map(x => `<span>${esc(x.day.slice(5))} <b>${usd(x.usd)}</b></span>`).join('')}</div>` : '') + `</div>`);   // R3026: no "AI-handled by type" line
  rerender($('#sessions'), out.join(''));
}

// R2889: Monitors — the merges:/restart:/children/after: gates the daemon tracks with pure Python (no
// instance) for parked cards; kept processes are only in their workload's long-running block (R3379). Read-only; a row disappears the moment its gate is met and the
// card is released. Each row: what it waits on, live progress, since when, deadline + expiry action.
function monitorsCard(s) {
  const d = s.daemon;
  // R2612/R2665: a ready card nobody has claimed yet is a row too (views.monitors builds it, kind 'ready'):
  // m.qline is its queue line (queued for how long, N ahead, why not started / stuck), shown as the progress
  const ms = s.monitors || [];
  if (!ms.length) return '';
  const rows = ms.map(m => {
    const who = m.card
      ? `<b>${esc(m.card.id)}</b> ${esc(m.card.title.length > 64 ? m.card.title.slice(0, 64) + '…' : m.card.title)}`
      : `${esc(m.workload || '')} · ${esc(m.label || ('pid ' + m.pid))}${m.on_exit ? ` <span class="muted">→ ${esc(m.on_exit)}</span>` : ''}`;
    // R2353: a recheck without a deadline says so, so a long wait does not look stuck by mistake
    const dl = m.deadline
      ? `<br><span class="small muted">deadline ${tk('due', m.deadline.at)} ·${esc(m.deadline.action)}</span>`
      : m.no_deadline ? '<br><span class="small muted">no deadline · waits until met</span>' : '';
    // R2541: first column = what it waits for, one phrasing for every kind; under it the card's status
    // (paused = parked by ab wait, not started = posted with --after, card closed · recheck)
    const st = m.status ? `<br><span class="small muted">${esc(m.status)}</span>` : '';
    const prog = m.qline ? queueLine(m.qline)
      : `<br><span class="small">${esc(m.progress)}${m.since ? ' · for ' + age(m.since) : ''}</span>`;
    return `<tr><td>${esc(m.waits_for || m.kind)}${st}</td><td>${who}${prog}${dl}</td></tr>`;
  }).join('');
  // R435: English only, and no explanatory paragraph under the card head.
  return `<div class="card"><div class="head"><span class="title">Monitors</span><span class="pill">${ms.length}</span>` +
    // R15724: no daemon last tick here (the daemon checks a gate when it is due or an event fires, not every tick);
    // only a down daemon is said, since then nothing below is being checked
    (d.late ? `<span class="small tick-late">daemon down</span>` : '') + `</div>` +
    `<table class="mini mon"><tr><th>waits for</th><th>card · progress</th></tr>${rows}</table></div>`;
}
// R2928: long-residual instance worktrees the daemon kept but could not auto-remove (a merge redone elsewhere,
// so `git cherry` patch-id no longer matches master; see docs/daemon.md on worktree cleanup). R10291: each row has
// a Cleanup button (operator.cleanup_worktree: worktree + branch removed). Lists only ones older than 24h whose
// instance ended; active worktrees and ones a successor inherited are excluded, so the list drives to zero.
function residualWorktreesCard(s) {
  const ws = s.residual_worktrees || [];
  if (!ws.length) return '';
  const rows = ws.map(w => {
    const who = w.card
      ? `<b>${esc(w.card.id)}</b> ${esc(w.card.title.length > 48 ? w.card.title.slice(0, 48) + '…' : w.card.title)}`
      : `<span class="muted">${esc(w.instance)}</span>`;
    const unm = w.unmerged == null ? '?' : w.unmerged;
    return `<tr><td><code>${esc(w.name)}</code></td><td>${who}<br>` +
      `<span class="small">branch <code>${esc(w.branch || '?')}</code> · ${unm} unmerged · idle ${w.stopped_t ? age(w.stopped_t) : '?'} · ${esc(w.workload || '')}</span><br>` +
      `<span class="small muted">${esc(w.path)}</span></td>` +
      `<td><button class="small no" data-wtclean="${esc(w.instance)}" data-name="${esc(w.name)}" ` +
      `data-branch="${esc(w.branch || '?')}" data-unm="${unm}" title="Delete this worktree and its branch">Cleanup</button></td></tr>`;
  }).join('');
  // R435: English only, no explanatory paragraph (why they are kept is in docs/daemon.md).
  return `<div class="card"><div class="head"><span class="title">Leftover worktrees</span><span class="pill">${ws.length}</span></div>` +
    `<table class="mini">${rows}</table></div>`;
}
// R2625 (user chose B in R2616): a read-only box for the lazy MCP gateway — process state + loaded backends,
// each marked hot / lazy. No buttons: a crash is left to the daemon to auto-restart.
const GW_BACKEND = { hot: ['hot', 'active'], lazy: ['lazy', 'idle'], error: ['error', 'error'] };
// R3134: one card titled "MCP"; the gateway and every server wired beside it in the instances' --mcp-config
// (e.g. playwright) are sibling sub-sections. Direct servers report no status file: name + launch command only.
function mcpCard(g, mcp) {
  const direct = ((mcp && mcp.servers) || []).filter(s => !s.gateway);
  const secs = [gatewaySection(g)].concat(direct.map(s =>
    `<div class="mcp-sec"><div class="mcp-sub"><span class="name">${esc(s.name)}</span>${badge('direct', 'idle')}</div>` +
    `<div class="kv"><span>command <code>${esc(s.command)}</code></span></div></div>`));
  const errs = ((mcp && mcp.errors) || []).map(e =>
    `<div class="w-held">cannot read <code>${esc(e.path)}</code>: ${esc(e.reason)}</div>`).join('');
  return `<div class="card"><div class="head"><span class="title">MCP</span></div>` + secs.join('') + errs + `</div>`;
}
function gatewaySection(g) {
  const sub = b => `<div class="mcp-sec"><div class="mcp-sub"><span class="name">gateway</span>${b}</div>`;
  if (!g) return '';
  if (!g.present) {
    return sub(badge('n/a', 'idle')) +
      `<div class="w-reason">${esc(g.reason || 'no gateway state')}<br><code>${esc(g.path || '')}</code></div></div>`;
  }
  // R3202: g.count = running gateways (one per board instance); backends are their union.
  const head = g.status === 'running' ? badge(g.count > 1 ? `running ×${g.count}` : 'running')
    : badge(g.crashed ? 'stopped (crashed)' : 'stopped', g.crashed ? 'error' : 'stopped');
  const gws = g.gateways || [];
  const odd = gws.filter(x => x.differs);
  const gwList = gws.length > 1
    ? `<details${fold('gw-procs')} class="gw-list"><summary>Gateways (${gws.length}${odd.length ? `, ${odd.length} with an older backend list` : ''})</summary>` +
      gws.map(x => `<div class="gw-row"><span>pid <b>${esc(x.pid)}</b></span> <span class="small muted">started ${esc(x.started_at || '?')} · ${x.backends.length} backends</span>` +
        (x.differs ? ` ${badge('older list', 'warn')}` : '') + `</div>`).join('') + `</details>` : '';
  // R2735: the whole backend list sits in one drawer (closed by default, kept across refreshes); the summary
  // only counts them, opening it shows each backend's status / tool count / tool names. No explanatory text.
  const bes = g.backends || [];
  const rows = bes.map(b => {
    const m = GW_BACKEND[b.status] || [esc(b.status || '?'), 'idle'];
    const calls = b.calls != null ? ` · ${b.calls} calls` : '';
    const names = b.tool_names || [];
    const tools = names.length
      ? `<div class="kv gw-tools">${names.map(t => `<code>${esc(t)}</code>`).join('')}</div>` : '';
    return `<div class="gw-be"><div class="gw-row">` +
      `<span class="name">${esc(b.name || '?')}</span> ${badge(m[0], m[1])} ` +
      (b.stale ? `${badge('old gateways only', 'warn')} ` : '') +
      `<span class="small muted">${b.tools} tools${calls}</span></div>` +
      tools +
      (b.last_error ? `<div class="w-held">${esc(b.last_error)}</div>` : '') + `</div>`;
  }).join('');
  const list = bes.length
    ? `<details${fold('gw-backends')} class="gw-list"><summary>Backends (${bes.length})</summary>${rows}</details>`
    : `<div class="empty">No backends loaded.</div>`;
  return sub(head) +
    `<div class="kv"><span>state <code>${esc(g.path)}</code></span>${g.updated_at ? `<span>updated <b>${esc(g.updated_at)}</b></span>` : ''}${g.pid && !(g.count > 1) ? `<span>pid <b>${esc(g.pid)}</b></span>` : ''}</div>` +
    (g.last_error ? `<div class="w-held">last error: ${esc(g.last_error)}</div>` : '') +
    gwList + list + `</div>`;
}
function wlCard(w, st, oneWl, fam, claimInfo) {
  const tag = w.in_spec ? '' : badge('not in spec', 'warn');
  // R2681: kind · executor is only shown when it isn't the default long · ai (the only kind left, see
  // job-path-unused); line 1 = sessions (desired, live / max, last activity), line 2 = cards. With one
  // workload line 2 is the family counts with this workload's ready / blocked inside 'open' (the old
  // 'claimed' = working + waiting, and its 'waiting' meant blocked on deps, clashing with ab-wait 'waiting')
  const kx = [w.kind, w.executor].filter(Boolean);
  const nonDefault = kx.length && !(w.kind === 'long' && w.executor === 'ai');
  const meta = [oneWl ? esc(w.name) : '', nonDefault ? kx.map(esc).join(' · ') : ''].filter(Boolean).join(' · ');
  const split = `ready ${w.ready.length}` + (w.waiting.length ? ` · blocked ${w.waiting.length}` : '');
  const cards = fam ? fam(` <span class="muted small">(${split})</span>`)
    : `<span>ready <b>${w.ready.length}</b></span>${w.waiting.length ? `<span>blocked <b>${w.waiting.length}</b></span>` : ''}` +
      `<span>claimed <b>${w.claimed.length}</b></span>`;
  const out = [`<div class="card wl"><div class="head"><span class="name">${oneWl ? 'Workload' : esc(w.name)}</span>${tag}<span class="grow"></span>` +
    (meta ? `<span class="muted small">${meta}</span>` : '') + `</div>`,
  `<div class="kv"><span>desired <b>${esc(w.desired ?? '—')}</b></span><span>live <b>${w.live}</b>${w.max != null ? ' / max ' + w.max : ''}</span>` +
  `<span>last activity <b>${w.last_activity ? age(w.last_activity) + ' ago' : '—'}</b></span></div>`,
  `<div class="kv">${cards}</div>`];
  const kept = w.kept || [];   // R1688: `ab proc add --keep`: long-running on purpose, never orphaned
  if (!w.instances.length && !w.orphans.length && !kept.length) out.push(`<div class="inst muted">no sessions</div>`);
  const steps = Object.fromEntries(((st.overview || {}).instances || []).map(x => [x.id, x]));
  for (const i of w.instances) out.push(instBlock(i, claimInfo || {}, steps[i.id]));
  if (kept.length) {
    out.push(`<div class="inst kept"><div class="head">${badge('long-running')}<span class="small">registered with ab proc add --keep · when one is gone the daemon posts a card</span></div>` +
      `<ul class="procs">${kept.map(p => procRow(p)).join('')}</ul></div>`);
  }
  if (w.orphans.length) {
    out.push(`<div class="orphans"><div class="head">${badge('orphaned', 'warn')}<span class="small">their session ended, they still run · the console never stops a process</span></div>` +
      `<ul class="procs">${w.orphans.map(p => procRow(p, true)).join('')}</ul></div>`);
  }
  out.push('</div>');
  return out.join('');
}
// R7702: an instance working by itself between the daemon's turns; R8254: `a` is the daemon's status of it
// (registry.instance_status: state, bg); this only words it
function bgLine(a) {
  const bg = a.bg, n = bg.turns ? ` · ${bg.turns} turn${bg.turns > 1 ? 's' : ''} of its own so far` : '';
  return bg.busy ? `working on its background jobs now${n}`
    : a.state === 'background' ? `waiting on its own background jobs · last woke itself ${age(bg.t)} ago${n}`
      : `last woke itself ${age(bg.t)} ago, nothing since${n}`;
}
// R8254: badge colour of a status the daemon worked out (working / background / waiting / idle / ended)
function actBadge(a) {
  const text = a.detail ? `${a.state} · ${a.detail}` : a.state;
  return badge(text, a.detail === 'failed' ? 'failed' : { working: 'running', background: 'running', ended: 'stopped' }[a.state] || a.state);
}
// R11164: the step an instance is on (overview.instances row `s`, views_now._instance: working / running tests /
// precheck / handing in / waiting for the merge or a restart …) and how long it has been on it, for its head line;
// `detail` (the pending command, or what the parked card waits on) goes on a line of its own under the head
function instStep(s) {
  if (!s || !s.step) return { head: '', detail: '' };
  return {
    head: `${badge(s.label || s.step, NOW_STEP_CLS[s.step] || 'idle')}<span class="small muted" title="how long it has been on this step">for ${tk('for', s.since)}</span>`,
    detail: s.detail ? `<div class="istep muted small" title="${esc(s.detail)}">${esc(s.detail)}</div>` : '',
  };
}
function instBlock(i, claimInfo, step) {
  claimInfo = claimInfo || {};
  const stp = instStep(step);
  // R2612: a running claim shows its title + lease left here (was only in the Queue card); a claim with no
  // info (parked by ab wait: listed in Monitors) stays a bare id in the kv line
  const claims = i.claims || [], bare = claims.filter(c => !claimInfo[c]), rich = claims.filter(c => claimInfo[c]);
  const turn = i.turn || {};
  const asking = i.asking || [];   // R561: its questions to the user (open ones make the daemon say 'waiting')
  // R8254: a daemon instance's status (working / background / waiting / idle / ended) is worked out by the daemon
  // alone (i.activity); shown as is. A record the daemon has not ticked over yet shows its bare state.
  const act = i.activity || null;
  const bg = act && act.bg ? act : null;
  const head = i.source === 'daemon' ? (act ? actBadge(act) : badge(i.state)) : badge(i.stale ? 'stale' : i.state, i.stale ? 'warn' : i.state);
  const ctx = i.context_pct;
  const src = { daemon: 'started by the daemon', status: 'reports through a status file', procs: 'known from its process registrations and board activity' }[i.source] || '';
  const out = [`<div class="inst"><div class="head"><span class="iname">${esc(i.name || i.id)}</span>${head}${stp.head}` +
    `<span class="grow"></span>${i.attachable ? `<button class="small" data-attach="${esc(i.id)}" title="Its turn history, and talk to it">Attach</button>`
      : i.history && i.source === 'daemon' ? `<button class="small ghost" data-attach="${esc(i.id)}" title="Read its turn history">History</button>` : ''}` +
    (i.stoppable ? `<button class="small no" data-stop="${esc(i.id)}" data-name="${esc(i.name || i.id)}" title="Stop this session: the cards it holds go back to the queue, then it ends as stopped (not failed)">Stop</button>` : '') +
    (i.clearable ? `<button class="small ghost" data-clear="${esc(i.id)}" data-name="${esc(i.name || i.id)}" title="Remove this failed session from the list (its record and the daemon log keep it)">Clear</button>` : '') + `</div>`,
  `<div class="kv">${i.name ? `<span class="mono">${esc(i.id)}</span>` : `<span class="muted" title="${esc(src)}">${esc(i.source)}</span>`}` +
  // R5605: most sessions only ever run turn 1 (start): the turn number shows from turn 2 on (it was woken)
  (i.source === 'daemon' ? `<span>${(turn.n || 0) > 1 ? `turn <b>${turn.n}</b>${turn.kind ? ' (' + esc(turn.kind) + ')' : ''} ` : ''}${turn.running ? 'started ' + age(turn.started_t) + ' ago' : turn.unrecorded ? 'ended, not yet recorded' : turn.ended_t ? 'ended ' + age(turn.ended_t) + ' ago' : ''}</span>`
    : i.last_t ? `<span>reported <b>${age(i.last_t)}</b> ago</span>` : '') +
  // R5607: model · effort it runs on; no model of its own = the account default, flagged
  (i.source === 'daemon' && (i.model || i.model_default || i.effort) ? `<span title="model and effort this session runs on${i.model_default ? '; default = the account default model, no model was picked on its card' : ''}">` +
    `model <b>${i.model ? esc(i.model) : 'default'}</b>${i.model && i.model_default ? ' (default)' : ''}` +
    `${i.effort ? ` · effort <b>${esc(i.effort)}</b>` : ''}</span>` : '') +
  `<span title="context: share of the model's context window this session has filled (as of its last turn); the daemon rotates it to a fresh instance once its context passes the policy's rotate_at_tokens (150k by default), whatever the window">ctx <b>${pct(ctx)}</b></span>` +
  (i.port ? `<span title="resident: one long-lived agent process behind a supervisor on this localhost port">port <b class="mono">${esc(i.port)}</b></span>` : '') +
  // R3480: one cost figure (an instance rarely outlives a day, so today and total were the same number);
  // the today part shows in the tooltip only when it differs
  (i.cost_usd != null || i.usd_today != null ? `<span title="API spend of this instance since it started${i.usd_today != null && i.cost_usd != null && Math.abs(i.usd_today - i.cost_usd) > 0.005 ? '; ' + usd(i.usd_today) + ' of it today' : ''}">cost <b>${usd(i.cost_usd ?? i.usd_today)}</b></span>` : '') +
  (bare.length ? `<span>claims <b>${bare.map(esc).join(', ')}</b></span>` : '') + `</div>` + stp.detail];
  if (ctx != null) out.push(`<div class="bar${ctx >= 85 ? ' hi' : ''}"><i style="width:${Math.min(100, ctx)}%"></i></div>`);
  for (const id of rich) {
    const c = claimInfo[id];
    out.push(`<div class="small">claims <b>${esc(id)}</b> ${esc(c.title)} <span class="muted">· lease ${tk('left', c.lease_until)}</span></div>`);
  }
  if (bg) out.push(`<div class="small${bg.state === 'background' ? '' : ' muted'}" title="It put work in the background (a command, subagents) and each finished job wakes it for a turn of its own; the daemon sends none of these turns. It is not waiting for you: a Quote or message now would cut into that work.">${bgLine(bg)}</div>`);
  for (const a of asking) out.push(a.answered_t
    ? `<div class="small${a.late ? ' w-held' : ''}" title="${esc(a.title)}">${a.late ? '<b class="err">' : ''}you answered ${esc(a.id)} ${age(a.answered_t)} ago, ${a.late ? 'instance not woken yet</b>' : a.bg ? 'it sees it once its background jobs end' : 'waking it'}</div>`
    : `<div class="small" title="${esc(a.title)}">waiting for your answer to <b>${esc(a.id)}</b></div>`);
  if (i.note) out.push(`<div class="muted small">“${esc(i.note)}”</div>`);
  if (i.last_error) out.push(`<div class="w-held">${esc(i.last_error)}</div>`);
  if (i.stop_reason && ['stopped', 'failed', 'stopping'].includes(i.state) && i.stop_reason !== i.last_error) out.push(`<div class="muted small">${esc(i.stop_reason)}</div>`);
  if (i.state === 'failed' && i.gone) {   // R343: crash or stopped from outside? when it last answered, what it held
    const g = i.gone, held = (g.claims || []).length;
    out.push(`<div class="small">last answered <b>${g.last_ok_t ? age(g.last_ok_t) + ' ago' : 'never'}</b> · ` +
      (held ? `<b class="err">held ${g.claims.map(esc).join(', ')}</b>` : `idle, <b>no claim held</b>: nothing was lost; if it was stopped by hand, Clear it`) + `</div>`);
  }
  const procs = i.processes || [];
  // R207: collapsed by default (the open state survives re-renders via data-k)
  if (procs.length) out.push(`<details${fold(`procs-${i.id}`)}><summary class="sub">processes (${procs.length})</summary><ul class="procs">${procs.map(p => procRow(p)).join('')}</ul></details>`);
  // R3441: no per-session list of the daemon's actions (state, lease and errors above already say what matters)
  out.push('</div>');
  return out.join('');
}
function procRow(p, orphan) {
  const name = p.label || p.exe || '(unknown)';
  const sub = [p.label && p.exe ? esc(p.exe) : '', p.cmd ? `<code>${esc(p.cmd)}</code>` : ''].filter(Boolean).join(' · ');
  // R3379: a kept process that exited says the daemon's card is on its way (was only said in Monitors)
  const state = p.alive === true ? '' : p.alive === false ? ` · <b class="err">exited</b>${p.keep ? ' · daemon posts a card' : ''}` : ' · alive unknown';
  const parent = p.how === 'discovered' && p.parent_gone ? ` · its parent pid ${esc(p.ppid)} has exited` : '';
  const owner = orphan ? `<div class="psub">owner <b>${esc(p.owner_name || p.instance)}</b>: ${esc(p.why)}</div>`
    : p.keep ? `<div class="psub">registered by <span class="mono">${esc(p.instance)}</span> · exit reported to <b>${esc(p.on_exit)}</b>${p.log ? ` · log <code>${esc(p.log)}</code>` : ''}</div>` : '';
  return `<li style="--d:${p.depth || 0}"><div class="pline"><span class="dot ${p.alive === true ? 'on' : p.alive === false ? 'off' : ''}"></span>` +
    `${p.depth ? '<span class="tree">└</span>' : ''}<b>${esc(name)}</b> <span class="mono muted">pid ${esc(p.pid)}</span>` +
    `<span class="how" title="${esc(HOW[p.how] || '')}">${esc(p.how)}</span><span class="muted">${p.since ? age(p.since) : ''}${state}${parent}</span></div>` +
    (sub ? `<div class="psub">${sub}</div>` : '') + owner + `</li>`;
}

// ------------------------------------------------------------------ attach drawer
function attachOf(st) {   // R14736: a member's drawer shows this machine's executor instances (runnerPoll)
  return st && st.member ? ((S.runnerSess || {}).attach || null) : (st && st.attach) || null;
}
function attachOptions(st) {
  const sel = $('#attach-inst');
  const list = (attachOf(st) || {}).instances || [];
  const want = list.map(i => i.id + (i.busy ? '*' : '') + i.state).join('|');
  if (sel.dataset.opts !== want) {
    const cur = S.attachInst;
    sel.innerHTML = list.length ? list.map(i => `<option value="${esc(i.id)}">${esc(i.name || i.id)} · ${esc(i.workload)}${i.busy ? ' (in a turn)' : i.can_send ? '' : ' (' + esc(i.state) + ', history only)'}</option>`).join('')
      : '<option value="">no daemon instance</option>';
    sel.dataset.opts = want;
    if (cur && list.some(i => i.id === cur)) sel.value = cur;
  }
}
function openAttach(inst) {
  const st = S.state, at = attachOf(st);
  if (!at) return;   // R9539: a member has no attach to the owner's instances; R14736: only to its own executor's
  S.attachLocal = !!st.member;
  closeSkill(); closeSettings(); closeCard();
  $('#attach').hidden = false;
  S.attachInst = inst || $('#attach-inst').value || (at.instances[0] || {}).id || null;
  if (S.attachInst) $('#attach-inst').value = S.attachInst;
  S.attachSig = '';
  loadAttach();
}
function closeAttach() { $('#attach').hidden = true; S.attachInst = null; }

// ------------------------------------------------------------------ Manual menu + skill page (R4844, R4893)
// The header's "Manual" opens a dropdown right under it (same as the Tasks filter): one row per manual skill of this
// plan (st.manual: actionrules playbooks/<topic>/RULE.md, `trigger: button`), only its name. A row opens that skill's
// page (the #skill drawer, one for every skill): what it does, the card it is running if any and the card its button
// posts (R8245: the `page:` file it used to show went with its one Playbook). Only the page's button posts the
// card (POST /api/manual, `ab plan run <plan> <topic>`); a plan adds a skill, no code here.
function manualBar(st) {
  const ms = st.manual || [];
  const sig = JSON.stringify(ms.map(m => [m.topic, m.label, m.title, !!m.request]));
  if (sig !== S.manualSig) {
    S.manualSig = sig;
    $('#manual-menu .msel-menu').innerHTML = ms.length ? ms.map(m =>
      `<button class="mrow" role="menuitem" data-manual="${esc(m.topic)}" title="${esc(m.title)}">${esc(m.label)}${m.request ? ' <span class="n">running</span>' : ''}</button>`).join('')
      : '<span class="muted small">no playbooks</span>';
  }
  const cur = ms.find(m => m.topic === S.skillTopic);
  const psig = JSON.stringify(cur || null);
  if (psig !== S.skillPollSig) { S.skillPollSig = psig; if (!$('#skill').hidden) loadSkill(); }
}
function openSkill(topic) {
  closeAttach(); closeSettings(); closeCard();
  S.skillTopic = topic; S.skillSig = ''; $('#skill').hidden = false; loadSkill();
}
function closeSkill() { $('#skill').hidden = true; S.skillTopic = null; }
async function loadSkill() {
  const topic = S.skillTopic, meta = $('#skill-meta'), body = $('#skill-body'), btn = $('#skill-act');
  if (!topic) return;
  let p;
  try { p = await api('/api/manual?topic=' + encodeURIComponent(topic)); }
  catch (e) { S.skillSig = ''; morph(body, `<div class="msg sys">${esc(e.message)}</div>`); btn.hidden = true; return; }
  if (S.skillTopic !== topic || $('#skill').hidden) return;
  const sig = JSON.stringify(p); if (sig === S.skillSig) return; S.skillSig = sig;
  const req = p.request;
  $('#skill-title').textContent = p.label;
  btn.hidden = !!req;
  // R5103: a playbook with `input:` (a family skill's own) gets an optional box; its text goes at the end of the card
  const inp = $('#skill-input');
  inp.hidden = !p.input || !!req; inp.placeholder = p.input ? p.input + ' (optional)' : '';
  btn.textContent = 'Post card';
  btn.title = `Post the card below to this plan's workload (\`ab plan run <plan> ${topic}\`)`;
  morph(meta, esc(p.title) + (req ? ` · ${cardLinks(esc(req.id))} ${badge(req.state)} is running it` : ''));
  morph(body, `<details class="skillcard"${fold(`skill-${p.label}`, true)}><summary>The card ${esc(p.label)} posts</summary><div class="msg agent"><div class="body"><b>${esc(p.title)}</b>\n${md(p.body || '')}</div></div></details>`);
}
async function skillRun() {
  const topic = S.skillTopic; if (!topic) return;
  try {
    const inp = $('#skill-input'), text = inp.hidden ? '' : inp.value.trim();
    const r = await api('/api/manual', text ? { topic, text } : { topic });
    inp.value = '';
    toast(r.message);
    S.skillSig = '';
    await refresh(true); loadSkill();
  } catch (e) { toast(e.message, true); }
}
// ------------------------------------------------------------------ card drawer (R4160)
// Any card on this board by id (GET /api/card): opened from a linked id in agent text or the page
// url's #R477 (the header's Card id box went in R5051). Drawn as Tasks draws the card expanded (drawerCard, R13079);
// a notice adds the cards it points to with their results, open. ← goes back along the ids opened.
S.cardStack = [];
function openCard(id, push = true) {
  const m = /^(?:([\w-]+):)?([RDCPNI]\d+)$/i.exec(String(id || '').trim());   // R13077: <family>:R123 too
  if (!m) { toast('A card id looks like R123, N45 or <family>:R123', true); return; }
  id = (m[1] && !ownFam(m[1]) ? m[1] + ':' : '') + m[2].toUpperCase();
  closeAttach(); closeSkill(); closeSettings();
  if (push && S.cardStack[S.cardStack.length - 1] !== id) S.cardStack.push(id);
  $('#card').hidden = false; S.cardSig = ''; loadCard();
}
function closeCard() { $('#card').hidden = true; S.cardStack = []; }
function cardBack() { if (S.cardStack.length > 1) { S.cardStack.pop(); S.cardSig = ''; loadCard(); } }
function cardRow(r, notice) {   // one card a notice points to (drawerCard)
  const head = `${esc(r.kind)} ${cardLinks(esc(r.id))} ${r.kind === 'notice' ? '' : badge(r.waiting ? 'waiting' : r.state)} ${esc(r.from || '')}${byMember(r)} → ${esc(r.to || '')} · ${idsText(r.title)}${r.t ? ' · ' + age(r.t) + ' ago' : ''}`;
  if (r.result === undefined) return `<div class="crow small">${head}</div>`;
  const k = `cr-${S.cardStack[S.cardStack.length - 1]}-${r.id}`;
  // R6927: the conclusion line sits in the row itself; the full result opens on a click
  return `<details class="crow"${fold(k, notice && r.result)}><summary>${head}${r.conclusion ? `<div class="concl">${esc(r.conclusion)}</div>` : ''}</summary>` +
    `<div class="msg agent res"><div class="who">${r.waiting ? 'result (not live yet)' : 'result'}</div><div class="body">${r.result ? resAny(r, qid(r.id), k) :'(no result yet)'}</div></div></details>`;
}
async function loadCard() {
  const id = S.cardStack[S.cardStack.length - 1], body = $('#card-body');
  $('#card-back').hidden = S.cardStack.length < 2;
  $('#card-title').textContent = id || 'Card';
  if (!id) return;
  S.cardAt = Date.now();
  let c;
  try { c = await api('/api/card?id=' + encodeURIComponent(id)); } catch (e) { S.cardSig = ''; morph(body, `<div class="msg sys">${esc(e.message)}</div>`); return; }
  if (S.cardStack[S.cardStack.length - 1] !== id || $('#card').hidden) return;   // moved on while it loaded
  const sig = JSON.stringify(c); if (sig === S.cardSig) return; S.cardSig = sig;
  LINK_FAM = c.family || '';   // R13077: another family's card names cards of its own board
  try { morph(body, drawerCard(c)); } finally { LINK_FAM = ''; }
}
// R13079 (R13069-2): the drawer draws a card the way Tasks draws it expanded (taskCard: earlier rounds and quoted
// rounds folded, the Quote / Mark read / Rewind row), not its own spread of every round, note and related card.
// A notice / report keeps the cards it points to under it, open (its point is their conclusion).
function drawerCard(c) {
  // the thread's message / sub-item anchors get a 'd' so they do not repeat the ids of the same card open in Tasks
  const html = taskCard(c.task, true).replace(/ id="(m-|sub-)/g, ' id="d$1').replace(/ href="#sub-/g, ' href="#dsub-');
  const names = c.names || [];
  return html + (names.length ? `<h3>Cards it points to</h3>` + names.map(r => cardRow(r, true)).join('') : '');
}

// ------------------------------------------------------------------ settings drawer (R2766 + R2861)
// R2766: a roster of the files that control this board, each with a "Show in folder" button.
// R2861: the agent-connection panel is no longer read-only — it lists the discovered adapters (part R2857) and lets
// the user pick which worker the daemon uses (writes policy.json runtime via /api/adapter; needs a daemon restart).
function settingsClick() {
  if (!$('#settings').hidden) { closeSettings(); return; }
  openSettings();
}
function openSettings() { closeSkill(); closeAttach(); closeCard(); $('#settings').hidden = false; loadSettings(); }
function closeSettings() { $('#settings').hidden = true; }
async function loadSettings() {
  const meta = $('#settings-meta'), body = $('#settings-body');
  body.innerHTML = '<div class="muted small">loading…</div>';
  try {
    const s = await api('/api/settings');
    S.adapters = s.adapters || [];
    meta.innerHTML = `Worker adapter: <span class="mono">${esc(s.adapter || 'not set')}</span>`;
    const groups = [];
    s.entries.forEach(e => { let g = groups.find(x => x.name === e.group); if (!g) { g = { name: e.group, rows: [] }; groups.push(g); } g.rows.push(e); });
    S.worktrees = s.worktrees || null;
    S.policy = s.policy || null;
    const here = S.me === 'local';   // R16741 (R16611-10): settings, accounts and sharing are changed at the computer only
    body.innerHTML = (!here ? '<div class="setrow-what muted small">Settings, worker accounts, Cooperate and devices are changed on the computer this console runs on. From this device you can see which files govern the board.</div>' : adapterPickerHtml(S.adapters, s.adapter) + accountPickerHtml(s.accounts) + '<section id="coop-sec" class="setgrp adapter-pick"><h3>Cooperate</h3><div class="muted small">loading…</div></section><section id="dev-sec" class="setgrp adapter-pick"><h3>My devices</h3><div class="muted small">loading…</div></section>' + worktreesHtml(s.worktrees) + codeReposHtml(s.code_repos) + policyHtml(S.policy) + memoryHtml(s.memory, s.goal)) + groups.map(g => `<section class="setgrp"><h3>${esc(g.name)}</h3>` + g.rows.map(e => `
      <div class="setrow${e.exists ? '' : ' missing'}">
        <div class="setrow-head">
          <span class="setrow-label">${esc(e.label)}</span>
          ${e.exists ? '' : badge('missing', 'error')}
          <span class="grow"></span>
          <button class="small reveal" data-path="${esc(e.path)}"${e.exists ? '' : ' disabled'} title="Show in the file manager">${e.is_dir ? 'Open folder' : 'Show in folder'}</button>
          <button class="small ghost copy" data-path="${esc(e.path)}" title="Copy path">Copy</button>
        </div>
        <div class="setrow-what muted small">${esc(e.what)}</div>
        ${here && e.edit === 'userprefs' && s.userprefs ? userprefsEditHtml(s.userprefs) : ''}
        <div class="setrow-path mono">${esc(e.path)}</div>
      </div>`).join('') + '</section>').join('');
    const asel = $('#adapter-select'); if (asel) adapterInfo(asel.value);
    if (here) { loadCoop(); loadDevices(); }
  } catch (e) { meta.textContent = ''; body.innerHTML = `<div class="msg sys">${esc(e.message)}</div>`; }
}
// R1891: the plan's `## Goal` line, edited in place (POST /api/goal replaces it and commits task_plan.md)
function goalEditHtml(goal) {
  return `<div class="goal-edit"><textarea id="goal-text" rows="3" style="width:100%;box-sizing:border-box">${esc(goal || '')}</textarea>
    <div class="adapter-row"><button id="goal-save" class="small" title="Replaces the Goal line in task_plan.md and commits it">Save</button>
    <span id="goal-msg" class="small muted"></span></div></div>`;
}
async function saveGoal() {
  const t = $('#goal-text'), m = $('#goal-msg'); if (!t) return;
  const goal = t.value.split(/\s+/).filter(Boolean).join(' ');
  if (!goal) { m.className = 'small warn'; m.textContent = 'The Goal cannot be empty'; return; }
  try {
    const r = await api('/api/goal', { goal });
    t.value = r.goal;
    m.className = 'small muted';
    m.textContent = !r.changed ? 'Nothing to save: the Goal is unchanged' : r.commit ? `Saved (${r.id}, commit ${r.commit.slice(0, 8)})` : `Saved (${r.id}; not a git repo, so not committed)`;
  } catch (e) { m.className = 'small warn'; m.textContent = e.message; }
}
// R13678: style is the user's extra notes (empty by default), copied word for word into every brief
// R2458/R13679: the user's [user] preferences as fixed controls, no TOML shown. POST /api/userprefs sets only
// language / explain_in / style; "what only you decide" (ask_user_for) is shown read-only: that POST is
// reachable by any local process, so the guard is changed by hand in config.toml (userprefs.EDITABLE).
const ASK_LABELS = { scope: 'Changes the goal or scope', permissions: 'Widens permissions or touches hooks / home config', irreversible: 'Is irreversible (deleting, publishing, sending)', money: 'Spends money' };
function userprefsEditHtml(u) {
  const v = u.values || {}, langs = u.languages || {};
  const lopts = [['item', 'Same language as the task']].concat(Object.entries(langs));
  if (v.language && !lopts.some(o => o[0] === v.language)) lopts.push([v.language, v.language]);
  const sel = lopts.map(([k, n]) => `<option value="${esc(k)}"${k === v.language ? ' selected' : ''}>${esc(n)}</option>`).join('');
  const radio = (val, label) => `<label><input type="radio" name="userprefs-explain" value="${val}"${(v.explain_in || 'result') === val ? ' checked' : ''}> ${label}</label>`;
  const asks = u.ask_user_for || [], keys = (u.ask_choices || Object.keys(ASK_LABELS)).concat(asks.filter(k => !(u.ask_choices || []).includes(k)));
  const boxes = keys.map(k => `<label><input type="checkbox" disabled${asks.includes(k) ? ' checked' : ''}> ${esc(ASK_LABELS[k] || k)}</label>`).join('<br>');
  return `<div class="goal-edit" id="userprefs-form" data-base="${esc(u.base || '')}">
    <div class="adapter-row"><span class="small">Answer language</span> <select id="userprefs-language">${sel}</select></div>
    <div class="adapter-row"><span class="small">Explanations</span> ${radio('result', 'In the result')} ${radio('file', 'May go in a separate file')}</div>
    <div class="small">Workers ask you first when a step…</div>
    <div class="small">${boxes}</div>
    <div class="muted small">Read-only here (any local program can call this page's save): change it by hand in your config.toml, key <span class="mono">ask_user_for</span>.</div>
    <div class="small">More about how to write to you</div>
    <div class="small warn">Extra notes, empty by default: what you write here goes word for word into every instance's brief, so add only your own habits, not rules it already has.</div>
    <textarea id="userprefs-style" rows="3" placeholder="${esc(u.default_style || 'e.g. fewer tables')}" style="width:100%;box-sizing:border-box">${esc(v.style && v.style !== u.default_style ? v.style : '')}</textarea>
    <div class="adapter-row"><button id="userprefs-save" class="small" title="Saves config.toml; applies to instances started after the save">Save</button>
    <span id="userprefs-msg" class="small muted"></span></div></div>`;
}
async function saveUserprefs() {
  const f = $('#userprefs-form'), m = $('#userprefs-msg'); if (!f) return;
  const ex = f.querySelector('input[name="userprefs-explain"]:checked');
  const values = { language: $('#userprefs-language').value, explain_in: ex ? ex.value : 'result', style: $('#userprefs-style').value.trim() };
  try {
    const r = await api('/api/userprefs', { values, base: f.dataset.base || '' });
    f.outerHTML = userprefsEditHtml(r.form);
    const m2 = $('#userprefs-msg');
    m2.className = 'small muted';
    m2.textContent = !r.changed ? 'Nothing to save: nothing changed' : `Saved (${r.id}; ${r.keys.join(', ')}); new instances get it`;
  } catch (e) { m.className = 'small warn'; m.textContent = e.message; }
}
// R13384 (R13306-2): the Memory section — one place to add, edit and delete every kind of this plan's memory
// (knowledge, its own skills, task_plan.md, guardrails.json, approval.json), all through POST /api/memory
// (ui/memory.py: the file's own check, a done item from you, a commit). A delete asks why.
// R13724: the drawer's only list of this plan's files (no "This plan" group): each row has Open folder / Copy,
// and task_plan.md keeps the one-line Goal box (POST /api/goal) next to its whole-file Edit.
function memoryHtml(list, goal) {
  if (!list || !list.length) return '';
  return `<section class="setgrp" id="mem-sec"><h3>Memory</h3>
    <div class="setrow-what muted small">This plan's own files. Add, edit or delete any of them. Each save is checked the way the file's reader checks it, shows on the board as done by you, and is committed; a delete needs a reason.</div>` +
    list.map(m => memKindHtml(m, goal)).join('') + '</section>';
}
function memKindHtml(m, goal) {
  let pick;
  if (m.many) {
    const opts = m.entries.map(n => `<option value="${esc(n)}">${esc(n)}</option>`).join('');
    pick = `<select class="mem-pick"${m.entries.length ? '' : ' disabled'}><option value="">${m.entries.length ? 'pick an entry' : 'none yet'}</option>${opts}</select>
      <button class="small" data-mem="open">Open</button><button class="small ghost" data-mem="new">New</button>`;
  } else {
    pick = m.exists ? '<button class="small" data-mem="open">Edit</button>'
      : m.create ? '<button class="small ghost" data-mem="new">Create</button>' : badge('missing', 'error');
  }
  return `<div class="setrow mem-kind" data-kind="${esc(m.kind)}" data-many="${m.many ? 1 : 0}" data-del="${m.delete ? 1 : 0}">
    <div class="setrow-head"><span class="setrow-label">${esc(m.label)}</span>${m.many ? ` <span class="muted small">${m.entries.length}</span>` : ''}<span class="grow"></span>
      <button class="small reveal" data-path="${esc(m.path)}"${m.exists ? '' : ' disabled'} title="Show in the file manager">${m.is_dir ? 'Open folder' : 'Show in folder'}</button>
      <button class="small ghost copy" data-path="${esc(m.path)}" title="Copy path">Copy</button></div>
    <div class="setrow-what muted small">${esc(m.what)}</div>
    ${m.edit === 'goal' && m.exists ? '<div class="small">Goal (one sentence; Save replaces only the <span class="mono">## Goal</span> line)</div>' + goalEditHtml(goal) : ''}
    <div class="adapter-row">${pick}</div>
    <div class="mem-edit goal-edit" hidden>
      <input class="mem-name mono" placeholder="${m.kind === 'skills' ? 'jit/<name>, principle/<name> or playbooks/<name>' : '<name> (file name without .md)'}" autocomplete="off" hidden style="width:100%;box-sizing:border-box">
      <textarea class="mem-text mono" rows="14" spellcheck="false" style="width:100%;box-sizing:border-box"></textarea>
      <input class="mem-reason" placeholder="Why (kept with the change; required to delete)" autocomplete="off" style="width:100%;box-sizing:border-box">
      <div class="adapter-row"><button class="small" data-mem="save">Save</button><button class="small ghost" data-mem="delete">Delete</button><button class="small ghost" data-mem="close">Close</button>
      <span class="mem-msg small muted"></span></div></div>
    <div class="setrow-path mono">${esc(m.path)}</div></div>`;
}
async function memoryButton(btn) {
  const row = btn.closest('.mem-kind'), kind = row.dataset.kind, many = row.dataset.many === '1';
  const ed = row.querySelector('.mem-edit'), name = row.querySelector('.mem-name'), text = row.querySelector('.mem-text');
  const reason = row.querySelector('.mem-reason'), msg = row.querySelector('.mem-msg');
  const say = (t, warn) => { msg.className = 'mem-msg small ' + (warn ? 'warn' : 'muted'); msg.textContent = t; };
  const op = btn.dataset.mem;
  try {
    if (op === 'close') { ed.hidden = true; return; }
    if (op === 'new') {
      ed.hidden = false; ed.dataset.name = ''; ed.dataset.base = ''; ed.dataset.isnew = '1';
      name.hidden = !many; name.value = ''; text.value = ''; reason.value = '';
      row.querySelector('[data-mem="delete"]').hidden = true; say(''); return;
    }
    if (op === 'open') {
      const n = many ? row.querySelector('.mem-pick').value : '';
      if (many && !n) { toast('Pick an entry first', true); return; }
      const r = await api(`/api/memory?kind=${encodeURIComponent(kind)}&name=${encodeURIComponent(n)}`);
      ed.hidden = false; ed.dataset.name = n; ed.dataset.base = r.base || ''; ed.dataset.isnew = '';
      name.hidden = true; text.value = r.text; reason.value = '';
      row.querySelector('[data-mem="delete"]').hidden = row.dataset.del !== '1'; say(r.path); return;
    }
    const isnew = ed.dataset.isnew === '1', n = isnew ? name.value.trim() : (ed.dataset.name || '');
    if (isnew && many && !n) { say('Give the new entry a name', true); return; }
    if (op === 'delete') {
      if (!reason.value.trim()) { say('Say why it is deleted', true); reason.focus(); return; }
      if (!(await ask(`Delete ${n || kind}?`))) return;
    }
    const r = await api('/api/memory', { op: op === 'delete' ? 'delete' : 'save', kind, name: n, text: text.value, base: ed.dataset.base || '', reason: reason.value });
    if (!r.changed) { say('Nothing to save: unchanged'); return; }
    say(`${r.op === 'delete' ? 'Deleted' : 'Saved'} (${r.id}${r.commit ? ', commit ' + r.commit.slice(0, 8) : ''})`);
    if (r.op === 'delete') { setTimeout(loadSettings, 800); return; }
    ed.dataset.base = r.base || ''; ed.dataset.name = n; ed.dataset.isnew = ''; name.hidden = true;
    row.querySelector('[data-mem="delete"]').hidden = row.dataset.del !== '1';
    if (isnew) setTimeout(loadSettings, 800);
  } catch (e) { say(e.message, true); }
}
async function revealPath(path) {
  try { await api('/api/reveal', { path }); toast('Opened in the file manager'); }
  catch (e) { toast(e.message, true); }
}
async function copyPath(path) {
  try { await navigator.clipboard.writeText(path); toast('Path copied'); }
  catch (e) {
    if (EMBED) { toFrame({ type: 'brickyard.copy', text: path }); toast('Path copied'); return; }   // the editor copies it
    toast('Copy failed: ' + e.message, true);
  }
}
// R2861: the agent-connection picker — choose which worker (Runtime adapter) the daemon uses.
function adapterPickerHtml(adapters, current) {
  if (!adapters || !adapters.length) return `<section class="setgrp adapter-pick"><h3>Worker</h3>
    <div class="setrow-what muted small">No adapters found (adapters/*/adapter.json).</div></section>`;
  const opts = adapters.map(a => `<option value="${esc(a.folder)}"${a.selected ? ' selected' : ''}${a.error ? ' disabled' : ''}>${esc(a.name)}${a.error ? ' — (broken manifest)' : a.description ? ' — ' + esc(a.description) : ''}</option>`).join('');
  return `<section class="setgrp adapter-pick"><h3>Worker</h3>
    <div class="adapter-row"><select id="adapter-select">${opts}</select>
      <button id="adapter-save" class="small" title="Writes runtime in policy.json; applies after the daemon restarts">Save</button></div>
    <div id="adapter-info" class="muted small"></div></section>`;
}
function adapterInfo(folder) {
  const a = (S.adapters || []).find(x => x.folder === folder);
  const el = $('#adapter-info'); if (!el) return;
  if (!a) { el.innerHTML = ''; return; }
  const bits = [`<span class="mono">${esc(a.adapter || '')}</span>`];
  if (a.error) bits.push(`${badge('broken manifest', 'error')} ${esc(a.error)}`);
  if (a.credentials) bits.push('Credentials: ' + esc(Array.isArray(a.credentials) ? a.credentials.join('; ') : a.credentials));
  if (a.install) bits.push('Install: ' + esc(Array.isArray(a.install) ? a.install.join('; ') : a.install));
  el.innerHTML = bits.join('<br>');
}
// R478: the account the worker runs under (adapters whose manifest says "accounts": true). "CLI login" is the
// worker CLI's own signed-in account; the others are stored tokens. Applies to the next worker that starts.
function accountPickerHtml(acc) {
  if (!acc || !acc.supported) return '';
  const opts = `<option value=""${acc.current ? '' : ' selected'}>CLI login (default)</option>` +
    acc.names.map(n => `<option value="${esc(n)}"${n === acc.current ? ' selected' : ''}>${esc(n)}</option>`).join('');
  return `<section class="setgrp adapter-pick"><h3>Account</h3>
    <div class="adapter-row"><select id="account-select">${opts}</select>
      <button id="account-use" class="small" title="Workers started from now on run under this account; plan usage and the plan limit follow it">Use</button>
      <button id="account-remove" class="small ghost" title="Delete the selected stored account">Remove</button></div>
    <details${fold('account-add')}><summary class="muted small">Add an account</summary>
      <div class="adapter-row"><input id="account-name" placeholder="name, e.g. second" autocomplete="off">
        <input id="account-token" type="password" placeholder="token" autocomplete="off">
        <button id="account-add" class="small">Add and use</button></div>
      <div class="muted small">${esc(acc.help || '')}</div>
    </details></section>`;
}
async function accountOp(op) {
  const sel = $('#account-select'); if (!sel) return;
  const body = { op, name: sel.value };
  if (op === 'add') { body.name = $('#account-name').value.trim(); body.token = $('#account-token').value.trim(); }
  if (op === 'remove') {
    if (!sel.value) { toast('The CLI login cannot be removed', true); return; }
    if (!(await ask(`Delete the stored account "${sel.value}"?`))) return;
  }
  try {
    const r = await api('/api/account', body);
    toast(op === 'remove' ? 'Account removed' : `Account: ${r.current || 'CLI login'}; applies to the next worker`);
    await loadSettings(); refresh();
  } catch (e) { toast(e.message, true); }
}
// R8635-2 (plan R8524): the Cooperate section — the owner shares this board. A switch, the 8-character code
// (Copy / New code), join requests waiting (let in as my own device / a member, or Reject: R16742), approved ones that
// have not collected their token yet, one line per device (R17998: a member is a device) and Tailscale Funnel's state (the daemons turn it, R10169; when it is
// not on, the command to type). Data: GET / POST /api/cooperate (owner only: a page opened with a member token never shows
// it, and the server answers such a caller 403 anyway). No address box and no hand-made member (R8514): the
// command line keeps those.
async function loadCoop(c) {
  const sec = $('#coop-sec'); if (!sec) return;
  try { if (!c) c = await api('/api/cooperate'); }
  catch (e) { sec.innerHTML = `<h3>Cooperate</h3><div class="msg sys">${esc(e.message)}</div>`; return; }
  S.coopPending = (c.pending || []).length;
  sec.innerHTML = coopHtml(c);
}
function coopHtml(c) {
  const on = !!c.enabled, f = c.funnel || {};
  const port = location.port || (location.protocol === 'https:' ? '443' : '80');
  const cmd = (f.command || 'tailscale funnel --bg <console port>').replace('<console port>', port);
  const fState = f.state === 'on' ? badge('on', 'active') : f.state === 'off' ? badge('off', 'error') : badge('unknown', 'waiting');
  const pend = c.pending || [], appr = c.approved || [], mem = (c.members || []).filter(m => !m.revoked);
  const gone = (c.members || []).length - mem.length;
  // R9104-1: the daemon turns the switch (pushes / syncs the code first); until then it shows what is under way,
  // and after it the outcome (why it was refused, how many cloud commits an enable overwrote)
  const sw = c.switching, ls = c.last_switch;
  S.coopSwitching = !!sw;
  return `<h3>Cooperate</h3>
    <div class="adapter-row"><label title="On: someone with the code can ask to join this board through the public address; you approve each one. The daemon turns it: on pushes this board's code to each repo's origin (the local copy wins), off pulls and pushes once more"><input type="checkbox" id="coop-switch"${on ? ' checked' : ''}${sw ? ' disabled' : ''}> Share this board</label>
      ${sw ? `<span class="small">${sw === 'enable' ? 'Turning on…' : 'Turning off…'}</span>` : ''}
      <span class="grow"></span><span class="muted small mono">${esc(c.public_url || '')}</span></div>
    ${ls && ls.message ? `<div class="setrow-what small${ls.ok ? ' muted' : ' msg sys'}">${esc(ls.message)} <span class="muted">(${age(ls.t)} ago)</span></div>` : ''}
    ${ls ? coopSwitchWhy(ls) : ''}
    ${on ? `<div class="adapter-row"><span class="muted small">Code</span><b class="mono coop-code">${esc(c.code || '')}</b><span class="grow"></span>
      <button id="coop-copy" class="small" data-code="${esc(c.code || '')}" title="Copy the code to send to whoever should join">Copy</button>
      <button id="coop-regen" class="small ghost" title="Issue a new code; the old one stops working at once (members already in keep their access)">New code</button></div>`
    : '<div class="setrow-what muted small">Off: nobody can ask to join from the public address; devices on your Tailscale network still can. Turning it on issues a new code.</div>'}
    <div class="setrow-what small"><b>Waiting for you</b> (${pend.length}/${c.max_pending || 20})</div>
    ${pend.length ? pend.map(coopAsk).join('') : '<div class="muted small">none</div>'}
    ${appr.length ? `<div class="setrow-what small"><b>Approved, not collected yet</b> <span class="muted">(that device gets in when its page next asks)</span></div>` + appr.map(r => `<div class="adapter-row coop-row"><span>${esc(r.role === 'owner' ? r.device : r.name)}</span><span class="muted small">as ${r.role === 'owner' ? 'your own device' : 'a member'}</span><span class="grow"></span><button class="small ghost coop-op" data-op="reject" data-id="${esc(r.id)}">Take back</button></div>`).join('') : ''}
    ${coopDevices(((c.owner || {}).devices || []).filter(d => !d.revoked), mem)}
    ${gone ? `<div class="muted small">${gone} revoked</div>` : ''}
    <div class="adapter-row"><span class="muted small">Tailscale Funnel</span>${fState}<span class="muted small">${esc(f.detail || '')}</span></div>
    ${c.funnel_auto && c.funnel_auto.want === 'lan' && c.funnel_auto.was !== 'public' ? '' : coopFunnelAuto(c.funnel_auto)}
    ${f.state === 'on' ? '' : `<div class="setrow-what muted small">Others reach this board only while Funnel is on. The daemons turn it on while any board on this machine is shared and off when none is; to turn it on by hand, type in a terminal on this machine:</div><div class="setrow-path mono">${esc(cmd)}</div>`}`;
}
// R16742: one waiting request: which device, which way it came, when; the owner says whether it is their own or a
// member (no default). "My own device" is not offered for a request from outside the tailnet (the server refuses it
// too). R17998: `member_name` = what it is called as a member, numbered when a device has or had that name.
const COOP_VIA = { local: ['this computer', 'idle'], tailnet: ['your Tailscale network', 'active'], public: ['public address', 'waiting'], other: ['outside, by another proxy', 'waiting'] };
function coopAsk(r) {
  const [via, cls] = COOP_VIA[r.via] || COOP_VIA.public, btn = (role, txt, tip) => `<button class="small coop-op" data-op="approve" data-role="${role}" data-id="${esc(r.id)}" title="${esc(tip)}">${esc(txt)}</button>`;
  return `<div class="coop-ask"><div class="adapter-row coop-row"><span>${esc(r.device || r.name)}</span><span title="${esc(r.addr || '')}">${badge(via, cls)}</span><span class="muted small">${age(r.created)} ago</span></div>
    ${r.member_name && r.member_name !== (r.device || r.name) ? `<div class="small muted">As a member it will be called ${esc(r.member_name)}: a new member, with cards of its own.</div>` : ''}
    <div class="adapter-row coop-row"><span class="small">Let in as</span>${r.may_be_owner ? btn('owner', 'My own device', 'It sees and does what you do on this board') : ''}${btn('member', 'New member', 'It gets a member\'s access to this board')}<span class="grow"></span><button class="small ghost coop-op" data-op="reject" data-id="${esc(r.id)}">Reject</button></div></div>`;
}
// one device (one token): one of the owner's, or an executor of a member's (sub: listed under that member)
function coopDevice(d, sub) {
  if (d.id === 'local') return `<div class="adapter-row coop-row"><span>This computer</span>${badge('full access', 'active')}<span class="muted small">cannot be revoked</span></div>`;
  const name = d.device || d.name;
  return `<div class="adapter-row coop-row${sub ? ' coop-dev' : ''}"><span>${esc(name)}</span>${d.role === 'executor' ? badge('executor', 'idle') : badge('full access', 'active')}<span class="muted small">${coopUse(d)}${d.family ? ` · registered on ${esc(d.family)}` : ''}</span><span class="grow"></span>${coopRevoke(d.id, name)}</div>`;
}
function coopUse(d) {
  const left = d.expires ? Math.max(0, Math.ceil((d.expires - Date.now() / 1000) / 86400)) : null;
  return [`added ${age(d.created)} ago`, d.used ? `last used ${age(d.used)} ago` : 'not used yet',
    d.expired ? 'expired' : left === null ? 'does not expire' : `expires in ${left} d if unused`].join(' · ');
}
function coopRevoke(id, name) {
  return `<button class="small ghost coop-op" data-op="revoke" data-id="${esc(id)}" data-what="${esc(`"${name}"`)}" title="Only this device stops working">Revoke</button>`;
}
// R14501: a member's executor as the board service last heard it (members.executor_state): online / offline / never
function coopExecutor(ex) {
  if (!ex) return '';
  if (ex.state === 'online') return `<span class="small" title="Their executor reached this board ${age(ex.last_seen)} ago">${badge('executor online', 'active')}</span>`;
  if (ex.state === 'never') return `<span class="small" title="No call from their executor yet: their cards wait until they start it on their machine">${badge('executor never ran', 'error')}</span>`;
  return `<span class="small" title="Their executor has not reached this board for ${age(ex.last_seen)}: their cards wait until it runs again">${badge('executor offline', 'error')} <span class="muted">${age(ex.last_seen)} ago</span></span>`;
}
// R10169: the daemons' last automatic Funnel on / off (members.funnel_sync): what it did, or where it got stuck,
// with the Tailscale page to open when the tailnet has not allowed Funnel yet
function coopFunnelAuto(a) {
  if (!a || !a.message) return '';
  return `<div class="setrow-what small${a.ok ? ' muted' : ' msg sys'}">${esc(a.message)} <span class="muted">(${age(a.t)} ago)</span>${a.url ? ` <a href="${esc(a.url)}" target="_blank" rel="noopener">${esc(a.url)}</a>` : ''}</div>`;
}
// R9095-1: the parts of the daemon's answer (members.last_switch) the page acts on: repos without a remote (a link
// to their Code rows, where the command to fix it is), members' cards not delivered, cloud commits overwritten
function coopSwitchWhy(ls) {
  const miss = ls.missing || [], held = ls.held || [], n = ls.overwritten || 0;
  if (!ls.ok && miss.length) return `<div class="setrow-what small warn">No remote: ${miss.map(r => `<span class="mono">${esc(r)}</span>`).join(', ')}. <a href="#" class="to-code-sec">Fix it in Code</a></div>`;
  if (!ls.ok && held.length) return `<div class="setrow-what small warn">Members still hold ${held.map(esc).join(', ')}: wait until they deliver them, or revoke the member.</div>`;
  if (ls.ok && ls.op === 'enable' && n) return `<div class="setrow-what small warn">Overwrote ${n} commit${n > 1 ? 's' : ''} on the remote that this copy did not have (kept under refs/brickyard/overwritten/).</div>`;
  return '';
}
// R17998: one member = one device: its line, its two switches, and its executors when it has several (with one, the
// badge in the line says it all; revoking the device ends them too)
// R18828 (R18819-1): one Devices list, one line per device (one token): yours first, marked full access, then the
// members', marked member with their two switches. Display only: who may be what is unchanged (R18819-2).
function coopDevices(own, mem) {
  return `<div class="setrow-what small"><b>Devices</b> (${own.length + mem.length}) <span class="muted">one line per device: full access is you; a member gets what its switches allow</span></div>`
    + own.map(d => coopDevice(d)).join('') + mem.map(coopMember).join('');
}
function coopMember(m) {
  const ex = m.executors || [], label = m.device && m.device !== m.name ? `<span>${esc(m.device)}</span>` : '';
  return `<div class="adapter-row coop-row"><span>${esc(m.name)}</span>${label}<span title="A member's access to this board only">${badge('member', 'idle')}</span>${coopExecutor(m.executor)}<span class="muted small">${coopUse(m)}</span><span class="grow"></span>${coopRevoke(m.id, m.name)}</div>`
    + coopSettings(m) + (ex.length > 1 ? ex.map(d => coopDevice(d, true)).join('') : '');
}
// R16744 (R16102-1, R16155-1): the owner's two switches per member, independent, off by default (members.settings)
function coopSettings(m) {
  const s = m.settings || {};
  const box = (key, label, title) => `<label title="${esc(title)}"><input type="checkbox" class="coop-set" data-name="${esc(m.name)}" data-key="${key}"${s[key] ? ' checked' : ''}> ${label}</label>`;
  return `<div class="adapter-row coop-row coop-dev small">${box('host_runs', 'Run by this computer', `Cards ${m.name} posts from now on are worked here, on your account and quota. Cards already waiting for their own executor stay there. Off: what is started is finished, new cards go to their executor.`)}
    ${box('can_code', 'May contribute code', `On: ${m.name} may send cards with Allow changes, and code they hand in merges by itself once the tests pass. Off: questions, opinions and knowledge only.`)}</div>` +
    (s.host_runs ? `<div class="setrow-what coop-dev small warn">What ${esc(m.name)} writes is worked on this computer. The board limits it to their rights, but the worker has a command line here and could read local files: only for people you trust.</div>` : '');
}
async function coopSet(el) {
  const { name, key } = el.dataset, value = el.checked;
  el.checked = !value;      // the server's answer redraws it
  if (value && key === 'host_runs' && !(await ask(`Run ${name}'s new cards on this computer? What they write becomes the task of a worker here, on your account and quota. The board limits it to their rights, but the worker has a command line and could read files on this computer. Only for people you trust.`))) return;
  try {
    const c = await api('/api/cooperate', { op: 'set', name, key, value });
    toast(`${name}: ${key === 'host_runs' ? 'Run by this computer' : 'May contribute code'} ${value ? 'on' : 'off'}`);
    loadCoop(c); refresh(true);
  } catch (e) { toast(e.message, true); loadCoop(); }
}
async function coopOp(op, el) {
  const body = { op };
  if (el && el.dataset.id) body.id = el.dataset.id;
  if (el && el.dataset.role) body.role = el.dataset.role;
  if (op === 'revoke' && !(await ask(`Revoke ${el.dataset.what}? It stops working at once; the others go on. To come back it has to ask again, under a new name if it was a member.`))) return;
  if (op === 'regen' && !(await ask('Issue a new code? The old one stops working at once.'))) return;
  if (op === 'disable' && !(await ask('Stop sharing? The daemon lands the delivered cards, pulls and pushes once more, then turns it off. The code stops working; members already in keep their access until you revoke them.'))) return;
  try {
    const c = await api('/api/cooperate', body);
    toast({ enable: 'Asked: the daemon turns it on once the code is pushed', disable: 'Asked: the daemon turns it off once the code is in sync', regen: 'New code issued', approve: 'Approved: that device gets in when its page next asks', reject: 'Rejected', revoke: 'Revoked' }[op] || 'Done');
    loadCoop(c); refresh(true);
  } catch (e) { toast(e.message, true); loadCoop(); }
}
// R16743 (R16611-15): the My devices section — one switch for this computer: with Cooperate off everywhere, the
// owner's own devices still reach this console inside their tailnet (tailscale serve). The console records the wish,
// a daemon turns it (members.funnel_sync); until then the section asks again every 2 s, for a minute at most.
async function loadDevices(d, tries = 0) {
  if (!$('#dev-sec')) return;
  try { if (!d) d = await api('/api/own_devices'); }
  catch (e) { const s = $('#dev-sec'); if (s) s.innerHTML = `<h3>My devices</h3><div class="msg sys">${esc(e.message)}</div>`; return; }
  const sec = $('#dev-sec'); if (!sec) return;
  sec.innerHTML = devicesHtml(d, tries >= 30);
  clearTimeout(S.devTimer);
  if (d.pending && tries < 30) S.devTimer = setTimeout(() => loadDevices(null, tries + 1), 2000);
}
function devicesHtml(d, late) {
  const a = d.last, up = d.state === 'lan' || d.state === 'public';
  const about = a && !d.pending && (a.want === 'lan' || a.was === 'lan' || (d.enabled && !a.ok));
  const link = d.url ? ` <a href="${esc(d.url)}" target="_blank" rel="noopener">${esc(d.url)}</a>` : '';
  return `<h3>My devices</h3>
    <div class="adapter-row"><label title="One switch for this computer, whatever plan family is open. On: your phone or laptop signed in to your Tailscale network can open this console even while Cooperate is off. Nothing is opened to the public"><input type="checkbox" id="dev-switch"${d.enabled ? ' checked' : ''}> Let my own devices connect over Tailscale</label>
      ${d.pending ? `<span class="small">${late ? 'Waiting for the daemon (is it running?)' : d.enabled ? 'Turning on…' : 'Turning off…'}</span>` : ''}</div>
    ${d.missing ? `<div class="setrow-what small warn">${esc(d.missing)}${link}</div>` : ''}
    ${d.enabled && d.address && up ? `<div class="adapter-row"><span class="muted small">Open on your device</span><b class="mono">${esc(d.address)}</b><span class="grow"></span><button class="small copy" data-path="${esc(d.address)}" title="Copy the address">Copy</button></div>` : ''}
    ${about && !(d.missing && !a.ok) ? coopFunnelAuto(a) : ''}
    ${d.enabled && !d.pending && !up ? `<div class="adapter-row"><span class="small warn">Your devices cannot connect yet.</span><span class="grow"></span><button id="dev-retry" class="small">Try again</button></div>` : ''}
    <div class="setrow-what muted small">${d.state === 'public' && d.enabled ? 'A board on this computer is shared, so this address is public now; when sharing stops it goes back to your Tailscale network only.' : d.enabled ? 'Only devices in your Tailscale network reach this address.' : 'Off: your other devices reach this console only while a board on this computer is shared.'}</div>`;
}
async function devicesOp(op) {
  try { loadDevices(await api('/api/own_devices', { op })); }
  catch (e) { toast(e.message, true); loadDevices(); }
}
// the ⚙ button gets a red dot while join requests wait (/api/state `cooperate.pending`, owner only); a new one
// also says so in a toast, and refreshes the section when the drawer is open
function coopDot(st) {
  const n = (st && st.cooperate && st.cooperate.pending) || 0, btn = $('#btn-settings');
  if (!btn) return;
  btn.classList.toggle('has-dot', n > 0);
  btn.title = n ? `Settings: ${n} join request${n > 1 ? 's' : ''} waiting (Cooperate)` : 'Settings';
  if (n > (S.coopSeen || 0)) {
    toast(`${n} join request${n > 1 ? 's' : ''} waiting: open ⚙ → Cooperate`);
    if (!$('#settings').hidden) loadCoop();
  } else if ((S.coopSwitching || (st && st.cooperate && st.cooperate.switching)) && !$('#settings').hidden) {
    loadCoop();     // R9104-1: redraw until the daemon has turned the switch
  }
  S.coopSeen = n;
}
// R730: which code repo each workload gets its own git worktree in (kept in the policy file's
// families.<family>.worktrees). One row per workload; R883: a blank row only when none is
// set yet, else the Add button appends one (addWorktreeRow).
function worktreeRowHtml(r, i) {
  return `<div class="adapter-row wt-row" data-i="${i}">
      <input class="wt-wl" placeholder="workload" value="${esc(r.workload || '')}" autocomplete="off" style="width:9em">
      <input class="wt-repo grow" placeholder="repo path (empty = no worktree)" value="${esc(r.repo || '')}" autocomplete="off">
      <input class="wt-base" placeholder="base" value="${esc(r.base || 'master')}" autocomplete="off" style="width:6em"></div>${wtRemoteHtml(r)}`;
}
// R9095-1: the row's git origin, read from git each time (never stored in the policy; no box to type one: the user
// runs git remote add, git is the only record). None: red, Cooperate cannot be turned on, and the command that
// makes a private GitHub repo for it. null = the row has no repo yet (or was just added): nothing shown.
function wtRemoteHtml(r) {
  if (r.origin == null) return '';
  if (r.origin) return `<div class="wt-remote small muted">Remote <span class="mono">${esc(r.origin)}</span></div>`;
  const name = (r.repo || '').replace(/[\\/]+$/, '').split(/[\\/]/).pop() || '<name>';
  return `<div class="wt-remote small bad">No remote: Cooperate cannot be turned on. Make a private GitHub repo for it (or add your own with git remote add origin &lt;url&gt;):`
    + `<div class="setrow-path mono">gh repo create ${esc(name)} --private --source "${esc(r.repo)}" --push</div></div>`;
}
function addWorktreeRow() {
  const all = document.querySelectorAll('.wt-row'), last = all[all.length - 1];
  if (!last) return;
  const after = last.nextElementSibling && last.nextElementSibling.classList.contains('wt-remote') ? last.nextElementSibling : last;
  after.insertAdjacentHTML('afterend', worktreeRowHtml({ workload: '', repo: '', base: 'master' }, all.length));
  after.nextElementSibling.querySelector('.wt-wl').focus();
}
function worktreesHtml(w) {
  if (!w) return '';
  const row = worktreeRowHtml;
  const rows = (w.rows || []).length ? w.rows : [{ workload: w.default_workload || '', repo: '', base: 'master' }];
  // console-english-only: no standing explanatory paragraph; the how-it-works line is the heading's hover title
  // R1124: the heading says what the repo is for (this family changes it); "worktree" is how, in the hover title.
  // R3676: sections named Code / Reference, the brackets say who may write (R3905: Data removed)
  const why = 'Code this family maintains. Only a card with Allow changes may change it. Each instance edits its own git worktree of the repo (branch <workload>/<id>); the merge queue tests and merges it back. Policy key: worktrees. Clear a repo to drop it.';
  const meta = w.path ? `Stored in <span class="mono">${esc(w.path)}</span>` : '';
  return `<section id="code-sec" class="setgrp adapter-pick"><h3 title="${esc(why)}">Code (needs Allow changes)</h3>
    ${rows.map(row).join('')}
    <div class="adapter-row"><button id="worktrees-add" class="small ghost" title="Add a row for another workload">Add</button>
      <button id="worktrees-save" class="small" title="Applies after the daemon restarts">Save</button></div>
    ${meta ? `<div class="muted small">${meta}</div>` : ''}${strayKeysWarn(w.stray_keys)}${sharedCheckoutsWarn(w.shared_checkouts)}${sameRepoWarn(w.same_repo)}</section>`;
}
// R7391: a row whose workload names no workload of the family never gets a worktree (looked up by workload name).
function strayKeysWarn(s) {
  if (!s || !(s.keys || []).length) return '';
  return `<div class="small warn">Not a workload: ${s.keys.map(k => `<span class="mono">${esc(k)}</span>`).join(', ')}. `
    + `No instance gets a worktree for that row. Use a workload name (${(s.workloads || []).map(esc).join(', ')}), not the repo name.</div>`;
}
// R3905: code and output never share a repo; these output places of the family sit inside a Code repo.
function sameRepoWarn(rows) {
  if (!rows || !rows.length) return '';
  return `<div class="small warn">Output inside a code repo: ${rows.map(r => `<span class="mono">${esc(r.path)}</span> (${esc(r.what)}) is in <span class="mono">${esc(r.repo)}</span>`).join('; ')}. `
    + 'A card without Allow changes cannot write there. Move the output to its own repo.</div>';
}
// R1088: no worktree, but instances may commit in these repos: parallel instances share one checkout.
function sharedCheckoutsWarn(dirs) {
  if (!dirs || !dirs.length) return '';
  return `<div class="small warn">No worktree, but instances commit in ${dirs.map(d => `<span class="mono">${esc(d)}</span>`).join(', ')}: `
    + 'parallel instances share that checkout, so one\'s edits can end up in another\'s commit, and the merge queue / precheck do nothing. Add a row for it.</div>';
}
// R1109: repos this family only reads (no worktree): code map + knowledge anchors <name>:<path>. Read-only:
// `ab done` never auto-commits here. `unmapped`: anchor repo names nothing maps yet (as_of falls back to a date).
function codeRepoRowHtml(r) {
  return `<div class="adapter-row cr-row">
      <input class="cr-name" placeholder="name (default: folder)" value="${esc(r.name || '')}" autocomplete="off" style="width:9em">
      <input class="cr-repo grow" placeholder="repo path (empty = drop)" value="${esc(r.repo || '')}" autocomplete="off"></div>`;
}
function addCodeRepoRow() {
  const all = document.querySelectorAll('.cr-row'), last = all[all.length - 1];
  if (!last) return;
  last.insertAdjacentHTML('afterend', codeRepoRowHtml({}));
  last.nextElementSibling.querySelector('.cr-repo').focus();
}
function codeReposHtml(c) {
  if (!c) return '';
  const un = c.unmapped || [];
  const rows = (c.rows || []).length ? c.rows : (un.length ? un.map(n => ({ name: n })) : [{}]);
  const why = 'Outside repos (or folders) this family consults but never writes, e.g. a game\'s source. Listing one gives it a name: ab code map can scan it, and knowledge entries anchored <name>:<path> are checked for staleness when it changes. Not a read permission: unlisted folders can still be read. Code repos are already known. Policy key: code_repos.';
  // R1124: say it in the user's terms: which name, what is lost, what to do
  const warn = un.length ? `<div class="small warn">Knowledge entries point into ${un.map(n => `<span class="mono">${esc(n)}</span>`).join(', ')}, but no repo here says where that is on disk, so they are never checked for staleness. Fill in its path.</div>` : '';
  return `<section class="setgrp adapter-pick"><h3 title="${esc(why)}">Reference (read only)</h3>
    ${rows.map(codeRepoRowHtml).join('')}
    <div class="adapter-row"><button id="code-repos-add" class="small ghost" title="Add a repo">Add</button>
      <button id="code-repos-save" class="small" title="Applies at once">Save</button></div>${warn}</section>`;
}
// R1313: the policy panel (rows from GET /api/settings `policy`, saved by POST /api/policy). Folded by default;
// one row per key, grouped. Scope: this plan (families.<name> in the global file) or all plans (its top level).
// Save sends only the inputs that differ from what the row shows; Reset drops the key from the scope's layer.
// A redraw after a save keeps the other inputs the user has changed but not saved (`keep`).
const POL_SRC = { default: 'default', global: 'all plans', family: 'this plan' };
function polShown(r, scope) { return scope === 'global' ? (r.global_set ? r.global_value : r.default) : r.value; }
function polText(v) { return v == null ? '' : Array.isArray(v) ? v.join(', ') : String(v); }
function polCtl(r, scope) {
  const v = polShown(r, scope), k = esc(r.key);
  if (!r.editable) return `<span class="mono small">${esc(polText(v) || 'none')}</span>`;
  if (r.type === 'list') return `<input data-pol="${k}" type="text" value="${esc(polText(v))}" placeholder="none" autocomplete="off">`;   // R4844: comma-separated
  if (r.type === 'bool') return `<input type="checkbox" data-pol="${k}"${v ? ' checked' : ''}>`;
  if (r.type === 'enum') return `<select data-pol="${k}">${(r.choices || []).map(c => `<option${c === v ? ' selected' : ''}>${esc(c)}</option>`).join('')}</select>`;
  const num = r.type === 'int' || r.type === 'number';
  const attrs = num ? `type="number" step="${r.type === 'int' ? 1 : 'any'}"${r.min != null ? ` min="${esc(r.min)}"` : ''}${r.max != null ? ` max="${esc(r.max)}"` : ''}` : 'type="text"';
  return `<input data-pol="${k}" ${attrs} value="${esc(polText(v))}" placeholder="${r.nullable ? 'none' : ''}" autocomplete="off">`;
}
function polRead(el, r) {   // the input's value as POST /api/policy takes it (null = set a nullable key to none)
  if (r.type === 'bool') return el.checked;
  if (r.type === 'list') return el.value.split(',').map(x => x.trim()).filter(Boolean);
  const t = el.value.trim();
  if (r.type === 'enum') return t;
  if (t === '') return r.nullable ? null : '';
  if (r.type === 'int' || r.type === 'number' || (r.type === 'duration' && /^\d+(\.\d+)?$/.test(t))) return Number(t);
  return t;
}
function policyHtml(p, msg, isErr) {
  if (!p) return '';
  const scope = S.policyScope || 'family', glob = scope === 'global';
  const row = r => {
    const set = glob ? r.global_set : r.family_set;
    const src = glob ? (r.global_set ? 'global' : 'default') : r.source;
    const tags = [`<span class="pol-tag${src === scope ? ' own' : ''}">${POL_SRC[src] || esc(src)}</span>`];
    if (glob && r.family_set) tags.push('<span class="pol-tag">this plan overrides it</span>');
    if (!glob && r.ceiling != null) tags.push(`<span class="pol-tag">all-plans limit ${esc(r.ceiling)}</span>`);
    if (r.applies === 'restart') tags.push('<span class="pol-tag">applies after daemon restart</span>');
    if (!r.editable) tags.push('<span class="pol-tag">read-only</span>');
    const reset = set && r.editable ? `<button class="small ghost" data-pol-reset="${esc(r.key)}" title="${glob ? 'Remove it from the all-plans layer: back to the built-in default' : 'Remove this plan\'s own value: inherit again'}">Reset</button>` : '';
    return `<div class="pol-row"><div class="pol-what" title="Policy key: ${esc(r.key)}">${esc(r.what)}<div class="pol-tags">${tags.join('')}</div></div>
      <div class="pol-ctl">${polCtl(r, scope)}${reset}</div></div>`;
  };
  // R3732: each group (Capacity, Budget, Approval, ...) is its own drawer, folded by default; the ones the user
  // opened stay open across redraws (S.polGrpOpen, kept by the toggle listener). The summary counts the rows
  // and how many of them this scope sets.
  const groups = [];
  (p.rows || []).forEach(r => { let g = groups.find(x => x.name === r.group); if (!g) { g = { name: r.group, rows: [] }; groups.push(g); } g.rows.push(r); });
  const opened = S.polGrpOpen || new Set();
  const rows = groups.map(g => {
    const own = g.rows.filter(r => glob ? r.global_set : r.family_set).length;
    return `<details class="pol-grp-d" data-polgrp="${esc(g.name)}"${opened.has(g.name) ? ' open' : ''}><summary class="pol-grp">${esc(g.name)} <span class="pol-n">${g.rows.length}${own ? `, ${own} set here` : ''}</span></summary>${g.rows.map(row).join('')}</details>`;
  }).join('');
  const n = (p.rows || []).filter(r => r.source !== 'default').length;
  const why = 'Limits and switches the daemon runs this plan by. This plan: only this plan (wins over all plans). All plans: every plan on this machine.';
  const off = p.path ? '' : '<div class="small warn">The global policy layer is off, so nothing can be saved here.</div>';
  const err = p.error ? `<div class="small warn">${esc(p.error)}</div>` : '';
  return `<section class="setgrp adapter-pick" id="policy-panel"><details${S.policyOpen ? ' open' : ''}>
    <summary class="pol-sum" title="${esc(why)}">Policy <span class="pol-n">${(p.rows || []).length} keys, ${n} not default</span></summary>
    ${off}${err}
    <div class="adapter-row"><select id="policy-scope" title="Which layer Save and Reset write">
        <option value="family"${glob ? '' : ' selected'}>This plan</option><option value="global"${glob ? ' selected' : ''}>All plans</option></select>
      <button id="policy-save" class="small"${p.path ? '' : ' disabled'} title="Saves the values you changed">Save</button></div>
    <div id="policy-msg" class="small ${isErr ? 'warn' : 'muted'}"${msg ? '' : ' hidden'}>${esc(msg || '')}</div>
    ${rows}
    ${(p.idle || []).length ? `<div class="muted small pol-foot">Not shown, no effect in this plan now: ${p.idle.map(r => `<span class="mono" title="${esc(r.what + ' — ' + r.why)}">${esc(r.key)}</span>`).join(', ')}</div>` : ''}
    ${p.path ? `<div class="muted small pol-foot">Stored in <span class="mono">${esc(p.path)}</span></div>` : ''}
  </details></section>`;
}
function policyEdits() {   // {key: value} of the inputs that differ from what their row shows
  const out = {};
  document.querySelectorAll('#policy-panel [data-pol]').forEach(el => {
    const r = ((S.policy || {}).rows || []).find(x => x.key === el.dataset.pol);
    if (!r) return;
    const v = polRead(el, r);
    if (polText(v) !== polText(polShown(r, S.policyScope || 'family'))) out[r.key] = v;
  });
  return out;
}
function drawPolicy(msg, isErr, keep) {
  const sec = $('#policy-panel'); if (!sec) return;
  sec.outerHTML = policyHtml(S.policy, msg, isErr);
  for (const [k, v] of Object.entries(keep || {})) {
    const el = document.querySelector(`#policy-panel [data-pol="${CSS.escape(k)}"]`);
    if (!el) continue;
    if (el.type === 'checkbox') el.checked = !!v; else el.value = polText(v);
  }
}
function policyMsg(text, isErr) {
  const m = $('#policy-msg'); if (!m) return;
  m.textContent = text; m.className = 'small ' + (isErr ? 'warn' : 'muted'); m.hidden = !text;
}
async function policySend(changes, keep) {
  try {
    const r = await api('/api/policy', { scope: S.policyScope || 'family', changes });
    S.policy = r.policy;
    drawPolicy(!(r.changed || []).length ? 'Nothing changed' : r.restart ? 'Saved; applies after the daemon restarts' : 'Saved; applies on the next tick', false, keep);
  } catch (e) { policyMsg(e.message, true); }   // the inputs stay as the user left them
}
function savePolicy() {
  const edits = policyEdits();
  if (!Object.keys(edits).length) { policyMsg('Nothing to save: no value was changed'); return; }
  policySend(edits, {});
}
function resetPolicyKey(key) {
  const keep = policyEdits();
  delete keep[key];
  policySend({ [key]: { reset: true } }, keep);
}
async function policyScopeChange(sel) {   // ask(): a native dialog returns at once in the VS Code tab
  const next = sel.value;
  if (Object.keys(policyEdits()).length && !(await ask('Discard the values you changed but did not save?'))) { sel.value = S.policyScope || 'family'; return; }
  S.policyScope = next;
  drawPolicy();
}
async function saveCodeRepos() {
  const rows = [...document.querySelectorAll('.cr-row')].map(el => ({
    name: el.querySelector('.cr-name').value.trim(), repo: el.querySelector('.cr-repo').value.trim() }));
  try {
    const r = await api('/api/code_repos', { rows });
    toast(`Reference saved (${Object.keys(r.code_repos || {}).length})`);
    await loadSettings();
  } catch (e) { toast(e.message, true); }
}
async function saveWorktrees() {
  const rows = [...document.querySelectorAll('.wt-row')].map(el => ({
    workload: el.querySelector('.wt-wl').value.trim(), repo: el.querySelector('.wt-repo').value.trim(),
    base: el.querySelector('.wt-base').value.trim() }));
  try {
    const r = await api('/api/worktrees', { rows });
    const n = Object.keys(r.worktrees || {}).length;
    toast(`Code saved (${n}); applies after the daemon restarts`);
    await loadSettings();
  } catch (e) { toast(e.message, true); }
}
async function selectAdapter() {
  const sel = $('#adapter-select'); if (!sel) return;
  const folder = sel.value;
  const a = (S.adapters || []).find(x => x.folder === folder);
  if (a && a.selected) { toast('Already the current worker'); return; }
  try {
    const r = await api('/api/adapter', { adapter: folder });
    toast(`Worker set to ${r.name}; applies after the daemon restarts`);
    await loadSettings();
  } catch (e) { toast(e.message, true); }
}

async function loadAttach() {
  const log = $('#attach-log'), note = $('#attach-note'), send = $('#attach-send'), ta = $('#attach-text');
  const local = S.attachLocal, at = attachOf(S.state);
  if (!at) return;
  if (!at.enabled && !local) {   // R14736: without a runtime the executor's turn records still read
    log.innerHTML = `<div class="msg sys">Attach is disabled.\n${esc(at.reason)}</div>`;
    $('#attach-meta').textContent = ''; send.disabled = true; ta.disabled = true; note.textContent = ''; return;
  }
  if (!S.attachInst) {
    log.innerHTML = `<div class="msg sys">No active instance to attach to. The daemon starts instances when the spec or the queue wants one.</div>`;
    send.disabled = true; ta.disabled = true; return;
  }
  try {
    const q = '?instance=' + encodeURIComponent(S.attachInst);
    const v = local ? await localApi('/api/runner/attach' + q) : await api('/api/attach' + q);
    morph($('#attach-meta'), `${esc(v.name || v.id)} · ${esc(v.workload)} · ${badge(v.running ? 'running' : v.state === 'active' ? 'idle' : v.state)} · ctx ${pct(v.context_pct)} · total ${usd(v.cost_usd)} · runtime ${esc(v.attach.runtime || '')}`);
    const sig = JSON.stringify(v.turns) + v.running;
    if (sig !== S.attachSig) {
      S.attachSig = sig;
      const atBottom = log.scrollHeight - log.scrollTop - log.clientHeight < 40;
      morph(log, v.turns.map(t => {
        const who = t.kind === 'attach' ? 'you' : `daemon · ${t.kind}`;
        const xk = v.id + '|' + t.n, fold = t.kind !== 'attach' && !S.openMsgs.has(xk);   // R1209: an unfolded brief stays unfolded
        const sent = t.sent == null ? '' : `<div class="msg ${t.kind === 'attach' ? 'out' : 'sys'}${fold ? ' long' : ''}" data-x="${esc(xk)}"><div class="who">turn ${t.n} · ${esc(who)}${t.t ? ' · ' + age(t.t) + ' ago' : ''}</div>${esc(t.sent)}</div>`;
        const meta = [t.cost_usd != null ? usd(t.cost_usd) : '', t.secs != null ? dur(t.secs).replace(/^0m$/, '<1m') : '',
          t.error ? 'error' : ''].filter(Boolean).join(' · ');
        const steps = (v.steps && !t.running ? stepsBox(v.id, t.n) : '') + auditBox(t.audit, xk);
        const reply = t.running ? `<div class="msg in"><div class="who">${esc(v.name || v.id)}</div>… working</div>${v.steps ? stepsBox(v.id, t.n, true) : ''}`
          : t.reply != null ? `<div class="msg in"><div class="who">${esc(v.name || v.id)} · turn ${t.n}${meta ? ' · ' + esc(meta) : ''}</div>${md(t.reply)}</div>${steps}`
            : t.error ? `<div class="msg sys">turn ${t.n} failed: ${esc(t.error)}</div>${steps}` : steps;
        return sent + reply;
      }).join('') || '<div class="msg sys">No turns recorded yet.</div>');
      if (atBottom) log.scrollTop = log.scrollHeight;
      log.querySelectorAll('details[data-steps][open]').forEach(d => { if (!S.steps[d.dataset.steps]) loadSteps(d); });
    }
    send.disabled = !v.can_send; ta.disabled = local || v.state !== 'active';
    note.textContent = local ? 'Your executor on this machine runs this instance: read only here, nothing of it goes to the host.'
      : v.can_send ? 'Runs one turn through the runtime adapter; the daemon records its cost.' :
      v.running ? 'A turn is in flight; send when it ends.' : `Instance is ${v.state}: history only.`;
  } catch (e) { note.textContent = e.message; send.disabled = true; }
}
// R315: what went wrong inside a turn, parsed by the console from the turn's raw output (not the agent's word)
function auditBox(a, key) {
  if (!a || (!a.tool_errors && !a.pytest.length)) return '';
  const last = a.pytest[a.pytest.length - 1], bad = last && (last.failed + last.errors) > 0;
  const head = [a.tool_errors ? `${a.tool_errors} tool error${a.tool_errors === 1 ? '' : 's'}` : '',
    a.denied.length ? `${a.denied.length} denied by permissions` : '',
    last ? `pytest ${last.passed} passed / ${last.failed + last.errors} failed${a.pytest.length > 1 ? ` (last of ${a.pytest.length} runs)` : ''}` : '']
    .filter(Boolean).join(' · ');
  const cls = bad || a.tool_errors ? ' err' : '';
  const den = a.denied.map(d => `<li class="st-res err"><b>denied</b> ${esc(d.tool)} <code>${esc(d.text)}</code></li>`).join('');
  const errs = a.errors.map(e => `<li class="st-res err"><b>${esc(e.tool)}</b> <code>${esc(e.text)}</code><br>${esc(e.out)}</li>`).join('');
  const runs = a.pytest.map(r => `<li class="st-res${r.failed + r.errors ? ' err' : ''}">pytest ${r.passed} passed, ${r.failed + r.errors} failed <code>${esc(r.cmd)}</code>` +
    (r.failed_names.length ? `<br>${r.failed_names.map(esc).join('<br>')}` : '') + '</li>').join('');
  // R1209: open state kept across the attach log's redraws (S.openAudit), like stepsBox's S.openSteps
  return `<details class="steps audit${cls}" data-audit="${esc(key)}"${S.openAudit.has(key) ? ' open' : ''}><summary>${esc(head)}</summary><ul class="stepl">${den}${errs}${runs}</ul></details>`;
}
// what the instance said and did inside a turn: loaded when opened, kept while the drawer re-renders
function stepsBox(inst, n, live) {
  const key = inst + '|' + n, open = S.openSteps.has(key), got = S.steps[key];
  const body = got ? stepsHtml(got) : '<div class="muted small">loading…</div>';
  return `<details class="steps" data-steps="${esc(key)}"${open ? ' open' : ''}><summary>${live ? 'steps so far' : 'steps'}${got ? ' (' + got.length + ')' : ''}</summary>${open ? body : ''}</details>`;
}
function stepsHtml(list) {
  if (!list.length) return '<div class="muted small">no steps recorded</div>';
  return `<ul class="stepl">${list.map(s => s.kind === 'tool' ? `<li class="st-tool"><b>${esc(s.tool || 'tool')}</b> <code>${esc(s.text)}</code></li>`
    : s.kind === 'tool_result' ? `<li class="st-res${s.error ? ' err' : ''}">${esc(s.text) || '<span class="muted">(empty)</span>'}</li>`
      : s.kind === 'note' ? `<li class="muted">${esc(s.text)}</li>` : `<li class="st-text">${esc(s.text)}</li>`).join('')}</ul>`;
}
async function loadSteps(det, force) {
  const key = det.dataset.steps, [inst, n] = [key.slice(0, key.lastIndexOf('|')), key.slice(key.lastIndexOf('|') + 1)];
  if (S.steps[key] && !force) { det.innerHTML = det.querySelector('summary').outerHTML + stepsHtml(S.steps[key]); return; }
  try {
    const q = `?instance=${encodeURIComponent(inst)}&n=${encodeURIComponent(n)}`;
    const r = S.attachLocal ? await localApi('/api/runner/steps' + q) : await api('/api/steps' + q);
    S.steps[key] = r.steps;
    if (det.isConnected) det.innerHTML = `<summary>steps (${r.steps.length})</summary>` + stepsHtml(r.steps);
  } catch (e) { if (det.isConnected) det.innerHTML = det.querySelector('summary').outerHTML + `<div class="muted small">${esc(e.message)}</div>`; }
}
async function sendAttach(ev) {
  if (ev) ev.preventDefault();
  const ta = $('#attach-text'), text = ta.value;
  if (!text.trim() || !S.attachInst) return;
  const trigger = sendTrigger(ev, ev && ev.type === 'submit' ? 'submit' : null,
                              { focused: document.activeElement === ta, text_len: text.length });   // R2717
  $('#attach-send').disabled = true;
  try {
    const r = await api('/api/attach', { instance: S.attachInst, text, trigger });
    ta.value = ''; toast(`Turn ${r.turn} sent`);
  } catch (e) { toast(e.message, true); }
  S.attachSig = ''; await loadAttach();
}

// ------------------------------------------------------------------ events
// R14492: the boxes' events (New task and Quote alike, composerBox), all delegated: a Quote box is re-created by
// the poll's redraw. The file picker, paste into the box's text and drag-drop onto the box feed addBoxImages.
document.addEventListener('change', e => {
  if (e.target.matches && e.target.matches('select.model')) refillEffort(e.target);   // R4221
  const am = e.target.closest('input[data-amod]');   // R7096 A: the answer box's Allow changes switch
  if (am) { answerModify[am.dataset.amod] = am.checked; return; }
  const box = e.target.closest('.cbox'); if (!box) return;
  if (e.target.matches('.imgfile')) { addBoxImages(box.dataset.box, e.target.files); e.target.value = ''; }
  if (box.dataset.send === 'task') saveDraft(box);
});
// R14186-1: the effort slider moved (capture: the value is set before a New task draft keeps it)
document.addEventListener('input', e => { if (e.target.matches && e.target.matches('input.effort-range')) effortSlid(e.target); }, true);
document.addEventListener('input', e => { const box = e.target.closest && e.target.closest('.cbox[data-send="task"]'); if (box) saveDraft(box); });
document.addEventListener('paste', e => {
  const box = e.target.closest && e.target.closest('.cbox'); if (!box || e.target.tagName !== 'TEXTAREA') return;
  const fs = e.clipboardData && e.clipboardData.files;
  if (fs && [...fs].some(f => f.type && f.type.startsWith('image/'))) { e.preventDefault(); addBoxImages(box.dataset.box, fs); }
});
document.addEventListener('dragover', e => {
  const el = e.target.closest && e.target.closest('.cbox'); if (!el) return;
  if (e.dataTransfer && [...e.dataTransfer.types].includes('Files')) { e.preventDefault(); el.classList.add('drop'); }
});
document.addEventListener('dragleave', e => {
  const el = e.target.closest && e.target.closest('.cbox'); if (el && !el.contains(e.relatedTarget)) el.classList.remove('drop');
});
document.addEventListener('drop', e => {
  const el = e.target.closest && e.target.closest('.cbox'); if (!el) return;
  el.classList.remove('drop');
  if (e.dataTransfer && e.dataTransfer.files.length) { e.preventDefault(); addBoxImages(el.dataset.box, e.dataTransfer.files); }
});
document.addEventListener('click', async e => {
  const b = e.target.closest('button'); if (!b) return;
  const d = b.dataset;
  // R14492: a box's 📎, ✕ on one image, Discard (New task) and send (Submit / Quote)
  if (d.addimg) { const box = boxOf(d.addimg), f = box && $('.imgfile', box); if (f) f.click(); return; }
  if (d.rmimg) { (boxImages[d.rmimg] || []).splice(+d.i, 1); drawBoxChips(d.rmimg); return; }
  if (d.discard) { removeComposer(d.discard.replace(/^nt-/, '')); return; }
  if (d.sendBox) { const box = b.closest('.cbox'); if (box) await sendBox(box, b, e); return; }
  if (d.route) { b.disabled = true; await act('/api/route', { id: d.route, to: d.to }, r => `${d.route} → ${r.to} as ${r.id}`); S.flash = null; return; }
  if (d.answer) {
    const ta = document.querySelector(`[data-k="${CSS.escape(d.src)}"]`); const text = ta ? ta.value : '';
    if (!text.trim()) { toast('Write an answer first', true); return; }
    const modify = !!answerModify[d.answer];   // R7096 A: the Allow changes switch goes with the answer
    b.disabled = true; const r = await act('/api/answer', { id: d.answer, text, modify, trigger: clickTrigger(e) }, `Answered ${d.answer}${modify ? ' (changes allowed)' : ''}`);
    if (r) document.querySelectorAll(`[data-k="${CSS.escape(d.src)}"]`).forEach(x => { x.value = ''; });
    if (r) delete answerModify[d.answer];
    b.disabled = false; return;
  }
  if (d.pick) {   // R2904: an option goes alone; text in the box would be a second, conflicting answer
    const ta = document.querySelector(`[data-k="${CSS.escape(d.src)}"]`);
    if (ta && ta.value.trim()) { toast('Pick an option OR write your own reply, not both: clear the box to pick, or press Answer to send what you wrote', true); return; }
    const modify = !!answerModify[d.pick];
    b.disabled = true; const r = await act('/api/answer', { id: d.pick, option: d.key, modify, trigger: clickTrigger(e) }, `Answered ${d.pick}: ${d.key}${modify ? ' (changes allowed)' : ''}`);
    if (r) delete answerModify[d.pick];
    b.disabled = false; return;
  }
  if (d.more) { b.disabled = true; await loadMore(d.more); return; }
  if (d.expand) {
    if (S.openCards.has(d.expand)) S.openCards.delete(d.expand); else S.openCards.add(d.expand);
    renderTasks(S.state); return;
  }
  // R5939: a read card moves to Done; fold it on the way (it would otherwise stay unfolded there)
  if (d.read) { b.disabled = true; S.openCards.delete(d.read); await act('/api/read', { id: d.read }, `${d.read} marked read`); return; }
  if (d.rwread) { b.disabled = true; await act('/api/rewind_read', { id: d.rwread }, null); return; }
  if (d.rewind) {   // R2051: the program reverts; a conflict shows as a warning under Alerts (R9064)
    if (!(await ask(`Rewind ${d.rewind}? Its own commits (and its sub-items') are reverted through the merge queue. No agent, no redo; on a conflict nothing changes and you get a warning.`))) return;
    b.disabled = true;
    await act('/api/rewind', { id: d.rewind }, x => x.state === 'queued' ? `${x.id}: ${x.message}`
      : `${x.id} not reverted (${x.state}); the lines are listed under Alerts (Sessions & processes)`);
    b.disabled = false; return;
  }
  if (d.decide) {
    const ta = document.querySelector(`[data-k="${CSS.escape(d.src)}"]`);
    b.disabled = true; await act('/api/decide', { id: d.decide, decision: d.d, note: ta && ta.value.trim() || null }, r => `${r.decision}d ${r.id}`); return;
  }
  if (d.cancel) { if (!(await ask(`Cancel ${d.cancel}?`))) return; await act('/api/cancel', { id: d.cancel }, `Cancelled ${d.cancel}`); return; }
  if (d.reconcile) { await act('/api/reconcile', {}, r => `Reconciled: ${r.open} open proposal(s)`); return; }
  if (d.attach) { openAttach(d.attach); return; }
  if (d.stop) {
    if (!(await ask(`Stop ${d.name}? The cards it holds go back to the queue and start over; it ends (recorded as stopped).`))) return;
    b.disabled = true; await act('/api/stop', { instance: d.stop }, r => r.message); return;
  }
  if (d.clear) { b.disabled = true; await act('/api/clear', { instance: d.clear }, r => r.message); return; }
  if (d.wtclean) {   // R10291
    if (!(await ask(`Delete worktree ${d.name} and branch ${d.branch}?\n${d.unm} unmerged commit(s) and any uncommitted changes in it are lost.`))) return;
    b.disabled = true; await act('/api/cleanup_worktree', { instance: d.wtclean }, r => r.message); return;
  }
  if (d.pause) {
    if (!(await ask('Pause this family? Every workload is set to paused and running instances are stopped.'))) return;
    b.disabled = true; await act('/api/pause', {}, r => r.message); return;
  }
  if (d.terminate) {   // confirm first: this kills the daemon process
    if (!(await ask('Terminate this family? The daemon stops and its watchdog task is removed; it stays down until you press Start.'))) return;
    b.disabled = true; await act('/api/terminate', {}, r => r.message); return;
  }
  if (d.start) { b.disabled = true; await act('/api/start', {}, r => r.message); return; }
});
document.addEventListener('keydown', e => {
  if (isSubmitKey(e) && e.target.matches('textarea[data-enter]')) {
    const btn = document.querySelector(`button[data-src="${CSS.escape(e.target.dataset.k)}"][data-enter-btn]`);
    if (btn) {
      e.preventDefault();
      TRIG.key = { at: Date.now(), t: sendTrigger(e, 'enter', { focused: true, text_len: e.target.value.length }) };   // R2717
      btn.click();
    }
  }
  if (e.key === 'Escape' && $('#ask-dlg').open) return;   // Esc closes the dialog only
  if (e.key === 'Escape' && !$('#attach').hidden) closeAttach();
  if (e.key === 'Escape' && !$('#skill').hidden) closeSkill();
  if (e.key === 'Escape' && !$('#settings').hidden) closeSettings();
  if (e.key === 'Escape' && !$('#card').hidden) closeCard();
});
// R4160: a linked card id anywhere on the page opens the card drawer (capture: before a <summary> folds)
document.addEventListener('click', e => {
  const a = e.target.closest && e.target.closest('a.cardref'); if (!a) return;
  e.preventDefault(); e.stopPropagation(); openCard(a.dataset.card);
}, true);
if (TOUCH) {   // R17054
  $('#attach-text').placeholder = noEnter($('#attach-text').placeholder);
  // no hover on a touch screen: a tap on something that only explains itself on hover shows that text
  document.addEventListener('click', e => {
    const el = e.target.closest && e.target.closest('[title]');
    if (!el || !el.title || e.target.closest('button, a, summary, label, select, input, textarea')) return;
    toast(el.title, false, Math.min(12000, 2600 + el.title.length * 40));
  });
  const view = window.visualViewport;
  if (view) ['resize', 'scroll'].forEach(ev => view.addEventListener(ev, () => keyboardFit(view)));
}
$('#card-close').addEventListener('click', closeCard);
$('#card-back').addEventListener('click', cardBack);
// R8918: a <details> with a key: its state goes into FOLD (only when unlike its default, data-kd), from where the
// next redraw draws it. toggle does not bubble: capture it. A toggle idiomorph's patch caused reads back the state
// that redraw drew from FOLD, so it changes nothing.
document.addEventListener('toggle', e => {
  const d = e.target; if (!d || d.tagName !== 'DETAILS' || !d.dataset.k) return;
  if (d.open === !!d.dataset.kd) FOLD.delete(d.dataset.k); else FOLD.set(d.dataset.k, d.open);
}, true);
window.addEventListener('hashchange', () => { const m = /^#((?:[\w-]+:)?[RDCPNI]\d+)$/i.exec(location.hash); if (m) openCard(m[1]); });
$('#fam-form').addEventListener('submit', async e => {
  e.preventDefault();
  const name = $('#fam-name').value.trim();
  if (!name) { $('#fam-name').focus(); return; }
  const r = await familyPost({ op: 'add', name, goal: $('#fam-goal').value.trim() });
  if (r) { $('#fam-dlg').close(); gotoFamily(r.name); }
});
$('#fam-cancel').addEventListener('click', () => $('#fam-dlg').close());
$('#ask-ok').addEventListener('click', () => closeAsk(true));
$('#ask-cancel').addEventListener('click', () => closeAsk(false));
$('#ask-input').addEventListener('keydown', e => { if (isSubmitKey(e)) { e.preventDefault(); closeAsk(true); } });
$('#ask-dlg').addEventListener('cancel', e => { e.preventDefault(); closeAsk(false); });   // Esc
$('#ask-dlg').addEventListener('close', () => { if (!$('#ask-dlg').open) closeAsk(false); });   // closed some other way
document.addEventListener('click', e => {   // embedded: a new-window link goes to the frame around the console
  const a = EMBED && e.target.closest && e.target.closest('a[target="_blank"]'); if (!a) return;
  e.preventDefault(); toFrame({ type: 'brickyard.open', url: a.href });
});
// R8635-3: the Join dialog: the code and this computer's name go to this console, which forwards them to the host's public address
$('#join-form').addEventListener('submit', async e => {
  e.preventDefault();
  const code = $('#join-code').value.trim(), device = $('#join-device').value.trim();
  if (!code) { $('#join-code').focus(); return; }
  const r = await joinPost({ op: 'apply', code, device });
  if (r) { $('#join-dlg').close(); toast('Request sent: the board owner approves it in ⚙ Cooperate'); refresh(true); }
});
$('#enroll-form').addEventListener('submit', enrollSend);   // R16742
$('#enroll-again').addEventListener('click', enrollForget);
$('#join-cancel').addEventListener('click', () => $('#join-dlg').close());
$('#manual-menu .msel-menu').addEventListener('click', e => {
  const b = e.target.closest('button[data-manual]'); if (!b) return;
  $('#manual-menu').open = false; openSkill(b.dataset.manual);
});
document.addEventListener('click', e => { const d = $('#manual-menu'); if (d.open && e.target.isConnected && !d.contains(e.target)) d.open = false; });
// R14157 (R14133-1): the ? help dialog. Its text (Chinese and English) is /help.html, fetched on each open; the
// language starts from the browser's and a pick is kept
function helpLang(l) {
  document.querySelectorAll('#help-dlg [data-help]').forEach(d => { d.hidden = d.dataset.help !== l; });
  document.querySelectorAll('#help-dlg [data-helplang]').forEach(b => b.classList.toggle('primary', b.dataset.helplang === l));
}
$('#btn-help').addEventListener('click', async () => {
  try {
    const r = await fetch('/help.html', { cache: 'no-store' });
    if (!r.ok) throw new Error(`help: HTTP ${r.status}`);
    $('#help-body').innerHTML = await r.text();   // our own static file, not user data
  } catch (e) { toast(e.message, true); return; }
  let l = null; try { l = localStorage.getItem('helpLang'); } catch (e) { /* storage off */ }
  helpLang(l || (/^zh/i.test(navigator.language || '') ? 'zh' : 'en'));
  $('#help-dlg').showModal();
});
$('#help-dlg').addEventListener('click', e => {
  const b = e.target.closest('[data-helplang]');
  if (b) { helpLang(b.dataset.helplang); try { localStorage.setItem('helpLang', b.dataset.helplang); } catch (e2) { /* storage off */ } return; }
  if (e.target.id === 'help-close' || e.target === $('#help-dlg')) $('#help-dlg').close();
});
$('#btn-settings').addEventListener('click', settingsClick);
$('#settings-close').addEventListener('click', closeSettings);
$('#settings-body').addEventListener('click', e => {
  const r = e.target.closest('button.reveal'); if (r) return revealPath(r.dataset.path);
  const c = e.target.closest('button.copy'); if (c) return copyPath(c.dataset.path);
  if (e.target.closest('#adapter-save')) return selectAdapter();
  if (e.target.closest('#worktrees-save')) return saveWorktrees();
  if (e.target.closest('#worktrees-add')) return addWorktreeRow();
  if (e.target.closest('#code-repos-save')) return saveCodeRepos();
  if (e.target.closest('#code-repos-add')) return addCodeRepoRow();
  if (e.target.closest('#account-use')) return accountOp('use');
  if (e.target.closest('#account-add')) return accountOp('add');
  if (e.target.closest('#account-remove')) return accountOp('remove');
  if (e.target.closest('#policy-save')) return savePolicy();
  if (e.target.closest('#goal-save')) return saveGoal();
  if (e.target.closest('#userprefs-save')) return saveUserprefs();
  const mb = e.target.closest('.mem-kind button[data-mem]'); if (mb) return memoryButton(mb);   // R13384
  const pr =e.target.closest('button[data-pol-reset]'); if (pr) return resetPolicyKey(pr.dataset.polReset);
  const cc = e.target.closest('#coop-copy');   // R8635-2
  if (cc) return navigator.clipboard.writeText(cc.dataset.code).then(() => toast('Code copied'), err => {
    if (EMBED) { toFrame({ type: 'brickyard.copy', text: cc.dataset.code }); toast('Code copied'); return; }
    toast('Copy failed: ' + err.message, true);
  });
  if (e.target.closest('#coop-regen')) return coopOp('regen');
  if (e.target.closest('#dev-retry')) return devicesOp('enable');   // R16743
  const co = e.target.closest('button.coop-op'); if (co) return coopOp(co.dataset.op, co);
  if (e.target.closest('a.to-code-sec')) { e.preventDefault(); const cs = $('#code-sec'); if (cs) cs.scrollIntoView({ behavior: 'smooth', block: 'start' }); }   // R9095-1
});
$('#settings-body').addEventListener('change', e => {
  if (e.target.id === 'adapter-select') adapterInfo(e.target.value);
  if (e.target.id === 'coop-switch') { const on = e.target.checked; e.target.checked = !on; coopOp(on ? 'enable' : 'disable'); }   // R8635-2: the server's answer redraws it
  if (e.target.id === 'dev-switch') devicesOp(e.target.checked ? 'enable' : 'disable');   // R16743
  if (e.target.matches('input.coop-set')) coopSet(e.target);   // R16744
  if (e.target.id === 'policy-scope') policyScopeChange(e.target);
});
// toggle does not bubble: capture it, so the Policy section stays open across its own redraws
$('#settings-body').addEventListener('toggle', e => {
  if (e.target.parentElement && e.target.parentElement.id === 'policy-panel') S.policyOpen = e.target.open;
  const g = e.target.dataset && e.target.dataset.polgrp;   // R3732: a policy group drawer
  if (g != null) { S.polGrpOpen = S.polGrpOpen || new Set(); if (e.target.open) S.polGrpOpen.add(g); else S.polGrpOpen.delete(g); }
}, true);
$('#skill-close').addEventListener('click', closeSkill);
$('#skill-act').addEventListener('click', skillRun);
$('#btn-new').addEventListener('click', newComposer);
$('#task-filter').addEventListener('change', e => {
  if (e.target.type !== 'checkbox') return;
  setFilter([...$('#task-filter').querySelectorAll('input:checked')].map(i => i.value));
});
$('#task-scope').addEventListener('change', e => {   // R10270
  S.scope = e.target.value === 'mine' ? 'mine' : 'everyone';
  store('scope', S.scope); render(true);
});
document.addEventListener('click', e => { const d = $('#task-filter'); if (d.open && e.target.isConnected && !d.contains(e.target)) d.open = false; });
$('#attach-close').addEventListener('click', closeAttach);
$('#attach-inst').addEventListener('change', e => { S.attachInst = e.target.value; S.attachSig = ''; loadAttach(); });
$('#attach-form').addEventListener('submit', sendAttach);
$('#attach-text').addEventListener('keydown', e => { if (isSubmitKey(e)) sendAttach(e); });
$('#attach-log').addEventListener('click', e => { const m = e.target.closest('.msg.long'); if (m) { m.classList.remove('long'); S.openMsgs.add(m.dataset.x); } });
$('#attach-log').addEventListener('toggle', e => {
  const d = e.target; if (!d.matches) return;
  if (d.matches('details[data-audit]')) { if (d.open) S.openAudit.add(d.dataset.audit); else S.openAudit.delete(d.dataset.audit); return; }
  if (!d.matches('details[data-steps]')) return;
  if (d.open) { S.openSteps.add(d.dataset.steps); loadSteps(d, d.querySelector('summary').textContent.includes('so far')); }
  else S.openSteps.delete(d.dataset.steps);
}, true);
const THEMES = ['system', 'light', 'dark'];
function applyTheme(t) { if (t === 'system') document.documentElement.removeAttribute('data-theme'); else document.documentElement.dataset.theme = t; $('#btn-theme').title = 'Theme: ' + t; }
$('#btn-theme').addEventListener('click', () => { const t = THEMES[(THEMES.indexOf(store('theme') || 'system') + 1) % 3]; store('theme', t); applyTheme(t); });

// ------------------------------------------------------------------ change stream (R14211, R14137-1)
// No timer asks the console anything. The page holds one GET /api/events open (ui/push.py); the console writes a
// line when what this page shows changed (a board write the board service tells it of, a daemon tick, an action,
// this machine's runner, a running turn's output), and the page then reads /api/state (conditional) and what it
// has open. R14997 (R14496): `hello` comes only once the console reached the board's service (or the shared
// board's host); when it cannot, the line is `down` {reason, error} and the page shows that sentence. A stream
// that ends is opened again after a pause that doubles from PUSH_BACKOFF_MS[0] up to PUSH_BACKOFF_MS[1] (a
// `hello` does not reset it; only a stream that stayed up PUSH_STABLE_MS does), so a console that cannot reach
// its service is asked once per pause, not every half second, and the page is not read again in between.
const PUSH = { up: false, conn: null, tries: 0, timer: null, restarting: false, upAt: 0, down: null };
const PUSH_RETRY_MS = [500, 1000, 2000, 4000, 8000, 15000];   // only after a `restart` line (the new console starts)
const PUSH_BACKOFF_MS = [1000, 60000], PUSH_STABLE_MS = 30000;
function pushDelay(tries) { return Math.min(PUSH_BACKOFF_MS[0] * Math.pow(2, tries), PUSH_BACKOFF_MS[1]); }
function lostLine(waitMs) {
  const btn = ' <button id="btn-reconnect" class="small">Reconnect</button>';
  const again = waitMs ? ` Trying again in ${Math.round(waitMs / 1000)} s.` : '';
  if (S.stale || PUSH.restarting) return `${badge('restarting', 'running')} the console is restarting on new code.` + btn;
  if (PUSH.down) return `${badge('unreachable', 'error')} ${esc(PUSH.down.error || PUSH.down.reason || 'the board cannot be reached')}${again}` + btn;
  return `${badge('offline', 'error')} cannot reach the console.${again}` + btn;
}
async function refreshOpen() {   // what is open besides the columns (R14364: not `followUp`, the Quote-box builder)
  if (!S.state || S.lost) return;
  if (!$('#attach').hidden && S.attachInst) loadAttach();
  if (S.me === 'local' && S.state.joining && S.state.joining.state === 'pending') joinPoll(S.state);
}
function onOutput() {   // R14997 (R14493): a running turn wrote more: the open attach drawer and its live steps
  if ($('#attach').hidden || !S.attachInst) return;
  loadAttach();
  $('#attach-log').querySelectorAll('details[data-steps][open]').forEach(d => {
    if (d.querySelector('summary').textContent.includes('so far')) loadSteps(d, true);
  });
}
async function onPush(msg) {
  if (msg.hello) {
    const fresh = PUSH.restarting || (S.boot && msg.hello !== S.boot);
    if (PUSH.restarting) PUSH.tries = 0;   // the new console is up: its restart's tries are spent
    PUSH.up = true; PUSH.restarting = false; PUSH.down = null; PUSH.upAt = Date.now();
    await refresh(fresh);            // catch up on what changed while not connected
    if (S.state && S.state.member) runnerPoll();
    return refreshOpen();
  }
  if (msg.down) { PUSH.down = msg.down; return; }
  if (msg.restart) { PUSH.restarting = true; S.stale = true; return; }
  if (msg.runner) runnerPoll();
  if (msg.output) onOutput();
  if (msg.changed) pullState();
}
// a change told while a read is on its way is read once more after it (that read may predate the change)
async function pullState() {
  if (S.busy) { PUSH.again = true; return; }
  do { PUSH.again = false; await refresh(false); } while (PUSH.again);
  refreshOpen();
}
async function pushConnect() {
  clearTimeout(PUSH.timer); PUSH.timer = null;
  if (PUSH.up || PUSH.conn) return;
  const ctl = PUSH.conn = new AbortController();
  PUSH.upAt = 0;
  try {
    const r = await authFetch(famPath('/api/events'), { signal: ctl.signal, cache: 'no-store' });
    if (r.status === 401 && !FAMILY.startsWith('shared:')) { PUSH.conn = null; return enrollShow(); }   // R16742: no retry, the page asks to register
    if (!r.ok || !r.body) throw new Error('HTTP ' + r.status);
    const rd = r.body.getReader(), dec = new TextDecoder();
    let buf = '';
    for (;;) {
      const { value, done } = await rd.read();
      if (done) break;
      buf += dec.decode(value, { stream: true });
      let i;
      while ((i = buf.indexOf('\n\n')) >= 0) {
        const block = buf.slice(0, i); buf = buf.slice(i + 2);
        const line = block.split('\n').find(l => l.startsWith('data:'));
        if (!line) continue;
        let msg = null; try { msg = JSON.parse(line.slice(5)); } catch (e) { }
        if (msg) { if (!msg.down) S.lost = false; onPush(msg); }
      }
    }
  } catch (e) { /* refused, offline, aborted: below */ }
  PUSH.up = false; PUSH.conn = null;
  if (ctl.signal.aborted) return;
  if (PUSH.restarting && PUSH.tries < PUSH_RETRY_MS.length) {
    PUSH.timer = setTimeout(pushConnect, PUSH_RETRY_MS[PUSH.tries++]);
    return;
  }
  if (PUSH.upAt && Date.now() - PUSH.upAt >= PUSH_STABLE_MS) PUSH.tries = 0;   // it was up a while: a fresh start
  const wait = pushDelay(PUSH.restarting ? PUSH_RETRY_MS.length : PUSH.tries);
  PUSH.tries++; PUSH.restarting = false;
  S.lost = true;
  $('#hstat').innerHTML = lostLine(wait);
  PUSH.timer = setTimeout(pushConnect, wait);
}
// coming back to the page (visible, focus, online) or Reconnect connects now; the pause keeps growing
function pushComeBack() { if (!PUSH.up && !PUSH.conn && !document.hidden) pushConnect(); }
document.addEventListener('visibilitychange', pushComeBack);
window.addEventListener('focus', pushComeBack);
window.addEventListener('online', pushComeBack);
document.addEventListener('click', e => { if (e.target && e.target.id === 'btn-reconnect') pushConnect(); });

// ------------------------------------------------------------------ boot
applyTheme(store('theme') || 'system');
// an old stored 'live' / 'all' / 'open' (before R611) falls back to Needs you
loadFilter();
(async () => {
  await refresh(true);
  pushConnect();
  composers().forEach(addComposer);
  if (S.state) restoreDrafts();   // R1816: what was typed before the page reloaded itself on new code
  const hc = /^#((?:[\w-]+:)?[RDCPNI]\d+)$/i.exec(location.hash); if (hc) openCard(hc[1]);   // R4160: a link to one card
  // Clock labels only. No network activity.
  setInterval(() => { if (!document.hidden) tick(); }, 1000);
})();
