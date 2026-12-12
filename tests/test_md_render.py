"""Console markdown rendering (board R198): app.js md() turns pipe tables into HTML tables, escapes everything else.
Runs the real app.js functions under node; skipped when node is not installed."""
import json
import os
import re
import shutil
import subprocess
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
APP = os.path.join(os.path.dirname(HERE), 'src', 'brickyard', 'ui', 'static', 'app.js')

RUNNER = r"""
const fs = require('fs');
const src = fs.readFileSync(process.argv[1], 'utf8');
const a = src.indexOf('function esc('), b = src.indexOf('function age(');
eval(src.slice(a, b) + ';global.md=md;global.resMd=resMd;global.resFields=resFields;global.resAny=resAny;global.byMember=byMember;');
const inputs = JSON.parse(fs.readFileSync(0, 'utf8'));
const fn = global[process.argv[2] || 'md'];
process.stdout.write(JSON.stringify(inputs.map(s => Array.isArray(s) ? fn(...s) : fn(s))));
"""


def render(*texts, fn='md'):
    r = subprocess.run(['node', '-e', RUNNER, APP, fn], input=json.dumps(list(texts)), stdout=subprocess.PIPE,
                       stderr=subprocess.PIPE, text=True, encoding='utf-8')
    if r.returncode:
        raise AssertionError(r.stderr)
    return json.loads(r.stdout)


