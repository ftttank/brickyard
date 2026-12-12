// A shared board (one someone else hosts, which this family joined) in a VS Code tab (no vscode import; tested
// under node). The tab shows the console page bundled with the extension (out/console, copied from
// src/brickyard/ui/static at compile time), so a host on an older version cannot bring its own refresh timers;
// the host is asked for data only. While the tab is hidden, this server refuses /api/ reads and drops the open
// ones. A webview frame blocks confirm(), prompt(), alert() and popups, so a server on 127.0.0.1 passes every
// other request on to the host and adds two scripts to the page:
// - the shim: those dialogs ask this server (a synchronous request, answered once the user has answered the same
//   question in VS Code), and links and copies go to the extension like the local console's (page.ts);
// - the picker: one menu over the page's own Model and Effort selects of a new task (the owner's models, R10228),
//   with the names and descriptions this machine's Claude Code CLI gives them (models.ts) and effort on a slider.
//   The pick goes with the card as the selects' would, so it applies when the owner's daemon runs the card; a
//   member's runner starts every card with the member's own defaults (R12888).
// The same server also carries this machine's console into its tab (without the shim: that console draws its own
// dialogs), so both pages get the language script (i18n.ts) and its 中/EN button.
// The page sends the member token itself (Authorization: Bearer, read from the link's #token=...); this server
// neither reads nor keeps it.
import * as fs from 'fs';
import * as http from 'http';
import * as https from 'https';
import * as path from 'path';
import { isLang, Lang, LANG_PATH } from './i18n';
import { ModelMenu } from './models';

export interface Joined {
  url: string;      // the host's address
  token: string;    // this member's token
  family?: string;  // the board's family name on the host
}

/** The board a family folder joined (`_runtime/coordinator.json`, written by brickyard.members), else undefined. */
export function joinedBoard(familyDir: string): Joined | undefined {
  try {
    const c = JSON.parse(fs.readFileSync(path.join(familyDir, '_runtime', 'coordinator.json'), 'utf-8'));
    if (c?.joining?.state !== 'joined' || typeof c.url !== 'string' || typeof c.token !== 'string' || !c.token) return undefined;
    return { url: c.url.replace(/\/+$/, ''), token: c.token, family: typeof c.joining.family === 'string' ? c.joining.family : undefined };
  } catch {
    return undefined;
  }
}

/** Is `link` the joined board's own link (the host's origin, with #token=...)? */
export function isBoardLink(link: string, board: Joined | undefined): boolean {
  if (!board) return false;
  try {
    const u = new URL(link);
    return u.origin === new URL(board.url).origin && /^#(.*&)?token=/.test(u.hash);
  } catch {
    return false;
  }
}

/** The board's link on the host itself (members.join_link), for a browser. */
export function hostLink(board: Joined): string {
  return `${board.url}/${board.family ? `?family=${encodeURIComponent(board.family)}` : ''}#token=${encodeURIComponent(board.token)}`;
}

// ------------------------------------------------------------------ the scripts added to the page
export type DialogKind = 'confirm' | 'prompt' | 'alert';
export interface DialogAsk { kind: DialogKind; message: string; value?: string }
export interface DialogAnswer { ok: boolean; value?: string }
export type DialogHandler = (d: DialogAsk) => Promise<DialogAnswer>;

const SHIM_PATH = '/__brickyard/shim.js';
const PICKER_PATH = '/__brickyard/picker.js';
const MODELS_PATH = '/__brickyard/models';
const DIALOG_PATH = '/__brickyard/dialog';
const I18N_PATH = '/__brickyard/i18n.js';

/** The first script (before the page's own). It acts only inside a VS Code webview and posts to that webview
 * alone, as the console's own embed mode does (app.js PARENT). */
