// Console page text (src/brickyard/ui/static/app.js and index.html) that i18n/zh-cn.json does not translate and
// i18n/skip.json does not list as "stays English".
//   npm run i18n:missing                 print the counts and the missing entries
//   npm run i18n:missing -- --skip-all   add everything missing now to i18n/skip.json
// text  = a whole text node or attribute value; tpl = a pattern with {0} {1}... for each ${...};
// lower = one-word or lowercase pieces between tags, badge texts, label-map values (often keys or classes).
// Needs the dev dependencies (npm ci) for the TypeScript parser. Always exits 0: it is a worklist, not a test.
const fs = require('fs');
const path = require('path');
const ts = require('typescript');

const EXT = path.resolve(__dirname, '..');
const ROOT = path.resolve(EXT, '..');
const STATIC = path.join(ROOT, 'src', 'brickyard', 'ui', 'static');
const DICT = path.join(EXT, 'i18n', 'zh-cn.json');
const SKIP = path.join(EXT, 'i18n', 'skip.json');

const norm = (s) => s.replace(/\s+/g, ' ').trim();
const renumber = (p) => { let i = 0; return p.replace(/\{\d+\}/g, () => `{${i++}}`); };
const WORDY = /[A-Za-z]{2,}/;
const visible = (s) => {
  const t = s.trim();
  if (!t || !WORDY.test(t.replace(/\{\d+\}/g, ''))) return false;
  if (/^(\/|https?:|data:|#|\.|\[)/.test(t) || /=>|function\b|\bconst\b|\breturn\b|===|!==|&&|\|\|/.test(t)) return false;
  if (/^[\w.#:\[\]="'>~*+^$-]+$/.test(t) && !/^[A-Z]/.test(t)) return false;   // selectors, ids, keys, classes
  if (/^[a-z]+(-[a-z0-9]+)+$/.test(t) || /^[a-z_]+$/.test(t) && t.length < 25 && !/^(done|unread|plan|claimed|queued|running|stopped|idle|paused|cancelled|failed|merged|waiting)$/.test(t)) return false;
  return true;
};

const appSrc = fs.readFileSync(path.join(STATIC, 'app.js'), 'utf-8');
const src = ts.createSourceFile('app.js', appSrc, ts.ScriptTarget.Latest, true, ts.ScriptKind.JS);

// whole texts and templates
const text = new Set();
const tpl = new Set();
function harvest(s) {
  const add = (p) => {
    p = norm(p.replace(/&amp;/g, '&').replace(/&lt;/g, '<').replace(/&gt;/g, '>').replace(/&quot;/g, '"').replace(/&#39;/g, "'"));
    if (!visible(p)) return;
    if (/\{\d+\}/.test(p)) {
      if (p.replace(/\{\d+\}/g, '').trim()) tpl.add(renumber(p));
    } else text.add(p);
  };
  for (const m of s.matchAll(/\b(?:title|placeholder|aria-label|data-tip)="([^"]*)"/g)) add(m[1]);
  for (const part of s.replace(/<[^>]*>/g, '\u0000').split('\u0000')) add(part);
}
(function walk(n) {
  if (ts.isStringLiteral(n) || ts.isNoSubstitutionTemplateLiteral(n)) {
    const p = n.parent;   // a css selector argument or a property key is not text
    const sel = p && ts.isCallExpression(p) && /querySelector|matches|closest|\$\$?$/.test(p.expression.getText(src).split('.').pop());
    if (!sel && !(p && ts.isPropertyAssignment(p) && p.name === n)) harvest(n.text);
  } else if (ts.isTemplateExpression(n)) {
    let s = n.head.text;
    n.templateSpans.forEach((sp, i) => { s += `{${i}}` + sp.literal.text; });
    harvest(s);
  }
  ts.forEachChild(n, walk);
})(src);
const page = fs.readFileSync(path.join(STATIC, 'index.html'), 'utf-8').split(/<body[^>]*>/)[1].replace(/<script[\s\S]*?<\/script>/g, '');
harvest(page);

// lowercase pieces the filter above drops
const lower = new Set();
const addLower = (p) => {
  p = norm(p).replace(/^[·:,;()\-–—\s]+|[·:,;()\-–—\s]+$/g, '').trim();
  if (/^[a-z][a-z /'.\-]*[a-z]$/.test(p) && p.length <= 40) lower.add(p);
};
(function walk(n) {
  let s = null;
  if (ts.isStringLiteral(n) || ts.isNoSubstitutionTemplateLiteral(n)) s = n.text;
  else if (ts.isTemplateExpression(n)) {
    s = n.head.text;
    n.templateSpans.forEach((sp) => { s += '\u0000' + sp.literal.text; });
  }
  if (s !== null) {
    if (/<\w/.test(s) || /^\s*[a-z]/.test(s) && /\u0000/.test(s)) {
      for (const part of s.replace(/<[^>]*>/g, '\u0000').split('\u0000')) addLower(part);
    }
    const p = n.parent;
    if (p && ts.isCallExpression(p) && /^(badge|subBadge|memberBadge)$/.test(p.expression.getText(src)) && p.arguments[0] === n) addLower(s);
    if (p && ts.isPropertyAssignment(p) && p.initializer === n) addLower(s);
    if (p && ts.isConditionalExpression(p) && (p.whenTrue === n || p.whenFalse === n)) addLower(s);
  }
  ts.forEachChild(n, walk);
})(src);

// what is missing
const dict = JSON.parse(fs.readFileSync(DICT, 'utf-8'));
const haveText = new Set(Object.keys(dict.text).map(norm));
const haveTpl = new Set(dict.tpl.map(([s]) => norm(s)));
const skip = fs.existsSync(SKIP) ? JSON.parse(fs.readFileSync(SKIP, 'utf-8')) : { text: [], tpl: [], lower: [] };
const skipped = (k) => new Set((skip[k] || []).map(norm));
const sk = { text: skipped('text'), tpl: skipped('tpl'), lower: skipped('lower') };
const missing = {
  text: [...text].filter((t) => !haveText.has(t) && !sk.text.has(t)).sort(),
  tpl: [...tpl].filter((t) => !haveTpl.has(t) && !sk.tpl.has(t)).sort(),
  lower: [...lower].filter((t) => !haveText.has(t) && !text.has(t) && !sk.lower.has(t)).sort(),
};
const n = missing.text.length + missing.tpl.length + missing.lower.length;

if (process.argv.includes('--skip-all')) {
  for (const k of ['text', 'tpl', 'lower']) skip[k] = [...new Set([...(skip[k] || []), ...missing[k]])].sort();
  fs.writeFileSync(SKIP, JSON.stringify(skip, null, 1) + '\n');
  console.log(`${n} added to ${path.relative(EXT, SKIP)}`);
} else {
  console.log(JSON.stringify(missing, null, 1));
  console.log(`missing: ${n} (text ${missing.text.length}, tpl ${missing.tpl.length}, lower ${missing.lower.length})`);
}