@unittest.skipUnless(shutil.which('node'), 'node not installed')
class MdRenderTests(unittest.TestCase):
    def test_by_member(self):
        # R8649: a member's card says who sent it (task: trigger.member; /api/card row: member); others unchanged
        task, row, plain, owner, bad = render({'trigger': {'how': 'enter', 'member': 'alice'}}, {'member': 'alice'},
                                              {'trigger': {'how': 'click'}}, {}, {'member': '<b>'}, fn='byMember')
        self.assertIn('>by alice</span>', task)
        self.assertEqual(task, row)
        self.assertEqual((plain, owner), ('', ''))
        self.assertIn('by &lt;b&gt;', bad)

    def test_table_quoted_and_plain(self):
        (h,) = render('intro\n\n> | 会话 | 调用数 |\n> |---|---|\n> | 旧 | 371 |\n> | **新** | `108` |\n> \n> - after\n\n'
                      '| a | b \\| c |\n|:--|--:|\n| <x> | 2 |\nend')
        self.assertIn('<div class="mdt quoted"><table><thead><tr><th>会话</th><th>调用数</th></tr></thead>', h)
        self.assertIn('<td><b>新</b></td><td><code>108</code></td>', h)
        self.assertIn('<th>b | c</th>', h)                 # escaped pipe stays in the cell
        self.assertIn('<td>&lt;x&gt;</td>', h)             # cell text is escaped
        self.assertIn('> - after', h.replace('&gt;', '>'))   # non-table quoted lines stay as text
        self.assertTrue(h.startswith('intro'))
        self.assertTrue(h.endswith('end'))

    def test_no_table_without_separator_and_escaping(self):
        (h,) = render('a <b>x</b> **bold** `c`\n| not | table |\nend')
        self.assertNotIn('<table>', h)
        self.assertIn('&lt;b&gt;x&lt;/b&gt;', h)
        self.assertIn('<b>bold</b>', h)
        self.assertIn('<code>c</code>', h)

    def test_result_draws_its_fields_in_order(self):
        """R9109-4: a result comes as rounds of fields; the page draws conclusion, explain, basis (fact + from
        table), checklist, changes (with the checklist item the card was posted for above them), recheck,
        knowledge, in that order, each block below the explain folded."""
        item = {'id': 'R9-4', 'what': '按栏显示', 'where': 'app.js', 'why': '一份拆法', 'done': '测试过', 'after': ['R9-1']}
        rnd = {'conclusion': '结论', 'explain': '阐述 R5', 'basis': [{'fact': '事实 R1', 'from': 'a.py:3'}],
               'checklist': [{'id': 'R8524-3', 'what': '加按钮', 'where': '左上角', 'why': '要能申请', 'done': '能弹出',
                              'after': ['R8600-1']}],
               'dropped': [{'id': 'R8524-2', 'why': '已做完'}], 'changes': 'abc123', 'recheck': '下周看',
               'knowledge': 'some-entry', 'item': item}
        short, full = render([[rnd], 'R9', 'k', True], [[rnd], 'R9', 'k'], fn='resFields')
        order = ['结论', 'summary>more<', '阐述', 'summary>basis<', '事实', 'a.py:3', 'summary>checklist (1)<', '加按钮',
                 'dropped: ', 'summary>changes<', 'for checklist item', '按栏显示', 'abc123', 'summary>recheck<', '下周看',
                 'summary>knowledge<', 'some-entry']
        at = [short.find(w) for w in order]
        self.assertTrue(all(i >= 0 for i in at) and at == sorted(at), list(zip(order, at)))
        self.assertIn('<th>fact</th><th>from</th>', short)
        link = '<a class="cardref" href="#{0}" data-card="{0}">{0}</a>'.format
        self.assertIn('<td><code>R8524-3</code></td><td>' + link('R8524') + '</td><td>加按钮</td><td>左上角</td>', short)
        self.assertIn('<code>R8600-1</code>', short)
        self.assertIn('data-k="k-basis"', short)                    # each block keeps its state by key (R8918)
        self.assertNotIn(' open', short)                             # folded by default (R8707)
        self.assertNotIn('summary>more<', full)                      # not short: the explain is shown
        self.assertLess(full.find('结论'), full.find('阐述'))
        self.assertLess(full.find('阐述'), full.find('summary>basis<'))

    def test_result_old_round_and_plain_text(self):
        """R9109-4: an old round (legacy_fields) has one basis fact without a `from`; a round with no checklist,
        changes or knowledge draws no empty block; the page splits no text: a [details] block in plain text
        stays text; a cancelled card (no rounds) shows its reason."""
        old = {'conclusion': '', 'explain': '答', 'basis': [{'fact': '旧依据', 'from': ''}], 'checklist': [],
               'dropped': [], 'changes': '', 'recheck': '', 'knowledge': ''}
        (a,) = render([[old], 'R9'], fn='resFields')
        self.assertTrue(a.startswith('答'))
        self.assertIn('<td>旧依据</td><td></td>', a)
        for b in ('checklist', 'changes', 'recheck', 'knowledge', 'more'):
            self.assertNotIn('summary>' + b, a)
        (p,) = render(['x\n[details]\nbasis: y\n[/details]', 'R9'], fn='resMd')
        self.assertIn('basis: y', p)
        self.assertNotIn('<details', p)
        c, e = render([{'result': '用户取消', 'rounds': []}, 'R9'], [{'rounds': [], 'result': None}, 'R9'], fn='resAny')
        self.assertEqual((c, e), ('用户取消', ''))

    def test_result_earlier_rounds_fold(self):
        """R6617: the rounds a card gave before it came back fold under one line below the latest one."""
        r = lambda c: {'conclusion': c, 'explain': '', 'basis': [], 'checklist': [], 'dropped': [], 'changes': '',
                       'recheck': '', 'knowledge': ''}
        (h,) = render([[r('一'), r('二'), r('三')], 'R9', 'k', True], fn='resFields')
        latest, _, early = h.partition('<details class="researlier" data-k="k-earlier">')
        self.assertEqual(latest, '三')
        self.assertIn('earlier rounds (2)', early)
        self.assertLess(early.find('一'), early.find('二'))

    def test_result_shows_titles_of_named_cards(self):
        """R6841: in a result, a named card's title stands beside its linked id: once per id, not for the result's
        own card, not for an id the board has no card for, not inside code."""
        titles = {'R6694': 'turnaudit 并行计数：单独发出的查找也要数进去，按模型分行', 'R6228': 'drop <the> parallel line',
                  'R6750': '', 'R7': 'seven', 'R8': 'eight'}
        res = 'R6228 删掉后，R6694 确认；R6694 又说 R6750 和 R99999，本卡 R6841。\n`R8 in code`\n' \
              '```\nR7 in a block\n```\n| a | b |\n|---|---|\n| R6228 | **R6694** |'
        (h,) = titled({'titles': titles, 'text': res, 'self': 'R6841'})
        link = '<a class="cardref" href="#{0}" data-card="{0}">{0}</a>'.format
        tip = '<a class="cardref reftitle" href="#{0}" data-card="{0}" title="{1}">「{2}」</a>'.format
        self.assertIn(link('R6228') + tip('R6228', 'drop &lt;the&gt; parallel line', 'drop &lt;the&gt; parallel line')
                      + ' 删掉后', h)                                # escaped; a click on it opens the card too
        self.assertIn(link('R6694') + tip('R6694', titles['R6694'], 'turnaudit 并行计数：单独发出的查…') + ' 确认', h)
        self.assertEqual(h.count('reftitle'), 2)                   # each id once: not again in the text or the table
        self.assertIn(link('R6694') + ' 又说 ' + link('R6750') + ' 和 ' + link('R99999') + '，本卡 '
                      + link('R6841') + '。', h)                    # no card / no title / its own id: as before
        self.assertIn('<code>' + link('R8') + ' in code</code>', h)   # in code: linked as before, no title
        self.assertIn(link('R7') + ' in a block', h)
        # the first mention is in code: the title goes to the first one outside it
        (c,) = titled({'titles': titles, 'text': '`R6228` 和 R6228'})
        self.assertTrue(c.endswith('和 ' + link('R6228') + tip('R6228', 'drop &lt;the&gt; parallel line',
                                                               'drop &lt;the&gt; parallel line')), c)
        # plain md() never has them
        (m,) = render('see R6694')
        self.assertEqual(m, 'see ' + link('R6694'))

    def test_family_qualified_ids(self):
        """R13077 (R13074): `<family>:R12` is a card of that family: linked whole, opened and titled on that board;
        the page's own family written out is a bare id; a prefix that is no family stays text; inside another
        family's card (the drawer, LINK_FAM) a bare id is a card of that family."""
        a = '<a class="cardref" href="#{0}" data-card="{0}">{1}</a>'.format
        tip = '<a class="cardref reftitle" href="#{0}" data-card="{0}" title="{1}">「{1}」</a>'.format
        titles = {'other-family:R6986': '专家卡', 'R6986': '本族卡', 'other-family:R1': '那边的一号'}
        (h, d) = titled({'titles': titles, 'text': '见 other-family:R6986、R6986、brickyard:R5、note:R7', 'self': 'R9'},
                        {'titles': titles, 'text': '见 R1 和 brickyard:R5', 'self': 'other-family:R2',
                         'linkFam': 'other-family'})
        self.assertEqual(h, '见 ' + a('other-family:R6986', 'other-family:R6986') + tip('other-family:R6986', '专家卡')
                         + '、' + a('R6986', 'R6986') + tip('R6986', '本族卡') + '、' + a('R5', 'brickyard:R5')
                         + '、note:' + a('R7', 'R7'))
        self.assertEqual(d, '见 ' + a('other-family:R1', 'R1') + tip('other-family:R1', '那边的一号') + ' 和 '
                         + a('R5', 'brickyard:R5'))

    def test_unknown_titles_are_asked_once_in_one_batch(self):
        """R6841: ids with no title yet are asked from /api/titles in one request; the next draw has them, and an
        id the board does not have is not asked again."""
        r = subprocess.run(['node', '-e', ASK_RUNNER, APP], stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                           text=True, encoding='utf-8')
        self.assertEqual(r.returncode, 0, r.stderr)
        v = json.loads(r.stdout)
        self.assertNotIn('reftitle', v['first'])
        self.assertEqual(v['asked'], ['/api/titles?ids=R1,R2,R3'])           # one batch; the own id R9 not asked
        self.assertIn('data-card="R1">R1</a><a class="cardref reftitle" href="#R1" data-card="R1" title="one">「one」</a>',
                      v['second'])
        self.assertEqual(v['second'].count('reftitle'), 2)
        self.assertEqual(v['redraws'], 1)                                    # the page redrew once, after the answer

    def test_open_fold_stays_with_its_message(self):
        """R8918 (R8902/R8914): the block the user opened is drawn open by its key (card + message + block), wherever
        the message moves: a message inserted above it, that one dropped again, a new round that folds its round."""
        basis = lambda c: [{'conclusion': c, 'basis': [{'fact': 'why ' + c, 'from': ''}]}]     # R9109-4: rounds
        a = {'t': 5, 'who': 'agent', 'kind': 'done', 'seq': 5, 'by': 'w', 'instance': 'w', 'round': 1,
             'text': 'A', 'rounds': basis('A'), 'conclusion': 'A'}
        note = {'t': 3, 'who': 'agent', 'kind': 'note', 'seq': 3, 'by': 'w', 'instance': 'w', 'round': 1, 'text': 'hi'}
        ntc = {'t': 4, 'who': 'agent', 'kind': 'item', 'id': 'N2', 'item_kind': 'notice', 'by': 'daemon', 'to': 'user',
               'title': 'merged', 'text': 'merged', 'result': 'N', 'rounds': basis('N'), 'state': 'open', 'round': 1}
        user = {'t': 8, 'who': 'user', 'kind': 'note', 'seq': 8, 'by': 'user', 'text': 'more', 'round': 2}
        b = {'t': 9, 'who': 'agent', 'kind': 'done', 'seq': 9, 'by': 'w', 'instance': 'w', 'round': 2,
             'text': 'B', 'rounds': basis('B'), 'conclusion': 'B'}
        out = thread({'fold': [['m-R1-e5-basis', True]], 'threads': [
            [a], [note, ntc, a], [note, a], [note, a, user, b]]})
        opened = lambda h: re.findall(r'<details[^>]*data-k="([^"]+)"[^>]*\bopen\b', h)
        for h in out:
            self.assertEqual(opened(h), ['m-R1-e5-basis'], h)
            self.assertIn('id="m-R1-e5"', h)                       # a fixed id, so a patch pairs it with itself
        self.assertIn('data-k="m-R1-N2-r-basis"', out[1])        # the notice's own blocks have their own keys
        self.assertIn('data-k="rnd-R1-1"', out[3])               # round 1 folded, A's block inside it still open
        self.assertIn('data-k="m-R1-e9-basis"', out[3])
        ids = re.findall(r' id="([^"]+)"', out[3])
        self.assertEqual(len(ids), len(set(ids)))

    def test_every_details_has_its_state_in_the_html(self):
        """R8918: no patch rule keeps `open` any more, so a <details> that a redraw draws without its state would
        fold again at the next poll: each one is drawn by fold() (FOLD), or from a state table of its own."""
        with open(APP, encoding='utf-8') as f:
            js = f.read()
        self.assertNotIn('beforeAttributeUpdated', js)
        tags = re.findall(r'<details\b[^>]*>', re.sub(r'(?m)^\s*//.*$', '', js))
        self.assertGreater(len(tags), 15)
        own = ('${fold(', 'resK(', "S.policyOpen ? ' open'", "opened.has(g.name) ? ' open'",
               "S.openAudit.has(key) ? ' open'", "open ? ' open'")
        self.assertEqual([t for t in tags if not any(o in t for o in own)], [])