export const SHIM = `(() => {
  const a = location.ancestorOrigins;
  const PARENT = a && a.length && /^vscode-webview:\\/\\//.test(a[0]) ? a[0] : '';
  if (!PARENT) return;
  const post = (m) => parent.postMessage(m, PARENT);
  const ask = (body) => {
    try {
      const x = new XMLHttpRequest();
      x.open('POST', '${DIALOG_PATH}', false);
      x.setRequestHeader('Content-Type', 'application/json');
      x.send(JSON.stringify(body));
      return JSON.parse(x.responseText || '{}');
    } catch (e) { return {}; }
  };
  const str = (v) => (v === undefined || v === null ? '' : String(v));
  const msg = (m) => (window.__byTr ? window.__byTr(str(m)) : str(m));   // in the page's language (i18n.ts)
  window.confirm = (m) => ask({ kind: 'confirm', message: msg(m) }).ok === true;
  window.prompt = (m, v) => { const r = ask({ kind: 'prompt', message: msg(m), value: str(v) }); return r.ok ? str(r.value) : null; };
  window.alert = (m) => { ask({ kind: 'alert', message: msg(m) }); };
  window.open = (u) => { if (u) post({ type: 'brickyard.open', url: new URL(String(u), location.href).href }); return null; };
  try {
    if (navigator.clipboard) navigator.clipboard.writeText = (s) => { post({ type: 'brickyard.copy', text: str(s) }); return Promise.resolve(); };
  } catch (e) {}
  document.addEventListener('click', (e) => {
    const a = e.target && e.target.closest && e.target.closest('a[target="_blank"]');
    if (a && a.href) { e.preventDefault(); post({ type: 'brickyard.open', url: a.href }); }
  }, true);
})();
`;

/** Texts of the picker, in the page's language (the 中/EN button, i18n.ts). */
export interface PickerStrings {
  model: string; effort: string; default: string; moreModels: string; useDefault: string; chipTitle: string;
  levels: Record<string, string>;
}

export const PICKER_STRINGS: Record<Lang, PickerStrings> = {
  en: {
    model: 'Model', effort: 'Effort', default: 'Default', moreModels: 'More models', useDefault: 'Use default',
    chipTitle: 'Model and effort for this task. They apply when the board owner\'s daemon runs it; a member\'s runner uses its own defaults.',
    levels: { low: 'Low', medium: 'Medium', high: 'High', xhigh: 'Extra high', max: 'Max' },
  },
  zh: {
    model: '模型', effort: '思考强度', default: '默认', moreModels: '更多模型', useDefault: '恢复默认',
    chipTitle: '本任务的模型和思考强度。由看板主人的守护进程运行时生效；成员的 runner 使用自己的默认设置。',
    levels: { low: '低', medium: '中', high: '高', xhigh: '超高', max: '最高' },
  },
};

const PICKER_CSS = `.byp-hide{display:none!important}
.byp-chip{display:inline-flex;align-items:center;gap:5px;max-width:280px;white-space:nowrap;overflow:hidden;cursor:pointer}
.byp-chip .byp-m,.byp-chip .byp-e{overflow:hidden;text-overflow:ellipsis}
.byp-def{color:var(--muted,#8e97a8)}
.byp-pop{position:fixed;z-index:10000;width:310px;max-height:calc(100vh - 16px);overflow:auto;box-sizing:border-box;
background:var(--panel,#1a1e26);color:var(--text,#e3e7ee);border:1px solid var(--line,#2c3240);border-radius:8px;
box-shadow:0 8px 28px rgba(0,0,0,.35);padding:6px;font-size:13px}
.byp-sec{font-size:11px;text-transform:uppercase;letter-spacing:.04em;color:var(--muted,#8e97a8);padding:6px 8px 4px}
.byp-item,.byp-more{display:flex;align-items:flex-start;gap:8px;width:100%;text-align:left;background:none;border:0;
border-radius:6px;padding:6px 8px;color:inherit;cursor:pointer;font:inherit;box-sizing:border-box}
.byp-item:hover,.byp-item:focus,.byp-more:hover,.byp-more:focus{background:var(--panel2,#222733);outline:none}
.byp-ck{width:14px;flex:none;color:var(--accent,#5b8ff0);font-weight:700}
.byp-tx{display:flex;flex-direction:column;min-width:0}
.byp-nm{font-weight:600}
.byp-ds{color:var(--muted,#8e97a8);font-size:12px}
.byp-more{color:var(--muted,#8e97a8);font-size:12px;padding-left:30px}
.byp-sep{height:1px;background:var(--line,#2c3240);margin:6px 2px}
.byp-eff{padding:0 8px 6px}
.byp-erow{display:flex;align-items:center;gap:8px}
.byp-erow .byp-sec{flex:1;padding:6px 0 2px}
.byp-ev{font-weight:600}
.byp-reset{font:inherit;font-size:11px;padding:1px 7px;background:none;border:1px solid var(--line,#2c3240);border-radius:4px;
color:var(--muted,#8e97a8);cursor:pointer}
.byp-reset:disabled{opacity:.45;cursor:default}
.byp-range{width:100%;accent-color:var(--accent,#5b8ff0);margin:10px 0 4px;cursor:pointer}
.byp-ticks{display:flex;justify-content:space-between;font-size:11px;color:var(--muted,#8e97a8)}
.byp-ticks .on{color:var(--text,#e3e7ee);font-weight:600}`;

