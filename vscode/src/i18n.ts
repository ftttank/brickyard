// The console page in Chinese (no vscode import; tested under node). The page is the console's own (this machine's,
// or the host's of a shared board), so it is translated where it is drawn: a script added to it (shared.ts) turns
// each text and tooltip it knows into Chinese as the page draws them, and turns them back on the switch to English.
// The page's own code still reads its English (textContent). Unknown texts stay English; card titles, task text,
// messages, code and tables are left as they are. A button in the page's header switches the language.
import * as fs from 'fs';

export type Lang = 'en' | 'zh';

/** text: whole texts; tpl: [English with {0} {1}..., Chinese with the same placeholders]; rules: [a regular
 * expression on a whole text, its replacement] (a time the page writes, as "in 5m"). */
export interface Dict {
  text: Record<string, string>;
  tpl: [string, string][];
  rules?: [string, string][];
}

export function isLang(v: unknown): v is Lang {
  return v === 'en' || v === 'zh';
}

/** The dictionary file (i18n/zh-cn.json): entries of the wrong shape are left out. */
export function readDict(file: string): Dict {
  const j = JSON.parse(fs.readFileSync(file, 'utf-8'));
  const text: Record<string, string> = {};
  for (const [k, v] of Object.entries(j?.text ?? {})) if (typeof v === 'string' && v && k.trim()) text[k] = v;
  const tpl: [string, string][] = [];
  for (const e of Array.isArray(j?.tpl) ? j.tpl : []) {
    if (Array.isArray(e) && typeof e[0] === 'string' && typeof e[1] === 'string' && e[1]) tpl.push([e[0], e[1]]);
  }
  const rules: [string, string][] = [];
  for (const e of Array.isArray(j?.rules) ? j.rules : []) {
    if (!Array.isArray(e) || typeof e[0] !== 'string' || typeof e[1] !== 'string') continue;
    try {
      new RegExp(e[0]);
      rules.push([e[0], e[1]]);
    } catch {
      /* not a regular expression: left out */
    }
  }
  return { text, tpl, rules };
}

/** tr(s): `s` in Chinese, or undefined when the dictionary has no entry for it. A template's {n} may stand for an
 * element of the page, so it may match nothing (the text node beside the element); the parts it matched are
 * translated in turn. A {n} at either end that matched nothing is the element beside this text: the Chinese on
 * its far side is left out (it cannot be put there). A template of one lowercase word and its {n} is used
 * only as "{0} word" (a word first would match any text that starts with it). The text's leading and trailing whitespace
 * is kept. Self-contained: the page gets its source. */
export function translator(dict: Dict): (s: string) => string | undefined {
  const norm = (s: string) => s.replace(/\s+/g, ' ').trim();
  const reEsc = (s: string) => s.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
  const word = /[A-Za-z0-9]/;
  const text = new Map<string, string>();
  for (const k of Object.keys(dict.text)) text.set(norm(k), dict.text[k]);
  const rules = (dict.rules ?? []).map(([re, dst]) => [new RegExp(re), dst] as [RegExp, string]);
  const tpls: { re: RegExp; order: number[]; dst: string; lit: number; head: boolean; tail: boolean }[] = [];
  for (const [src0, dst] of dict.tpl) {
    const src = norm(src0);
    if (src === norm(dst)) continue;
    const parts = src.split(/\{(\d+)\}/);
    let re = '';
    let lit = 0;
    const order: number[] = [];
    for (let i = 0; i < parts.length; i++) {
      const p = parts[i];
      if (i % 2) {
        re += '([\\s\\S]*?)';
        order.push(Number(p));
        continue;
      }
      const body = p.trim();
      if (!body) {
        if (p) re += '\\s*';
        continue;
      }
      lit += body.replace(/\s/g, '').length;
      // beside a {n}: any spacing, and no letter of a longer word on that side
      const before = i > 0 ? '\\s*' + (word.test(body[0]) ? '(?<![A-Za-z0-9])' : '') : '';
      const after = i < parts.length - 1 ? (word.test(body[body.length - 1]) ? '(?![A-Za-z0-9])' : '') + '\\s*' : '';
      re += before + reEsc(body).replace(/ +/g, '\\s+') + after;
    }
    const bare = src.replace(/\{\d+\}/g, ' ').trim();
    if (lit < 2 || (/^[a-z]+$/.test(bare) && !/^\{\d+\} [a-z]+$/.test(src))) continue;
    tpls.push({ re: new RegExp('^' + re + '$'), order, dst, lit, head: parts[0] === '', tail: parts[parts.length - 1] === '' });
  }
  tpls.sort((a, b) => b.lit - a.lit);
  const memo = new Map<string, string | null>();
  const core = (s: string, depth: number): string | undefined => {
    const k = norm(s);
    if (!k || !/[A-Za-z]{2}/.test(k)) return undefined;
    const hit = text.get(k);
    if (hit !== undefined) return hit;
    for (const [re, dst] of rules) if (re.test(k)) return k.replace(re, dst);
    if (depth > 2) return undefined;
    const seen = memo.get(k);
    if (seen !== undefined) return seen === null ? undefined : seen;
    let out: string | undefined;
    for (const t of tpls) {
      const m = t.re.exec(k);
      if (!m) continue;
      const vals: string[] = [];
      t.order.forEach((n, i) => {
        const g = (m[i + 1] ?? '').trim();
        vals[n] = g ? core(g, depth + 1) ?? g : '';
      });
      let dst = t.dst;
      const first = t.order[0], last = t.order[t.order.length - 1];
      if (t.head && !vals[first] && dst.includes(`{${first}}`)) dst = dst.slice(dst.indexOf(`{${first}}`));
      if (t.tail && !vals[last] && dst.includes(`{${last}}`)) dst = dst.slice(0, dst.lastIndexOf(`{${last}}`) + `{${last}}`.length);
      out = dst.replace(/\{(\d+)\}/g, (_, n) => vals[Number(n)] ?? '').replace(/ {2,}/g, ' ').trim();
      break;
    }
    if (memo.size > 5000) memo.clear();
    memo.set(k, out === undefined ? null : out);
    return out;
  };
  return (s: string) => {
    const m = /^(\s*)([\s\S]*?)(\s*)$/.exec(s);
    if (!m) return undefined;
    const r = core(m[2], 0);
    return r === undefined ? undefined : m[1] + r + m[3];
  };
}