THREAD = r"""
const fs = require('fs');
const src = fs.readFileSync(process.argv[1], 'utf8');
const cut = (x, y) => src.slice(src.indexOf(x), src.indexOf(y));
global.S = { state: {} }; global.render = () => {}; global.$ = () => ({ hidden: true }); global.api = async () => ({});
global.age = () => '1s'; global.badge = x => x; global.subBadge = x => x; global.idsText = x => x;
global.etaLine = () => ''; global.questionBox = () => '';
const io = JSON.parse(fs.readFileSync(0, 'utf8'));
eval(cut('function esc(', 'function age(') + cut('function msgKey(', 'function etaLine(') +
  `;io.fold.forEach(([k, o]) => FOLD.set(k, o));
  process.stdout.write(JSON.stringify(io.threads.map(th => threadHtml({ id: 'R1', thread: th }))));
  clearTimeout(REF.timer);`);
"""


def thread(io):
    r = subprocess.run(['node', '-e', THREAD, APP], input=json.dumps(io), stdout=subprocess.PIPE,
                       stderr=subprocess.PIPE, text=True, encoding='utf-8')
    if r.returncode:
        raise AssertionError(r.stderr)
    return json.loads(r.stdout)


DRAWER = r"""
const fs = require('fs');
const src = fs.readFileSync(process.argv[1], 'utf8');
const cut = (x, y) => src.slice(src.indexOf(x), src.indexOf(y));
global.S = { state: {}, openCards: new Set(), cardStack: ['R1'] }; global.render = () => {};
global.$ = () => ({ hidden: true }); global.api = async () => ({});
global.age = () => '1s'; global.questionBox = () => ''; global.modifyBadge = () => ''; global.trigTxt = () => '';
global.modelOptions = () => ({ ms: [], html: '' }); global.effortOptions = () => ({ ls: [], html: '' });
global.modifySelect = () => ''; global.quoteModeOf = () => '';
global.badge = x => x; global.mergeBadge = () => ''; global.bgLine = () => ''; global.tk = () => ''; global.pct = () => '';
const io = JSON.parse(fs.readFileSync(0, 'utf8'));
eval(cut('function esc(', 'function age(') + cut('const SUB_LBL', 'function optionButtons(') +
  cut('function cardRow(', 'async function loadCard(') + cut('function drawerCard(', 'settings drawer (R2766') +
  `\n;process.stdout.write(JSON.stringify(io.map(c => drawerCard(c))));
  clearTimeout(REF.timer);`);
"""