/** The last script (deferred: after the page's own). The models and levels are the selects' options (app.js
 * modelOptions / effortOptions); a pick is made in the select, whose change event refills the Effort select. */
export function pickerScript(): string {
  return `(() => {
  const SETS = ${JSON.stringify(PICKER_STRINGS)};
  let S = SETS[window.__byLang === 'zh' ? 'zh' : 'en'];
  const CSS = ${JSON.stringify(PICKER_CSS)};
  const lv = (l) => (S.levels && S.levels[l]) || l;
  const esc = (s) => String(s == null ? '' : s).replace(/[&<>"]/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' })[c]);
  let NAMES = {};   // model id -> { name, description, more }: this machine's CLI list, when it answers
  let pop = null;
  const info = (id) => NAMES[id] || { name: id, description: '', more: false };
  // the Model select and the Effort select beside it
  const pairOf = (el) => { const row = el.closest('.row') || el.parentElement; return { model: row.querySelector('select.model'), effort: row.querySelector('select.effort') }; };
  // a select's choices ('' is Default); a hidden select has none (the owner offers no models, the model no levels)
  const values = (sel) => (sel && !sel.hidden ? [...sel.options].map((o) => o.value).filter(Boolean) : []);
  // what Default stands for: the page writes it into the first option, "Default (x)"
  const dflt = (sel) => {
    const o = sel && sel.options[0], m = o && !o.value && /\\(([^()]*)\\)\\s*$/.exec(o.textContent || '');
    return m ? m[1] : '';
  };
  const defaultModel = (p) => { const d = dflt(p.model); return d && d !== 'CLI' ? info(d).name : ''; };
  function setSel(sel, v) {
    if (!sel || sel.value === v || ![...sel.options].some((o) => o.value === v)) return;
    sel.value = v;
    sel.dispatchEvent(new Event('change', { bubbles: true }));
  }
  function chipHtml(p) {
    const id = p.model.value || '';
    const name = id ? info(id).name : defaultModel(p) || S.default;
    const ls = values(p.effort), e = p.effort ? p.effort.value || '' : '', d = dflt(p.effort);
    const eff = !ls.length ? '' : e ? '<span class="byp-e">' + esc(lv(e)) + '</span>' : '<span class="byp-e byp-def">' + esc(d ? lv(d) : S.default) + '</span>';
    return '<span class="byp-m' + (id ? '' : ' byp-def') + '">' + esc(name) + '</span>' + (eff ? '<span class="byp-def">·</span>' + eff : '') + '<span class="byp-def">▾</span>';
  }
  function relabel() { document.querySelectorAll('.byp-chip').forEach((c) => { if (c._p && c._p.model) c.innerHTML = chipHtml(c._p); }); }
  // a New-task box lives until it is sent or discarded (the page redraws only the board around it): its two
  // selects give way to one chip. A Quote box is redrawn with the board, so its selects stay; a click opens the menu.
  function decorate() {
    document.querySelectorAll('.composer').forEach((c) => {
      const mdl = c.querySelector('select.model');
      if (!mdl || c.querySelector('.byp-chip') || !values(mdl).length) return;
      const p = pairOf(mdl);
      mdl.classList.add('byp-hide');
      if (p.effort) p.effort.classList.add('byp-hide');
      const chip = document.createElement('button');
      chip.type = 'button';
      chip.className = 'ghost small byp-chip';
      chip.title = S.chipTitle;
      chip._p = p;
      (p.effort || mdl).after(chip);
      chip.addEventListener('click', (e) => { e.preventDefault(); if (pop && pop.anchor === chip) close(); else open(chip, p); });
      chip.innerHTML = chipHtml(p);
    });
  }
  function close() { if (pop) { pop.el.remove(); pop = null; } }
  function open(anchor, p) {
    close();
    if (!values(p.model).length) return;
    const el = document.createElement('div');
    el.className = 'byp-pop';
    el.setAttribute('role', 'dialog');
    el.setAttribute('aria-label', S.model);
    document.body.appendChild(el);
    pop = { el, anchor, p, more: info(p.model.value).more };
    draw();
    el.addEventListener('click', onPopClick);
    el.addEventListener('input', onRange);
    el.addEventListener('keydown', onPopKey);
    const f = el.querySelector('.byp-item.on') || el.querySelector('.byp-item');
    if (f) f.focus();
  }
  function place() {
    const r = pop.anchor.getBoundingClientRect(), el = pop.el, w = el.offsetWidth, h = el.offsetHeight;
    el.style.left = Math.max(8, Math.min(r.left, innerWidth - w - 8)) + 'px';
    el.style.top = (r.bottom + 4 + h <= innerHeight - 8 || r.top - 4 - h < 8 ? Math.max(8, Math.min(r.bottom + 4, innerHeight - h - 8)) : r.top - 4 - h) + 'px';
  }
  function draw() {
    const { el, p } = pop, cur = p.model.value || '';
    const item = (id, name, desc) => '<button type="button" class="byp-item' + (id === cur ? ' on' : '') + '" data-id="' + esc(id) + '"' +
      (id ? ' title="' + esc(id) + '"' : '') + '><span class="byp-ck">' + (id === cur ? '✓' : '') + '</span><span class="byp-tx"><span class="byp-nm">' +
      esc(name) + '</span>' + (desc ? '<span class="byp-ds">' + esc(desc) + '</span>' : '') + '</span></button>';
    const ids = values(p.model), main = ids.filter((id) => !info(id).more), more = ids.filter((id) => info(id).more);
    const one = (id) => item(id, info(id).name, info(id).description);
    let h = '<div class="byp-sec">' + esc(S.model) + '</div>' + item('', S.default, defaultModel(p)) + main.map(one).join('');
    if (more.length) {
      h += '<button type="button" class="byp-more" aria-expanded="' + pop.more + '">' + esc(S.moreModels) + ' ' + (pop.more ? '▴' : '▾') + '</button>';
      if (pop.more) h += more.map(one).join('');
    }
    const ls = values(p.effort);
    if (ls.length) {
      const e = p.effort.value || '', d = dflt(p.effort);
      const at = e ? ls.indexOf(e) : -1, pos = at >= 0 ? at : (d && ls.includes(d) ? ls.indexOf(d) : Math.floor((ls.length - 1) / 2));
      h += '<div class="byp-sep"></div><div class="byp-eff"><div class="byp-erow"><span class="byp-sec">' + esc(S.effort) + '</span>' +
        '<span class="byp-ev' + (e ? '' : ' byp-def') + '">' + esc(e ? lv(e) : d ? S.default + ' (' + lv(d) + ')' : S.default) + '</span>' +
        '<button type="button" class="byp-reset"' + (e ? '' : ' disabled') + '>' + esc(S.useDefault) + '</button></div>' +
        '<input type="range" class="byp-range" min="0" max="' + (ls.length - 1) + '" step="1" value="' + pos + '" aria-label="' + esc(S.effort) + '">' +
        '<div class="byp-ticks">' + ls.map((l, i) => '<span' + (i === at ? ' class="on"' : '') + '>' + esc(lv(l)) + '</span>').join('') + '</div></div>';
    }
    el.innerHTML = h;
    place();
  }
  const alive = () => pop && document.contains(pop.p.model);
  function onPopClick(e) {
    if (!alive()) return close();
    const it = e.target.closest('.byp-item');
    if (it) { setSel(pop.p.model, it.dataset.id || ''); draw(); relabel(); const f = pop.el.querySelector('.byp-item.on'); if (f) f.focus(); return; }
    if (e.target.closest('.byp-more')) { pop.more = !pop.more; draw(); const m = pop.el.querySelector('.byp-more'); if (m) m.focus(); return; }
    if (e.target.closest('.byp-reset')) { setSel(pop.p.effort, ''); draw(); relabel(); }
  }
  function onRange(e) {
    if (!e.target.classList.contains('byp-range') || !alive()) return;
    const l = values(pop.p.effort)[+e.target.value];
    if (!l) return;
    setSel(pop.p.effort, l);
    const ev = pop.el.querySelector('.byp-ev');
    if (ev) { ev.textContent = lv(l); ev.classList.remove('byp-def'); }
    const rs = pop.el.querySelector('.byp-reset');
    if (rs) rs.disabled = false;
    pop.el.querySelectorAll('.byp-ticks span').forEach((s, i) => s.classList.toggle('on', i === +e.target.value));
    relabel();
  }
  function onPopKey(e) {
    if ((e.key !== 'ArrowDown' && e.key !== 'ArrowUp') || e.target.classList.contains('byp-range')) return;
    const items = [...pop.el.querySelectorAll('.byp-item, .byp-more')], i = items.indexOf(document.activeElement);
    const n = items[(i + (e.key === 'ArrowDown' ? 1 : -1) + items.length) % items.length];
    if (n) { e.preventDefault(); n.focus(); }
  }
  function start() {
    const st = document.createElement('style');
    st.textContent = CSS;
    document.head.appendChild(st);
    document.addEventListener('mousedown', (e) => {
      if (pop && !pop.el.contains(e.target) && !pop.anchor.contains(e.target)) close();
      const s = e.target.closest && e.target.closest('select.model, select.effort');
      if (!s || e.button !== 0 || s.classList.contains('byp-hide') || !values(pairOf(s).model).length) return;
      e.preventDefault();
      s.focus();
      if (pop && pop.anchor === s) close(); else open(s, pairOf(s));
    }, true);
    document.addEventListener('keydown', (e) => {
      if (pop && e.key === 'Escape') { e.preventDefault(); e.stopPropagation(); const a = pop.anchor; close(); a.focus(); return; }
      const s = e.target.closest && e.target.closest('select.model, select.effort');
      if (s && !s.classList.contains('byp-hide') && !e.altKey && [' ', 'Enter', 'ArrowDown', 'ArrowUp'].includes(e.key)
        && values(pairOf(s).model).length) { e.preventDefault(); open(s, pairOf(s)); }
    }, true);
    // after the page's own handler, which refills the Effort select when the model changes
    document.addEventListener('change', (e) => { if (e.target.matches && e.target.matches('select.model, select.effort')) relabel(); });
    addEventListener('brickyard:lang', (e) => {
      S = SETS[e.detail === 'zh' ? 'zh' : 'en'];
      document.querySelectorAll('.byp-chip').forEach((c) => { c.title = S.chipTitle; });
      relabel();
      if (pop) draw();
    });
    addEventListener('resize', close);
    document.addEventListener('scroll', (e) => { if (pop && !pop.el.contains(e.target)) close(); }, true);
    let queued = false;
    new MutationObserver(() => { if (!queued) { queued = true; requestAnimationFrame(() => { queued = false; decorate(); }); } })
      .observe(document.getElementById('composers') || document.body, { childList: true, subtree: true });
    decorate();
  }
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', start); else start();
  fetch('${MODELS_PATH}', { cache: 'no-store' }).then((r) => (r.ok ? r.json() : null)).then((j) => {
    if (!j || !Array.isArray(j.models)) return;
    for (const m of j.models) if (m && typeof m.id === 'string') NAMES[m.id] = { name: String(m.name || m.id), description: String(m.description || ''), more: !!m.more };
    relabel();
    if (pop) draw();
  }).catch(() => {});
})();
`;
}

