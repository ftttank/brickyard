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
eval(src.slice(a, b) + ';global.md=md;global.resMd=resMd;global.resShort=resShort;global.byMember=byMember;');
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

    def test_result_hides_knowledge_line(self):
        """R1739: the knowledge receipt (R1025) stays in the stored result but is not shown."""
        a, b, c = render('did it\n\nknowledge: none', '答完了\n> 引用\n> knowledge: Some entry\n知识：none\n尾',
                         '这是知识: 保留', fn='resMd')
        self.assertEqual(a, 'did it')
        self.assertNotIn('knowledge', b)
        self.assertNotIn('知识', b)
        self.assertIn('引用', b)
        self.assertTrue(b.endswith('尾'))
        self.assertIn('这是知识: 保留', c)         # mid-line mention is not the receipt line
        (m,) = render('x\nknowledge: none')
        self.assertIn('knowledge: none', m)      # plain md() is unchanged

    def test_result_folds_the_details_blocks(self):
        """R6802: the record fields (`[details]` … `[/details]`, one block per round) are folded under the answer."""
        a, b = render('第一轮\n\n[details]\nsources: cli.py:404\nknowledge: none\n[/details]\n\n第二轮\n\n'
                      '[details]\nchanges: d38a636\n[/details]', 'plain [details] in a line', fn='resMd')
        answer, _, rest = a.partition('<details class="resrec">')
        self.assertIn('第一轮', answer)
        self.assertIn('第二轮', answer)
        self.assertNotIn('sources', answer)
        self.assertNotIn('d38a636', answer)
        self.assertIn('<summary>details</summary>', rest)
        for word in ('sources: cli.py:404', 'knowledge: none', 'changes: d38a636'):
            self.assertIn(word, rest)
        self.assertEqual(b, 'plain [details] in a line')

    def test_conclusion_result_puts_details_beside_more(self):
        """R7056/R7061 A: with a conclusion, `more` holds only the answer text and the records' `details` is a
        sibling after it, not folded inside `more`."""
        a, b = render(['一句结论\n\n正文\n\n[details]\nsources: x.py\n[/details]', None, '一句结论'],
                      ['一句结论\n\n[details]\nchanges: abc\n[/details]', None, '一句结论'], fn='resShort')
        more, _, rec = a.partition('</details>')
        self.assertTrue(a.startswith('一句结论'))
        self.assertIn('<summary>more</summary>', more)
        self.assertIn('正文', more)
        self.assertNotIn('resrec', more)
        self.assertNotIn('sources', more)
        self.assertTrue(rec.startswith('<details class="resrec"><summary>details</summary>'))
        self.assertIn('sources: x.py', rec)
        self.assertNotIn('more', b)                      # no answer text: no empty `more`, the details only
        self.assertIn('changes: abc', b)

    def test_basis_gets_its_own_fold(self):
        """R7964: the `basis:` field leaves the records' `details` and gets its own `basis` fold right under the
        conclusion; a multi-line basis stays whole, each round's basis is its own paragraph."""
        a, b = render(['结论\n\n正文\n\n[details]\nbasis: 推翻 R1\n第二行\nsources: x.py\n[/details]', None, '结论'],
                      ['结论\n\n[details]\nbasis: 第一轮\n[/details]\n\n[details]\nbasis: 第二轮\n'
                       'changes: abc\n[/details]', None, '结论'], fn='resShort')
        head, _, rest = a.partition('</details>')
        self.assertTrue(head.startswith('结论<details class="resbasis"><summary>basis</summary>'))
        self.assertIn('推翻 <a class="cardref" href="#R1" data-card="R1">R1</a>', head)    # ids stay linked
        self.assertIn('第二行', head)
        self.assertNotIn('x.py', head)
        self.assertNotIn('basis:', a)
        rec = rest.partition('<details class="resrec">')[2]
        self.assertIn('sources: x.py', rec)
        self.assertNotIn('推翻', rec)
        self.assertIn('第一轮', b.partition('</details>')[0])
        self.assertIn('第二轮', b.partition('</details>')[0])
        self.assertNotIn('第', b.partition('<details class="resrec">')[2])
        (c,) = render('答\n\n[details]\nbasis: none (x)\n[/details]', fn='resMd')
        self.assertNotIn('resrec', c)                        # only a basis: no empty details fold
        self.assertIn('<summary>basis</summary>', c)

    def test_checklist_gets_its_own_open_block(self):
        """R8588 (R8573 item 4): a Plan card's `checklist:` field (R8584) leaves the details and is shown (folded, R8707) as a
        table, each item with the card it comes from; only the latest round's list; `dropped:` under it."""
        res = ('结论\n\n正文\n\n[details]\nbasis: 承 R1\nchecklist: R5-1 | 旧项 | a | b | c\ndropped: none\n'
               'sources: x.py\n[/details]\n\n[details]\nbasis: 第二轮\nchecklist: R8524-3 | 加 join 按钮 | 左上角 | '
               '要能申请 | 点了能弹出 | after R8600-1\nR8600-1 | 新项 | b.py | 因为 | 测试过\n'
               'dropped: R8524-2 已做完\nchanges: abc\n[/details]')
        a, b = render([res, 'R8600', '结论'], [res, 'R8600'], fn='resShort')
        self.assertNotIn('details open class="reschecklist"', a)  # R8707: folded by default
        head, _, rest = a.partition('<details class="reschecklist">')
        self.assertIn('resbasis', head)                         # under the conclusion and basis
        block, _, tail = rest.partition('</details>')
        self.assertIn('<summary>checklist (2)</summary>', block)
        link = '<a class="cardref" href="#{0}" data-card="{0}">{0}</a>'.format
        self.assertIn('<th>item</th><th>from</th><th>what</th>', block)
        self.assertIn('<td>' + link('R8524') + '</td><td>加 join 按钮</td><td>左上角</td>', block)
        self.assertIn('<td>' + link('R8600') + '</td><td>新项</td>', block)
        self.assertIn('dropped: ' + link('R8524') + '-2 已做完', block)
        self.assertNotIn('旧项', a)                               # an earlier round's list is not shown again
        self.assertNotIn('checklist:', a)
        self.assertIn('sources: x.py', tail)                     # the other records stay in details
        self.assertIn('changes: abc', tail)
        self.assertNotIn('加 join', tail)
        self.assertIn('class="reschecklist"', b)                 # no conclusion: resMd shows it too
        (c,) = render(['结论\n\n[details]\nchecklist: none (没有要做的)\n[/details]', None, '结论'], fn='resShort')
        self.assertIn('<summary>checklist</summary>', c)
        self.assertIn('none (没有要做的)', c)
        self.assertNotIn('resrec', c)
        (e,) = render(['结论\n\n[details]\nchecklist: R9-1 | a | b | c | d\n去掉了：R9-2 重复\n[/details]', None, '结论'],
                      fn='resShort')
        self.assertIn('dropped: ' + link('R9') + '-2 重复', e)       # the Chinese form of the dropped line (R8584)
        (d,) = render(['结论\n\n[details]\nbasis: x\n[/details]', None, '结论'], fn='resShort')
        self.assertNotIn('reschecklist', d)                      # no checklist field: no block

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
        # text of another board (self false): no titles; plain md() never has them
        (x,) = titled({'titles': titles, 'text': 'see R6694', 'self': False})
        self.assertEqual(x, 'see ' + link('R6694'))
        (m,) = render('see R6694')
        self.assertEqual(m, 'see ' + link('R6694'))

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
        basis = lambda c: c + '\n\n[details]\nbasis: why ' + c + '\n[/details]'
        a = {'t': 5, 'who': 'agent', 'kind': 'done', 'seq': 5, 'by': 'w', 'instance': 'w', 'round': 1,
             'text': basis('A'), 'conclusion': 'A'}
        note = {'t': 3, 'who': 'agent', 'kind': 'note', 'seq': 3, 'by': 'w', 'instance': 'w', 'round': 1, 'text': 'hi'}
        ntc = {'t': 4, 'who': 'agent', 'kind': 'item', 'id': 'N2', 'item_kind': 'notice', 'by': 'daemon', 'to': 'user',
               'title': 'merged', 'text': basis('N'), 'state': 'open', 'round': 1}
        user = {'t': 8, 'who': 'user', 'kind': 'note', 'seq': 8, 'by': 'user', 'text': 'more', 'round': 2}
        b = {'t': 9, 'who': 'agent', 'kind': 'done', 'seq': 9, 'by': 'w', 'instance': 'w', 'round': 2,
             'text': basis('B'), 'conclusion': 'B'}
        out = thread({'fold': [['m-R1-e5-basis', True]], 'threads': [
            [a], [note, ntc, a], [note, a], [note, a, user, b]]})
        opened = lambda h: re.findall(r'<details[^>]*data-k="([^"]+)"[^>]*\bopen\b', h)
        for h in out:
            self.assertEqual(opened(h), ['m-R1-e5-basis'], h)
            self.assertIn('id="m-R1-e5"', h)                       # a fixed id, so a patch pairs it with itself
        self.assertIn('data-k="m-R1-N2-t-basis"', out[1])        # the notice's own blocks have their own keys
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


TITLED = r"""
const fs = require('fs');
const src = fs.readFileSync(process.argv[1], 'utf8');
const a = src.indexOf('function esc('), b = src.indexOf('function age(');
eval(src.slice(a, b) + `;global.titled = x => { REF.titles = new Map(Object.entries(x.titles)); return resMd(x.text, x.self); };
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