def drawer(*cards):
    r = subprocess.run(['node', '-e', DRAWER, APP], input=json.dumps(list(cards)), stdout=subprocess.PIPE,
                       stderr=subprocess.PIPE, text=True, encoding='utf-8')
    if r.returncode:
        raise AssertionError(r.stderr)
    return json.loads(r.stdout)


@unittest.skipUnless(shutil.which('node'), 'node not installed')
class DrawerTests(unittest.TestCase):
    """R13079 (R13069-2): a card opened by its id draws as Tasks draws it expanded."""
    TASK = {'id': 'R1', 'title': 'count runs', 'state': 'done', 'to': 'w', 't': 0, 'unread': True,
            'route': {'how': 'rule', 'reason': 'r'}, 'thread': [
                {'who': 'agent', 'round': 1, 'seq': 2, 't': 1, 'text': 'first answer'},
                {'who': 'user', 'round': 2, 'seq': 4, 't': 2, 'text': 'again'},
                {'who': 'agent', 'round': 2, 'seq': 5, 't': 3, 'text': 'second answer'}]}

    def test_own_task_folds_earlier_rounds_and_has_the_button_row(self):
        (h,) = drawer({'id': 'R1', 'kind': 'request', 'task': dict(self.TASK, own=True)})
        early = re.search(r'<details class="round"[^>]*>(.*?)</details>', h, re.S)
        self.assertIn('first answer', early.group(1))                       # round 1 folded
        self.assertNotIn(' open', re.search(r'<details class="round"[^>]*>', h).group(0))
        self.assertNotIn('second answer', early.group(1))                   # the last round open
        self.assertIn('second answer', h)
        self.assertIn('data-quote="R1" data-src="dfu-R1"', h)              # its own Quote box key
        self.assertIn('data-rewind="R1"', h)
        self.assertIn('data-read="R1"', h)
        self.assertNotIn('data-expand', h)                                  # always expanded, no toggle
        self.assertIn('id="dtask-R1"', h)
        self.assertNotIn(' id="m-', h)                                      # no html id shared with the Tasks copy
        self.assertNotIn('Named by', h)

    def test_notice_keeps_the_card_it_points_to_open_and_no_quote(self):
        n = {'id': 'N2', 'title': 'run failed', 'state': 'open', 'to': 'user', 't': 0, 'unread': True, 'own': False,
             'kind': 'notice', 'text': 'run failed\nsee R1', 'route': {'how': 'posted by w', 'reason': ''}, 'thread': []}
        row = {'id': 'R1', 'kind': 'request', 'state': 'done', 'title': 'look', 'result': 'no path back',
               'conclusion': 'no path back'}
        (h,) = drawer({'id': 'N2', 'kind': 'notice', 'task': n, 'names': [row]})
        self.assertIn('Cards it points to', h)
        self.assertRegex(h, r'<details class="crow"[^>]* open>')
        self.assertIn('no path back', h)
        self.assertNotIn('data-quote', h)
        self.assertNotIn('data-rewind', h)
        self.assertIn('data-read="N2"', h)
        self.assertIn('posted by w ·', h.replace('</b>', ''))