export interface PageScripts { i18n?: boolean; shim?: boolean; picker?: boolean }

/** The page with the scripts first in <head>: the language script, the shim, then the picker (deferred). */
export function withScripts(html: string, s: PageScripts): string {
  const tag = (s.i18n ? `<script src="${I18N_PATH}"></script>` : '') + (s.shim ? `<script src="${SHIM_PATH}"></script>` : '') +
    (s.picker ? `<script src="${PICKER_PATH}" defer></script>` : '');
  const m = /<head[^>]*>/i.exec(html);
  return m ? html.slice(0, m.index + m[0].length) + tag + html.slice(m.index + m[0].length) : tag + html;
}

// not passed on: hop-by-hop headers, and the browser's origin / referer (they name this local server, not the host)
const DROP = new Set(['connection', 'keep-alive', 'proxy-connection', 'transfer-encoding', 'upgrade', 'te', 'trailer',
  'host', 'origin', 'referer']);

export function passHeaders(h: http.IncomingHttpHeaders): http.OutgoingHttpHeaders {
  const out: http.OutgoingHttpHeaders = {};
  for (const [k, v] of Object.entries(h)) if (v !== undefined && !DROP.has(k.toLowerCase())) out[k] = v;
  return out;
}

/** A JSON body. A page of another origin cannot send one without a CORS preflight, and neither this server nor
 * the console grants one. */