// The page side. Its source goes into the page as it is (no imports; the DOM names are the page's).
declare const window: any, document: any, Node: any, NodeFilter: any, MutationObserver: any, CustomEvent: any;
declare const fetch: any, parent: any;

/** Where the page tells the extension the language picked with its button. */
export const LANG_PATH = '/__brickyard/lang';

// user content and code (never translated): card titles, message and task bodies, tables, steps, answer labels;
// a form field keeps its text too (its tooltip and placeholder are translated)
const SKIP_ALL = 'script,style,pre,code,[contenteditable=""],[contenteditable="true"],.title,.body,.text,.mdt,.reftitle,' +
  '.st-text,.olabel,.byp-pop,.byp-chip,.byi-lang,[data-no-i18n]';
const SKIP_TEXT = SKIP_ALL + ',textarea,input';

const BUTTON_CSS = '.byi-lang{white-space:nowrap;letter-spacing:.02em}.byi-lang span{opacity:.5}.byi-lang span.on{opacity:1;font-weight:700}' +
  '.byi-lang.byi-float{position:fixed;top:6px;right:8px;z-index:9999}';

function overlay(tr: (s: string) => string | undefined, first: Lang, langPath: string, skip: string, skipAll: string, css: string) {
  if (window.__byLang) return;
  const ATTRS = ['title', 'placeholder', 'aria-label'];
  const LETTERS = /[A-Za-z]{2}/;
  const texts = new WeakMap();   // text node -> {en, zh}
  const attrs = new WeakMap();   // element -> {attribute: {en, zh}}
  let lang: Lang = first;
  let on = false;
  const skipped = (el: any) => !!(el && el.closest && el.closest(skip));
  function text(n: any, checked: boolean) {
    const o = texts.get(n), v = n.data;
    if (o && v === o.zh) return;
    if (o) texts.delete(n);
    if (!LETTERS.test(v) || (!checked && skipped(n.parentElement))) return;
    const t = tr(v);
    if (t === undefined || t === v) return;
    texts.set(n, { en: v, zh: t });
    n.data = t;
  }
  function attr(el: any, a: string) {
    const v = el.getAttribute(a), m = attrs.get(el), o = m && m[a];
    if (v === null || (o && v === o.zh)) return;
    if (o) delete m[a];
    if (!LETTERS.test(v)) return;
    const t = tr(v);
    if (t === undefined || t === v) return;
    const mm = m || {};
    mm[a] = { en: v, zh: t };
    if (!m) attrs.set(el, mm);
    el.setAttribute(a, t);
  }
  const attrsOf = (el: any) => { for (const a of ATTRS) if (el.hasAttribute(a)) attr(el, a); };
  const walker = (root: any) => document.createTreeWalker(root, NodeFilter.SHOW_ELEMENT | NodeFilter.SHOW_TEXT,
    { acceptNode: (n: any) => {
      if (n.nodeType !== 1 || !n.matches(skip)) return NodeFilter.FILTER_ACCEPT;
      if (!n.matches(skipAll)) attrsOf(n);   // a form field
      return NodeFilter.FILTER_REJECT;
    } });
  function tree(root: any) {
    if (root.nodeType === 3) return text(root, false);
    if (root.nodeType !== 1 || root.closest(skipAll)) return;
    attrsOf(root);
    if (root.matches(skip)) return;
    const w = walker(root);
    for (let n = w.nextNode(); n; n = w.nextNode()) {
      if (n.nodeType === 3) text(n, true);
      else attrsOf(n);
    }
  }
  function restore() {
    const w = document.createTreeWalker(document.documentElement, NodeFilter.SHOW_ELEMENT | NodeFilter.SHOW_TEXT);
    for (let n = w.nextNode(); n; n = w.nextNode()) {
      if (n.nodeType === 3) {
        const o = texts.get(n);
        if (o && n.data === o.zh) n.data = o.en;
        texts.delete(n);
      } else {
        const m = attrs.get(n);
        if (!m) continue;
        for (const a of Object.keys(m)) if (n.getAttribute(a) === m[a].zh) n.setAttribute(a, m[a].en);
        attrs.delete(n);
      }
    }
  }
  new MutationObserver((list: any[]) => {
    if (!on) return;
    for (const r of list) {
      if (r.type === 'characterData') text(r.target, false);
      else if (r.type === 'attributes') { if (!r.target.closest(skipAll)) attr(r.target, r.attributeName); }
      else for (const n of r.addedNodes) if (n.isConnected) tree(n);
    }
  }).observe(document.documentElement, { subtree: true, childList: true, characterData: true, attributes: true, attributeFilter: ATTRS });
  // the page's code reads the English it wrote (a time it compares, a summary it looks into)
  const TC: any = Object.getOwnPropertyDescriptor(Node.prototype, 'textContent');
  Object.defineProperty(Node.prototype, 'textContent', {
    configurable: true,
    enumerable: TC.enumerable,
    get() {
      const k = this.nodeType;
      if (!on || (k !== 1 && k !== 3 && k !== 11)) return TC.get.call(this);
      const en = (n: any) => { const o = texts.get(n); return o && n.data === o.zh ? o.en : n.data; };
      if (k === 3) return en(this);
      let s = '';
      const w = document.createTreeWalker(this, NodeFilter.SHOW_TEXT);
      for (let n = w.nextNode(); n; n = w.nextNode()) s += en(n);
      return s;
    },
    set(v: any) { TC.set.call(this, v); },
  });
  // a dialog's message (shared.ts's shim asks VS Code with it): whole, else line by line
  window.__byTr = (s: string) => {
    if (!on || !s) return s;
    const lines = String(s).split('\n');
    if (lines.length > 1) {
      const each = lines.map((x) => tr(x) ?? x);
      if (each.some((x, i) => x !== lines[i])) return each.join('\n');
    }
    return tr(s) ?? s;
  };
  function button() {
    if (!document.body) return;
    let b = document.getElementById('byi-lang');
    if (!b) {
      const st = document.createElement('style');
      st.textContent = css;
      document.head.appendChild(st);
      b = document.createElement('button');
      b.id = 'byi-lang';
      b.type = 'button';
      b.className = 'ghost byi-lang';
      b.addEventListener('click', () => set(lang === 'zh' ? 'en' : 'zh', true));
      const box = document.querySelector('.hbtns');
      if (box) box.insertBefore(b, document.getElementById('btn-settings') || box.firstChild);
      else {
        b.classList.add('byi-float');
        document.body.appendChild(b);
      }
    }
    b.innerHTML = '<span' + (lang === 'zh' ? ' class="on"' : '') + '>中</span>/<span' + (lang === 'en' ? ' class="on"' : '') + '>EN</span>';
    b.title = lang === 'zh' ? '界面语言：中文（点击切换为英文）' : 'Page language: English (click for Chinese)';
    b.setAttribute('aria-label', b.title);
  }
  function set(l: Lang, save: boolean) {
    if (l !== 'en' && l !== 'zh') return;
    lang = l;
    window.__byLang = l;
    document.documentElement.lang = l === 'zh' ? 'zh-CN' : 'en';
    if (l === 'zh' && !on) {
      on = true;
      tree(document.documentElement);
    } else if (l === 'en' && on) {
      on = false;
      restore();
    }
    button();
    window.dispatchEvent(new CustomEvent('brickyard:lang', { detail: l }));
    if (save) {
      fetch(langPath, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ lang: l }) })
        .catch(() => undefined);
    }
  }
  // the other Brickyard tab switched: the extension tells this one (page.ts passes it on)
  window.addEventListener('message', (e: any) => {
    const d = e.data;
    if (e.source === parent && d && d.type === 'brickyard.lang') set(d.lang, false);
  });
  window.__byLang = first;
  if (first === 'zh') {
    on = true;
    document.documentElement.lang = 'zh-CN';
  }
  const ready = () => { if (on) tree(document.documentElement); button(); };
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', ready);
  else ready();
}

/** The script added first to the page's <head>: the dictionary, the translator and the page side. */
export function i18nScript(dict: Dict, lang: Lang): string {
  return `(${overlay.toString()})((${translator.toString()})(${JSON.stringify(dict)}), ${JSON.stringify(lang)}, ` +
    `${JSON.stringify(LANG_PATH)}, ${JSON.stringify(SKIP_TEXT)}, ${JSON.stringify(SKIP_ALL)}, ${JSON.stringify(BUTTON_CSS)});\n`;
}