EFFORT = r"""
const fs = require('fs');
const src = fs.readFileSync(process.argv[1], 'utf8');
const cut = (x, y) => src.slice(src.indexOf(x), src.indexOf(y));
global.S = { state: { sessions: { daemon: { effort_default: 'medium',
  efforts: { '*': ['low', 'medium', 'high', 'xhigh', 'max'], 'm-two': ['low', 'high'], 'm-none': [] } } } } };
global.$ = (sel, el) => el.querySelector(sel);
// a fake .effort-pick: its hidden value, slider and name
const pick = (o) => {
  const h = { value: o.value, dataset: o.k ? { k: o.k } : {} }, n = { textContent: '' };
  const w = { hidden: false, innerHTML: '', querySelector: s => ({ 'input.effort': h, 'input.effort-range': r, '.effort-name': n })[s] || null };
  const r = { value: String(o.pos), dataset: { levels: o.levels, dflt: 'medium' }, attrs: {}, closest: () => w,
    setAttribute(k, v) { this.attrs[k] = v; } };
  return { w, h, r, n };
};
eval(cut('function esc(', 'function age(') + cut('function effortLevels(', '// composers: several open'));
const out = {};
out.dflt = effortOptions('', '').html;
out.high = effortOptions('', 'high', ' data-k="fu-R1-effort"').html;
out.lacks = effortOptions('m-two', 'max').html;
out.none = effortOptions('m-none', 'low').ls.length;
const all = 'low medium high xhigh max';
let p = pick({ value: '', pos: 4, levels: all }); effortSlid(p.r); out.slid4 = [p.h.value, p.n.textContent, p.r.attrs['aria-valuetext']];
p = pick({ value: 'xhigh', pos: 0, levels: all }); effortSlid(p.r); out.slid0 = [p.h.value, p.n.textContent];
p = pick({ value: 'low', pos: 0, levels: all }); effortFill(p.w, ''); out.same = [String(p.r.value),p.n.textContent, p.w.innerHTML];
p = pick({ value: 'max', pos: 5, levels: all, k: 'fu-R2-effort' }); effortFill(p.w, 'm-two'); out.other = [p.w.innerHTML, p.w.hidden];
p = pick({ value: 'low', pos: 1, levels: all }); effortFill(p.w, 'm-none'); out.hide = p.w.hidden;
process.stdout.write(JSON.stringify(out));
"""