function isJson(req: http.IncomingMessage): boolean {
  return /^application\/json\s*(;|$)/i.test(String(req.headers['content-type'] ?? ''));
}

const DIALOG_KINDS: DialogKind[] = ['confirm', 'prompt', 'alert'];

/** The page's language: the script (i18n.ts) with the language now picked, and the 中/EN button's pick. */
export interface PageLang {
  script: () => string | undefined;
  setLang: (l: Lang) => void;
}

export interface BoardOptions {
  /** Bundled static assets. Requests to the host are for data only. */
  consoleDir?: string;
  timeoutMs?: number;
  /** The picker's names and descriptions (models.ts); the picker is added only when this is given. Undefined
   * from it while this machine's list is not known: the menu shows the model ids. */
  menu?: () => ModelMenu | undefined;
  /** The dialog shim (default on; this machine's console draws its own dialogs). */
  shim?: boolean;
  lang?: PageLang;
  /** The port to listen on when it is free (the page's own storage, as drafts, belongs to its address). */
  port?: number;
}

interface Answer { status: number; headers: http.IncomingHttpHeaders; body: Buffer }

export class SharedBoardServer {
  private server?: http.Server;
  private visible = true;
  private reads = new Set<http.ClientRequest>();
  port = 0;

  /** `target`: the host's address; `onDialog`: asks the user a question of the page's (confirm / prompt / alert). */
  constructor(readonly target: string, readonly onDialog: DialogHandler, readonly opts: BoardOptions = {}) {}