@unittest.skipUnless(shutil.which('node'), 'node not installed')
class EffortSliderTests(unittest.TestCase):
    """R14186-1: Effort in the New task / Quote box is a slider; the value sent is still a level name or ''."""
    def test_slider(self):
        r = subprocess.run(['node', '-e', EFFORT, APP], stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                           text=True, encoding='utf-8')
        if r.returncode:
            raise AssertionError(r.stderr)
        o = json.loads(r.stdout)
        # position 0 = Default (the adapter's default level named), 1..n = the model's levels
        self.assertIn('<input type="hidden" class="effort" value="">', o['dflt'])
        self.assertIn('min="0" max="5" step="1" value="0" data-levels="low medium high xhigh max"', o['dflt'])
        self.assertIn('<span class="effort-name">Default (medium)</span>', o['dflt'])
        # a pick: the value keeps the Quote box's data-k (a redraw restores it), the slider stands on it
        self.assertIn('<input type="hidden" class="effort" data-k="fu-R1-effort" value="high">', o['high'])
        self.assertIn('max="5" step="1" value="3"', o['high'])
        self.assertIn('<span class="effort-name">high</span>', o['high'])
        # a level the model lacks: Default
        self.assertIn('class="effort" value=""', o['lacks'])
        self.assertIn('max="2" step="1" value="0" data-levels="low high"', o['lacks'])
        self.assertEqual(o['none'], 0)
        # moving the slider sets the value and the name beside it
        self.assertEqual(o['slid4'], ['xhigh', 'xhigh', 'xhigh'])
        self.assertEqual(o['slid0'], ['', 'Default (medium)'])
        # the same levels only move the slider; other levels redraw it, keeping data-k; none hide it
        self.assertEqual(o['same'], ['1', 'low', ''])
        self.assertIn('class="effort" data-k="fu-R2-effort" value=""', o['other'][0])
        self.assertFalse(o['other'][1])
        self.assertTrue(o['hide'])