  async start(): Promise<number> {
    if (this.server) return this.port;
    const want = this.opts.port;
    let s: http.Server | undefined;
    if (want && want > 0 && want < 65536) s = await this.listen(want).catch(() => undefined);
    s ??= await this.listen(0);
    this.server = s;
    this.port = (s.address() as { port: number }).port;
    return this.port;
  }

  private listen(port: number): Promise<http.Server> {
    const s = http.createServer((req, res) => this.handle(req, res));
    return new Promise((resolve, reject) => {
      s.once('error', reject);
      s.listen(port, '127.0.0.1', () => resolve(s));
    });
  }

  /** The page's address here: the board's family, and the token in the #fragment (never sent). */
  pageUrl(board: Joined): string {
    const q = board.family ? `?family=${encodeURIComponent(board.family)}` : '';
    return `http://127.0.0.1:${this.port}/${q}#token=${encodeURIComponent(board.token)}`;
  }

  setVisible(visible: boolean) {
    this.visible = visible;
    if (!visible) {
      for (const req of this.reads) req.destroy(new Error('board hidden'));
      this.reads.clear();
    }
  }

  private trackRead(req: http.ClientRequest) {
    this.reads.add(req);
    req.once('close', () => this.reads.delete(req));
  }

  close() {
    this.setVisible(false);
    this.server?.close();
    this.server = undefined;
  }

  private handle(req: http.IncomingMessage, res: http.ServerResponse) {
    // DNS-rebinding guard, as the console's own: only requests addressed to this server
    const host = (req.headers.host ?? '').toLowerCase();
    if (host !== `127.0.0.1:${this.port}` && host !== `localhost:${this.port}`) return this.reply(res, 403, 'forbidden');
    const p = new URL(req.url ?? '/', 'http://local').pathname;
    const get = req.method === 'GET';
    if (get && this.opts.consoleDir && ['/', '/index.html', '/app.js', '/app.css', '/idiomorph.js'].includes(p)) {
      return this.bundledPage(p, res);
    }
    if (get && !this.visible && p.startsWith('/api/')) return this.reply(res, 409, 'board hidden');
    if (p === SHIM_PATH && get) return this.reply(res, 200, SHIM, 'text/javascript; charset=utf-8');
    if (p === PICKER_PATH && get) return this.reply(res, 200, pickerScript(), 'text/javascript; charset=utf-8');
    if (p === I18N_PATH && get) {
      const js = this.opts.lang?.script();
      return js ? this.reply(res, 200, js, 'text/javascript; charset=utf-8') : this.reply(res, 404, 'no language script');
    }
    if (p === LANG_PATH && req.method === 'POST') return isJson(req) ? void this.setLang(req, res) : this.reply(res, 415, 'JSON only');
    if (p === MODELS_PATH && get) {
      const m = this.opts.menu?.();
      return m ? this.reply(res, 200, JSON.stringify(m), 'application/json; charset=utf-8') : this.reply(res, 404, 'no model list');
    }
    if (p === DIALOG_PATH && req.method === 'POST') return isJson(req) ? this.dialog(req, res) : this.reply(res, 415, 'JSON only');
    if ((p === '/' || p === '/index.html') && get) return void this.page(req, res);
    if (p === '/api/summary' && get) return void this.summary(req, res);
    return this.forward(req, res);
  }