TITLED = r"""
const fs = require('fs');
const src = fs.readFileSync(process.argv[1], 'utf8');
const a = src.indexOf('function esc('), b = src.indexOf('function age(');
global.S = { state: { family: 'brickyard', families: [{ name: 'brickyard' }, { name: 'other-family' }] } };
eval(src.slice(a, b) + `;global.titled = x => { REF.titles = new Map(Object.entries(x.titles)); LINK_FAM = x.linkFam || '';
    try { return resMd(x.text, x.self); } finally { LINK_FAM = ''; } };
  global.stop = () => clearTimeout(REF.timer);`);
const out = JSON.parse(fs.readFileSync(0, 'utf8')).map(titled);
stop();
process.stdout.write(JSON.stringify(out));
"""

ASK_RUNNER = r"""
const fs = require('fs');
const src = fs.readFileSync(process.argv[1], 'utf8');
const a = src.indexOf('function esc('), b = src.indexOf('function age(');
const asked = [];
let redraws = 0;
global.S = { state: {} };
global.render = () => { redraws++; resMd('R1 R2 R3', 'R9'); };
global.$ = () => ({ hidden: true });
global.api = async path => { asked.push(path); return { titles: { R1: 'one', R2: 'two' } }; };
eval(src.slice(a, b) + ';global.resMd=resMd;');
const first = resMd('R1 then R2, R3 and R9', 'R9') + resMd('R2 again', 'R9');
setTimeout(() => {
  const second = resMd('R1 then R2, R3 and R9', 'R9');
  setTimeout(() => process.stdout.write(JSON.stringify({ first, second, asked, redraws })), 150);
}, 200);
"""


def titled(*cases):
    r = subprocess.run(['node', '-e', TITLED, APP], input=json.dumps(list(cases)), stdout=subprocess.PIPE,
                       stderr=subprocess.PIPE, text=True, encoding='utf-8')
    if r.returncode:
        raise AssertionError(r.stderr)
    return json.loads(r.stdout)


if __name__ == '__main__':
    unittest.main()