  private bundledPage(p: string, res: http.ServerResponse) {
    const file = p === '/' ? 'index.html' : p.slice(1);
    try {
      const raw = fs.readFileSync(path.join(this.opts.consoleDir!, file), 'utf8');
      if (file === 'index.html') {
        const html = withScripts(raw, { i18n: !!this.opts.lang, shim: this.opts.shim !== false, picker: !!this.opts.menu });
        return this.reply(res, 200, html, 'text/html; charset=utf-8');
      }
      return this.reply(res, 200, raw, file.endsWith('.css') ? 'text/css; charset=utf-8' : 'text/javascript; charset=utf-8');
    } catch {
      // Don't fall back to a host page with unknown timers.
      return this.reply(res, 503, 'Local console assets unavailable. Reinstall the extension.');
    }
  }

  private reply(res: http.ServerResponse, code: number, body: string | Buffer, type = 'text/plain; charset=utf-8') {
    res.writeHead(code, { 'Content-Type': type, 'Cache-Control': 'no-store' });
    res.end(body);
  }

  private fail(res: http.ServerResponse, msg: string) {
    if (res.headersSent) return void res.destroy();
    this.reply(res, 502, JSON.stringify({ error: `cannot reach ${new URL(this.target).origin}: ${msg}` }), 'application/json; charset=utf-8');
  }

  private dialog(req: http.IncomingMessage, res: http.ServerResponse) {
    let raw = '';
    req.setEncoding('utf-8');
    req.on('data', (d: string) => {
      raw += d;
      if (raw.length > 65536) req.destroy();
    });
    req.on('end', async () => {
      let ans: DialogAnswer = { ok: false };
      try {
        const d = JSON.parse(raw);
        if (DIALOG_KINDS.includes(d?.kind)) {
          ans = await this.onDialog({ kind: d.kind, message: String(d.message ?? ''),
            value: d.kind === 'prompt' ? String(d.value ?? '') : undefined });
        }
      } catch {
        ans = { ok: false };
      }
      this.reply(res, 200, JSON.stringify(ans), 'application/json; charset=utf-8');
    });
  }

  private async setLang(req: http.IncomingMessage, res: http.ServerResponse) {
    try {
      const l = JSON.parse((await this.readBody(req, 4096)).toString('utf-8'))?.lang;
      if (!isLang(l) || !this.opts.lang) return this.reply(res, 400, 'no such language');
      this.opts.lang.setLang(l);
      this.reply(res, 200, JSON.stringify({ lang: l }), 'application/json; charset=utf-8');
    } catch {
      this.reply(res, 400, 'bad request');
    }
  }

  private readBody(req: http.IncomingMessage, max: number): Promise<Buffer> {
    return new Promise((resolve, reject) => {
      const chunks: Buffer[] = [];
      let n = 0;
      req.on('data', (c: Buffer) => {
        n += c.length;
        if (n > max) {
          req.destroy();
          reject(new Error('body too large'));
        } else chunks.push(c);
      });
      req.on('end', () => resolve(Buffer.concat(chunks)));
      req.on('error', reject);
    });
  }

  private headersFor(req: http.IncomingMessage, identity: boolean): http.OutgoingHttpHeaders {
    const h: http.OutgoingHttpHeaders = { ...passHeaders(req.headers), host: new URL(this.target).host };
    if (identity) h['accept-encoding'] = 'identity';   // a body edited here: not compressed
    return h;
  }

  /** One request to the host, its answer read whole. */
  private ask(method: string, url: string, headers: http.OutgoingHttpHeaders, limit = Infinity,
              downstream?: http.ServerResponse): Promise<Answer> {
    const t = new URL(this.target);
    const mod = t.protocol === 'https:' ? https : http;
    return new Promise((resolve, reject) => {
      const up = mod.request({ protocol: t.protocol, hostname: t.hostname, port: t.port || undefined, method, path: url,
        headers, timeout: this.opts.timeoutMs ?? 60000 }, (r) => {
        const chunks: Buffer[] = [];
        let size = 0;
        r.on('data', (c: Buffer) => {
          size += c.length;
          if (size > limit) {
            const e = new Error('summary response too large');
            reject(e);
            r.destroy(e);
          } else chunks.push(c);
        });
        r.on('error', reject);
        r.on('end', () => resolve({ status: r.statusCode ?? 502, headers: r.headers, body: Buffer.concat(chunks) }));
      });
      if (method === 'GET') {
        this.trackRead(up);
        downstream?.once('close', () => { if (!downstream.writableEnded) up.destroy(new Error('page closed')); });
      }
      up.on('timeout', () => up.destroy(new Error('no answer in time')));
      up.on('error', reject);
      up.end();
    });
  }

  private send(res: http.ServerResponse, a: Answer, body = a.body, extra: http.OutgoingHttpHeaders = {}) {
    const out = passHeaders(a.headers);
    delete out['content-length'];
    if (body !== a.body) delete out['content-encoding'];   // a body made here is plain
    res.writeHead(a.status, { ...out, ...(a.status === 304 ? {} : { 'content-length': body.length }), ...extra });
    res.end(a.status === 304 ? undefined : body);
  }

  /** A body sent compressed although plain was asked for: passed on as it is, not edited. */
  private static packed(a: Answer): boolean {
    const enc = String(a.headers['content-encoding'] ?? 'identity').toLowerCase();
    return enc !== 'identity' && enc !== '';
  }

  /** The page itself, with the scripts. */
  private async page(req: http.IncomingMessage, res: http.ServerResponse) {
    try {
      const a = await this.ask('GET', req.url ?? '/', this.headersFor(req, true));
      const html = /text\/html/i.test(String(a.headers['content-type'] ?? ''));
      if (a.status !== 200 || !html || SharedBoardServer.packed(a)) return this.send(res, a);
      const h = { ...a.headers };
      delete h.etag;
      const scripts = { i18n: !!this.opts.lang, shim: this.opts.shim !== false, picker: !!this.opts.menu };
      this.send(res, { ...a, headers: h }, Buffer.from(withScripts(a.body.toString('utf-8'), scripts), 'utf-8'), { 'cache-control': 'no-store' });
    } catch (e) {
      this.fail(res, String((e as Error)?.message ?? e));
    }
  }

  /** GET /api/summary, cut down to {needs_you, power}. An error status, a redirect, an answer over 4 KiB or one
   * that is not a summary is a 502 here, and never turns into a full /api/state request. */
  private async summary(req: http.IncomingMessage, res: http.ServerResponse) {
    let a: Answer;
    try {
      a = await this.ask('GET', req.url ?? '/api/summary', this.headersFor(req, true), 4096, res);
    } catch {
      return this.reply(res, 502, 'summary unavailable');
    }
    let s: any;
    try {
      s = a.status === 200 && !SharedBoardServer.packed(a) ? JSON.parse(a.body.toString('utf-8')) : undefined;
    } catch {
      s = undefined;
    }
    const { needs_you, power } = s ?? {};
    if (!Number.isSafeInteger(needs_you) || needs_you < 0 ||
        ![null, 'running', 'paused', 'terminated', 'never_ticked'].includes(power)) {
      return this.reply(res, 502, 'summary unavailable');
    }
    this.reply(res, 200, JSON.stringify({ needs_you, power }), 'application/json; charset=utf-8');
  }

  /** Anything else: passed on as it comes. */
  private forward(req: http.IncomingMessage, res: http.ServerResponse) {
    const t = new URL(this.target);
    const mod = t.protocol === 'https:' ? https : http;
    const up = mod.request({
      protocol: t.protocol, hostname: t.hostname, port: t.port || undefined, method: req.method, path: req.url,
      headers: this.headersFor(req, false), timeout: this.opts.timeoutMs ?? 60000,
    }, (r) => {
      res.writeHead(r.statusCode ?? 502, passHeaders(r.headers));
      r.pipe(res);
    });
    if (req.method === 'GET') {
      this.trackRead(up);
      res.once('close', () => { if (!res.writableEnded) up.destroy(); });
    }
    up.on('timeout', () => up.destroy(new Error('no answer in time')));
    up.on('error', (e) => this.fail(res, e.message));
    req.pipe(up);
  }
}
