"""Board R727: reconcile writes the progress log and keeps the plan files under budget (planupkeep.py)."""
import os
import subprocess
import sys
import tempfile
import time
import unittest
from datetime import datetime

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(HERE), 'src'))
sys.path.insert(0, HERE)

from brickyard.control import planupkeep as pu  # noqa: E402
from brickyard.control.common import paths, read_json  # noqa: E402
from test_control import T0, Family  # noqa: E402

PROGRESS = '# Progress\n\n## Session 2020-01-01 (someone)\n- old work\n'


def _id(r):
    return r['id'] if isinstance(r, dict) else r


def _day(t):
    return datetime.fromtimestamp(t).strftime('%Y-%m-%d')


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.f = Family(self.tmp.name)
        self.prog = os.path.join(self.f.dir, 'progress.md')
        self.write(self.prog, PROGRESS)

    def tearDown(self):
        self.tmp.cleanup()

    def write(self, path, text):
        with open(path, 'w', encoding='utf-8', newline='') as fh:
            fh.write(text)

    def read(self, path=None):
        with open(path or self.prog, encoding='utf-8', newline='') as fh:
            return fh.read()

    def state(self):
        return read_json(os.path.join(self.f.dir, '_board', pu.STATE_FILE), {})

    def finish(self, t, title, result, inst='abcdef12-3456'):
        b = self.f.at(t)
        i = _id(b.post('request', 'scripts', 'user', title))
        b.claim(i, 'scripts', inst)
        b.done(i, inst, result)
        return i


class ProgressLogTests(Base):
    def setUp(self):
        super().setUp()
        # R2312: plan_log defaults to 0 now; the progress-log feature still exists, so turn it on here.
        import json
        with open(os.path.join(self.f.dir, 'control.json'), 'w', encoding='utf-8') as fh:
            json.dump({'plan_log': 1}, fh)

    def test_first_run_is_baseline_then_one_line_per_done(self):
        old = self.finish(T0, 'old item', 'old result')
        self.f.run(T0 + 10)
        self.assertEqual(self.read(), PROGRESS)              # no back-fill
        self.assertIn('log_seq', self.state())
        i = self.finish(T0 + 60, 'fix the thing', 'commit abc123 fixed it\n怎么验证: console shows X')
        self.f.run(T0 + 70)
        txt = self.read()
        hm = datetime.fromtimestamp(T0 + 60).strftime('%H:%M')
        self.assertTrue(txt.startswith(PROGRESS))
        self.assertIn(f'## Session {_day(T0 + 60)} (board log)\n- {i} [abcdef12] done {hm} — fix the thing'
                      f' → commit abc123 fixed it\n', txt)
        self.assertNotIn('怎么验证', txt)
        self.assertNotIn(old, txt)

    def test_no_duplicates_across_runs_and_after_archiving(self):
        self.f.run(T0)
        i = self.finish(T0 + 60, 'a', 'r')
        self.f.run(T0 + 70)
        self.f.run(T0 + 80)
        self.assertEqual(self.read().count(f'- {i} ['), 1)
        self.write(self.prog, PROGRESS)                      # the block was archived away
        self.f.run(T0 + 90)
        self.assertEqual(self.read(), PROGRESS)
        # an id already in the day's block is skipped even if the seq mark is lost
        txt = PROGRESS + f'\n## Session {_day(T0 + 60)} (board log)\n- {i} [x] done 00:00 — a\n'
        self.write(self.prog, txt)
        out = pu.splice_log(txt, [(_day(T0 + 60), i, f'- {i} [y] done 01:00 — a')])
        self.assertEqual(out, txt)

    def test_appends_into_existing_day_block_and_new_block_next_day(self):
        self.f.run(T0)
        a = self.finish(T0 + 60, 'first', 'r1')
        self.f.run(T0 + 70)
        self.write(self.prog, self.read() + '\n## Session 2099-01-01 (worker)\n- later stuff\n')
        b = self.finish(T0 + 120, 'second', 'r2')
        self.f.run(T0 + 130)
        txt = self.read()
        blk = txt[txt.index('(board log)'):txt.index('## Session 2099')]
        self.assertIn(f'- {a} [', blk)
        self.assertIn(f'- {b} [', blk)
        self.assertTrue(txt.endswith('- later stuff\n'))
        c = self.finish(T0 + 86400, 'tomorrow', 'r3')
        self.f.run(T0 + 86400 + 10)
        txt = self.read()
        self.assertEqual(txt.count('(board log)'), 2)
        self.assertTrue(txt.rstrip().endswith(c + ' [abcdef12] done '
                                              + datetime.fromtimestamp(T0 + 86400).strftime('%H:%M')
                                              + ' — tomorrow → r3'))

    def test_settled_wait_logs_the_wait_note_and_claimant(self):
        self.f.run(T0)
        b = self.f.at(T0 + 60)
        i = _id(b.post('request', 'scripts', 'user', 'needs restart'))
        b.claim(i, 'scripts', '9c4e29e8-aaaa')
        b.wait(i, '9c4e29e8-aaaa', ['user'], 'merged abc; live after answer\n怎么验证: look')
        self.f.run(T0 + 70)
        self.assertNotIn(f'- {i} [', self.read())
        self.f.at(T0 + 80).append({'op': 'resolve', 'id': i, 'on': 'user', 'instance': 'ui'})
        self.f.at(T0 + 80).settle()
        self.f.run(T0 + 90)
        self.assertIn(f'- {i} [9c4e29e8] done ', self.read())
        self.assertIn('→ merged abc; live after answer', self.read())

    def test_concurrent_edit_kept_and_crlf_kept(self):
        self.write(self.prog, PROGRESS.replace('\n', '\r\n'))
        hits = []

        def human():
            if not hits:
                hits.append(1)
                self.write(self.prog, self.read().replace('- old work', '- old work, edited'))
        res = pu.append_log(self.prog, [('2026-11-18', 'R9', '- R9 [x] done 10:00 — t')], _before_replace=human)
        self.assertEqual(res, 'written')
        txt = self.read()
        self.assertIn('- old work, edited', txt)
        self.assertIn('## Session 2026-11-18 (board log)\r\n- R9 [x] done 10:00 — t\r\n', txt)
        self.assertNotIn('\n', txt.replace('\r\n', ''))

    def test_policy_off_and_no_progress_file(self):
        self.f.run(T0)
        self.finish(T0 + 60, 'a', 'r')
        self.f.run(T0 + 70, plan_log=0)
        self.assertEqual(self.read(), PROGRESS)
        os.remove(self.prog)
        self.f.run(T0 + 80)
        self.assertFalse(os.path.exists(self.prog))

    def test_result_line(self):
        self.assertEqual(pu.result_line('(settled by the board once user was met)\n\nfoo\nbar'), 'foo')
        self.assertEqual(pu.result_line('how to verify: x'), '')
        self.assertEqual(pu.result_line(None), '')


class _R:
    def __init__(self, rc, out=''):
        self.returncode, self.stdout, self.stderr = rc, out, ''


class BudgetTests(Base):
    def pol(self, **kw):
        p = {'plan_budget_kb': 1, 'plan_archive_cmd': ['python', 'archiver.py', '{plan_dir}'],
             'plan_archive_retry': 3600.0, 'plan_trim_cooldown': 86400.0}
        p.update(kw)
        return p

    def test_archive_runs_when_over_and_backs_off_after_failure(self):
        self.write(self.prog, PROGRESS + 'x' * 2000)
        calls = []

        def fail(argv):
            calls.append(argv)
            return _R(1, 'boom')
        st = {}
        self.assertEqual(pu.run_archive(self.f.dir, self.pol(), st, T0, fail), 'failed')
        self.assertEqual(calls[0], [sys.executable, 'archiver.py', self.f.dir])
        self.assertEqual(pu.run_archive(self.f.dir, self.pol(), st, T0 + 60, fail), 'backoff')
        self.assertEqual(len(calls), 1)
        log = self.read(os.path.join(self.f.dir, '_runtime', 'plan_upkeep.log'))
        self.assertEqual(log.count('archive failed'), 1)
        self.assertIn('boom', log)

        def ok(argv):
            calls.append(argv)
            self.write(self.prog, PROGRESS)
            return _R(0)
        self.assertEqual(pu.run_archive(self.f.dir, self.pol(), st, T0 + 3601, ok), 'archived')
        self.assertEqual(pu.run_archive(self.f.dir, self.pol(), st, T0 + 3602, ok), 'ok')
        self.assertEqual(len(calls), 2)

    def test_archive_cmd_variants(self):
        self.assertEqual(pu.archive_argv('tool --x', 'D'), ['tool', '--x', 'D'])
        self.assertIsNone(pu.archive_argv('', 'D'))
        self.assertEqual(pu.archive_argv(['~/a.py'], 'D')[0], os.path.expanduser('~/a.py'))
        self.write(self.prog, PROGRESS + 'x' * 2000)
        self.assertEqual(pu.run_archive(self.f.dir, self.pol(plan_archive_cmd=None), {}, T0), 'no-cmd')

    def test_archive_end_to_end_through_reconcile(self):
        script = os.path.join(self.tmp.name, 'arch.py')
        self.write(script, 'import sys, os\np = os.path.join(sys.argv[1], "progress.md")\n'
                           'open(p, "w").write("# Progress\\n")\n')
        self.write(self.prog, PROGRESS + 'x' * 2000)
        _, view, _ = self.f.run(T0, plan_budget_kb=1, plan_archive_cmd=f'python {script}')
        self.assertEqual(view['plan_upkeep']['archive'], 'archived')
        self.assertEqual(self.read().rstrip('\r\n'), '# Progress')

    def test_findings_over_budget_posts_one_plan_trim(self):
        fp = os.path.join(self.f.dir, 'findings.md')
        self.write(fp, '# Findings\n' + 'y' * 2000)
        _, view, _ = self.f.run(T0, plan_budget_kb=1)
        self.assertEqual(view['plan_upkeep']['trim'], 'posted')
        items = [i for i in self.f.board.fold(now=T0).values() if i.get('type') == pu.TRIM_TYPE]
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]['to'], 'scripts')         # family 'fam' is no workload: first ai workload
        self.assertIn('--invalidate', items[0]['body'])
        self.assertIs(items[0]['modify'], False)            # R8894: plan files only, stated when posted
        _, view, _ = self.f.run(T0 + 60, plan_budget_kb=1)
        self.assertEqual(view['plan_upkeep']['trim'], 'open')
        b = self.f.at(T0 + 100)
        b.claim(items[0]['id'], 'scripts', 'w1')
        b.done(items[0]['id'], 'w1', 'kept all\n怎么验证: x')
        _, view, _ = self.f.run(T0 + 200, plan_budget_kb=1)
        self.assertEqual(view['plan_upkeep']['trim'], 'cooldown')
        _, view, _ = self.f.run(T0 + 100 + 86401, plan_budget_kb=1)
        self.assertEqual(view['plan_upkeep']['trim'], 'posted')
        n = [i for i in self.f.board.fold(now=T0).values() if i.get('type') == pu.TRIM_TYPE]
        self.assertEqual(len(n), 2)

    def test_knowledge_dir_never_posts_a_trim(self):
        """R13568: with knowledge/ no trim card at all: no size cap on an entry or the dir (R2137 dropped the dir
        cap, R13568 the 6KB one); findings.md size no longer counts either."""
        kd = os.path.join(self.f.dir, 'knowledge')
        os.makedirs(kd)
        self.write(os.path.join(self.f.dir, 'findings.md'), '# Findings\n' + 'y' * 2000)   # over 1KB, ignored
        self.write(os.path.join(kd, 'big.md'), '---\ntitle: Big\nevidence: x\n---\n' + 'z' * 70000)
        for n in range(15):
            self.write(os.path.join(kd, f'e{n}.md'), '---\ntitle: E\nevidence: x\n---\n' + 'z' * 3900)
        _, view, _ = self.f.run(T0, plan_budget_kb=1)
        self.assertEqual(view['plan_upkeep']['trim'], 'ok')
        self.assertEqual([i for i in self.f.board.fold(now=T0).values() if i.get('type') == pu.TRIM_TYPE], [])

    def test_board_log_trimmed_line_by_line_and_index_compacted(self):
        """R1499: two day blocks, keep 3 -> archive_plan moved nothing; reconcile now trims the board log itself."""
        idx = ('## Archived Sessions\nMoved to `progress_archive.md`.\n- Session: 2026-09-20 (x)\n'
               '- Session 2026-11-18 (worker)\n- 5-Question check (updated 2026-09-21)\n- undated\n\n')
        old = ''.join(f'- R{n} [abc] done 10:00 — {"t" * 80}\n' for n in range(1, 21))
        new = ''.join(f'- R{n} [abc] done 11:00 — {"t" * 80}\n' for n in range(21, 31))
        txt = ('# Progress\n\n' + idx + '## Test Results\n| a |\n\n## Session 2026-11-18 (board log)\n' + old
               + '\n## Session 2026-11-19 (board log)\n' + new)
        self.write(self.prog, txt)
        calls = []
        st = {}
        res = pu.run_archive(self.f.dir, self.pol(plan_budget_kb=2), st, T0, lambda a: calls.append(a) or _R(0))
        self.assertEqual(res, 'trimmed')
        self.assertEqual(calls, [])                        # the external archiver was not needed
        out = self.read()
        self.assertLessEqual(len(out.encode('utf-8')), 2 * 1024 * pu.TRIM_TARGET)
        self.assertIn('- 2026-09: 2026-09-20 … 2026-09-21\n', out)
        self.assertIn('- 2026-11: 2026-11-18 … 2026-11-18\n', out)
        self.assertNotIn('undated', out)
        self.assertIn('## Test Results\n| a |\n', out)       # hand-written sections untouched
        self.assertIn('- R30 [', out)                       # newest lines stay
        self.assertNotIn('- R1 [', out)
        arch = self.read(os.path.join(self.f.dir, 'progress_archive.md'))
        for n in range(1, 31):                              # every line is either still live or archived
            self.assertEqual((f'- R{n} [' in out) + (f'- R{n} [' in arch), 1, n)
        self.assertIn('## Session 2026-11-18 (board log)\n- R1 [', arch)
        if '- R21 [' not in out:                            # a fully moved day block loses its heading
            self.assertNotIn('2026-11-18 (board log)', out)
        again, _ = pu.plan_trim_progress(out, 4096)        # idempotent index under budget
        self.assertEqual(again, out)

    def test_still_over_after_archive_posts_one_plan_budget(self):
        self.write(self.prog, PROGRESS + 'x' * 2000)        # hand-written: nothing reconcile may move
        _, view, _ = self.f.run(T0, plan_budget_kb=1, plan_archive_cmd='python -c pass')
        self.assertEqual(view['plan_upkeep']['archive'], 'still-over')
        self.assertEqual(view['plan_upkeep']['budget'], 'posted')
        its = [i for i in self.f.board.fold(now=T0).values() if i.get('type') == pu.BUDGET_TYPE]
        self.assertEqual(len(its), 1)
        self.assertIn('Session 2020-01-01', its[0]['body'])
        self.assertIs(its[0]['modify'], False)              # R8894: plan files only
        _, view, _ = self.f.run(T0 + 60, plan_budget_kb=1, plan_archive_cmd='python -c pass')
        self.assertEqual(view['plan_upkeep']['archive'], 'backoff')
        self.assertEqual(view['plan_upkeep']['budget'], 'open')

    def test_old_knowledge_trim_card_does_not_block_findings_trim(self):
        """R1499: the cooldown is per subject; an old knowledge/ trim card (none are posted since R13568) closing
        does not hold back a findings.md one."""
        b = self.f.at(T0)
        r = b.post('request', 'scripts', 'reconcile', 'knowledge/ over budget: 1 file(s) over 6KB', 'x',
                   type=pu.TRIM_TYPE)
        b.claim(_id(r), 'scripts', 'w1')
        b.done(_id(r), 'w1', 'trimmed')
        self.write(os.path.join(self.f.dir, 'findings.md'), '# Findings\n' + 'y' * 2000)
        _, view, _ = self.f.run(T0 + 60, plan_budget_kb=1)
        self.assertEqual(view['plan_upkeep']['trim'], 'posted')

    def test_under_budget_and_off(self):
        _, view, _ = self.f.run(T0)
        self.assertEqual(view['plan_upkeep']['archive'], 'ok')
        self.assertEqual(view['plan_upkeep']['trim'], 'ok')
        _, view, _ = self.f.run(T0, plan_log=0, plan_budget=0, plan_wiki=0, plan_codify=0,
                                plan_knowledge_stale=0)
        self.assertNotIn('plan_upkeep', view)


class WikiRefreshTests(Base):
    """R2553: reconcile no longer posts wiki-refresh requests (the R1010 auto refresh is gone; R8245 removed the
    Wiki playbook too). Old policy.json keys for it are ignored."""
    DAY = 86400

    def test_stale_wiki_posts_nothing_and_old_keys_are_ignored(self):
        fp, wp = os.path.join(self.f.dir, 'findings.md'), os.path.join(self.f.dir, 'wiki.md')
        self.write(fp, '# Findings\n')
        self.write(wp, '# Wiki\n')
        os.utime(wp, (T0, T0))
        os.utime(fp, (T0 + 100, T0 + 100))
        self.write(os.path.join(self.f.dir, 'control.json'),
                   '{"plan_wiki": 1, "plan_wiki_after": "1h", "plan_wiki_guide": "x.md"}')
        _, view, _ = self.f.run(T0 + 5 * self.DAY, plan_wiki=1, plan_wiki_after='1h')
        self.assertNotIn('wiki', view.get('plan_upkeep') or {})
        self.assertEqual([i for i in self.f.board.fold(now=T0 + 10 ** 7).values()
                          if 'wiki' in str(i.get('type'))], [])


class GoalDriftTests(Base):
    """The goal-drift request (R1005) was removed together with the Goal Ledger (R445)."""

    def ledger(self, rows):
        plan = os.path.join(self.f.dir, 'task_plan.md')
        text = self.read(plan)
        head = text.split('\n## Goal Ledger', 1)[0].rstrip('\n')
        table = '\n'.join(f'| {a} | {b} | {c} |' for a, b, c in rows)
        self.write(plan, f'{head}\n\n## Goal Ledger\n| Item | Status | Evidence |\n|---|---|---|\n{table}\n')

    def test_no_goal_drift_question_even_with_a_finished_ledger(self):
        """R445 (R449 = B): the Goal Ledger and its drift check are gone; a leftover table triggers nothing."""
        self.ledger([('thing one', 'done', 'R1'), ('thing two', 'done', 'x.py')])
        for k in range(25):
            self.finish(T0 + k, f'other work {k}', 'ok')
        _, view, _ = self.f.run(T0 + 100)
        self.assertNotIn('drift', view['plan_upkeep'])
        self.assertEqual([i for i in self.f.board.fold(now=T0 + 10 ** 6).values() if i.get('type') == 'goal-drift'], [])


def _git(cwd, *args):
    r = subprocess.run(['git', '-C', cwd] + list(args), capture_output=True, text=True, encoding='utf-8')
    assert r.returncode == 0, r.stderr
    return r.stdout.strip()


def _repo(path):
    os.makedirs(path, exist_ok=True)
    _git(path, 'init', '-q')
    _git(path, 'config', 'user.email', 't@example.invalid')
    _git(path, 'config', 'user.name', 't')
    _git(path, 'config', 'core.autocrlf', 'false')


_TEMPLATE = {}


def _template():
    """R9728: KnowledgeStaleTests' starting repos, made once per test process and copied after that (each git process
    costs 0.2-1 s on a loaded Windows machine; setUp ran 11 of them). 'git' is an empty repo's .git (for the plan
    folder), 'code' the code repo with src/a.py and src/b.py committed. Neither holds an absolute path."""
    root = _TEMPLATE.get('root')
    if not root or not os.path.isdir(root):
        import atexit
        import shutil
        root = tempfile.mkdtemp(prefix='by-upkeep-template-')
        atexit.register(shutil.rmtree, root, ignore_errors=True)
        empty = os.path.join(root, 'empty')
        _repo(empty)
        code = os.path.join(root, 'code')
        _repo(code)
        os.makedirs(os.path.join(code, 'src'))
        for name, text in (('a.py', 'x = 1\n'), ('b.py', 'y = 1\n')):
            with open(os.path.join(code, 'src', name), 'w', encoding='utf-8', newline='') as fh:
                fh.write(text)
        _git(code, 'add', '-A')
        _git(code, 'commit', '-q', '-m', 'init')
        _TEMPLATE['base'] = _git(code, 'rev-parse', '--short', 'HEAD')
        _TEMPLATE['root'] = root
    return root


class KnowledgeStaleTests(Base):
    """R2155 (R2132-2): reconcile marks knowledge entries stale, asks for a review, deletes unreviewed ones."""
    DAY = 86400

    def setUp(self):
        Base.setUp(self)     # not super(): KnowledgeCondenseTests borrows this setUp
        import shutil
        tpl = _template()
        self.code = os.path.join(self.tmp.name, 'code')
        shutil.copytree(os.path.join(tpl, 'code'), self.code)
        self.base = _TEMPLATE['base']
        shutil.copytree(os.path.join(tpl, 'empty', '.git'), os.path.join(self.f.dir, '.git'))
        from polfile import write_policy
        write_policy(self.f.dir, {'code_repos': {'code': self.code.replace('\\', '/')}})
        self.kd = os.path.join(self.f.dir, 'knowledge')
        os.makedirs(self.kd)
        from unittest import mock
        from brickyard.control import knowstale
        self.engine = ''     # R4115: no engine repo unless a test makes one (the real checkout's renames stay out)
        p = mock.patch.object(knowstale, 'engine_root', lambda: self.engine)
        p.start()
        self.addCleanup(p.stop)

    def entry(self, name, commit=True, as_of=None, **fm):
        lines = ['---', f'title: {name} entry'] + [f'{k}: {v}' for k, v in fm.items()] + ['---', 'body', '']
        self.write(os.path.join(self.kd, name + '.md'), '\n'.join(lines))
        if commit:
            _git(self.f.dir, 'add', '--', f'knowledge/{name}.md')
            _git(self.f.dir, 'commit', '-q', '--allow-empty', '-m', 'add', '--', f'knowledge/{name}.md')
        self.checked(name, as_of)

    def checked(self, name, as_of):
        """The entry was written by card R100 and last checked at as_of: git knows both (R17953)."""
        from brickyard import knowlog
        ok, out = knowlog.record(self.f.dir, 'add', [(name + '.md', as_of, ['R100'])])
        self.assertTrue(ok, out)

    @staticmethod
    def git_at(t):
        """Environment for commits dated `t` (unix time)."""
        d = f'@{int(t)} +0000'
        return {'GIT_AUTHOR_DATE': d, 'GIT_COMMITTER_DATE': d}

    def change(self, path, msg):
        with open(os.path.join(self.code, path), 'a', encoding='utf-8') as fh:
            fh.write('z = 2\n')
        _git(self.code, 'commit', '-q', '-am', msg)

    def run_(self, t, **pol):
        pol.setdefault('plan_knowledge_every', 0)
        _, view, _ = self.f.run(t, **pol)
        return view['plan_upkeep'].get('knowledge')

    def file_fm(self, name):
        from brickyard.plan import front_matter
        return front_matter(self.read(os.path.join(self.kd, name + '.md')))

    def fm(self, name):
        """The entry as the staleness rules see it: its file plus reconcile's runtime mark / re-stamp (R11095-3)."""
        from brickyard import knowledge as kn
        fm = kn.recorded(self.file_fm(name), name + '.md', kn.checks(self.kd))
        return kn.with_marks(fm, name + '.md', kn.read_marks(self.f.dir))

    def reviews(self):
        return [i for i in self.f.board.fold().values() if i.get('type') == 'knowledge-review']

    def test_code_change_marks_stale_commits_and_asks_for_review(self):
        from brickyard import knowledge as kn
        self.entry('a', anchor='code:src/a.py', as_of=self.base)
        self.entry('b', anchor='code:src/b.py', as_of=self.base, watch='[code:src/c.py]')
        self.entry('own', anchor='code:src/', as_of=self.base)   # its own change (cites R100) does not count
        self.assertEqual(self.run_(T0), 'ok')
        self.change('src/a.py', 'R100: the change own.md is about')
        self.assertEqual(self.run_(T0 + 10), 'ok')
        self.change('src/a.py', 'R200: someone else changes a.py')
        out = self.run_(T0 + 20)
        self.assertTrue(out.startswith('marked 2'), out)     # a.md (anchor) and own.md (dir anchor covers a.py)
        fm = self.fm('a')
        self.assertIn('1 commit(s) on code:src/a.py since ' + self.base, fm['stale'])
        self.assertIn('R200', fm['stale'])
        self.assertEqual(fm['stale_since'], _day(T0 + 20))
        self.assertNotIn('stale', self.fm('b'))
        # R11095-3: the mark is runtime state: the file is untouched and nothing is committed
        self.assertNotIn('stale', self.file_fm('a'))
        self.assertEqual(_git(self.f.dir, 'status', '--porcelain', '--', 'knowledge'), '')
        self.assertEqual(_git(self.f.dir, 'log', '-1', '--format=%s'), 'add')
        names = kn.names(self.f.dir)
        self.assertNotIn('a', names)
        self.assertIn('b', names)
        self.assertFalse(kn.cites_known('a entry', names))
        rs = self.reviews()
        self.assertEqual(len(rs), 1)
        self.assertEqual(rs[0]['to'], 'scripts')
        self.assertIn('knowledge/a.md', rs[0]['body'])
        self.assertIn('move candidate', rs[0]['body'])
        self.assertIn('review open', self.run_(T0 + 30))     # never two open
        self.assertEqual(len(self.reviews()), 1)

    def test_entry_names(self):
        """R8258: which words of an entry count as code names."""
        from brickyard.control.knowstale import entry_names
        text = ('---\ntitle: about `plan_knowledge_every`\nanchor: code:src/a.py\nevidence: R100\n---\n'
                'Board._deliver_result posts it; `claimed` and `knowledge-review`; run `ab plan knowledge stamp '
                '<plan>` or `ab done --result-file x`. See knowstale.py, R2155, the HEAD, toastShow.\n')
        self.assertEqual(entry_names(text), sorted([
            'plan_knowledge_every', 'Board._deliver_result', '_deliver_result', 'claimed', 'knowledge-review',
            'stamp', 'done', '--result-file', 'toastShow']))
        self.assertEqual(entry_names('---\ntitle: a entry\n---\nbody\n'), [])

    def test_with_names_keeps_names_on_a_long_reason(self):
        """R11490: the names survive the REASON_MAX cut; the reason still starts as a code mark."""
        from brickyard.control.knowstale import with_names, REASON_MAX, _CODE_MARK_RE
        r = with_names('1 commit(s) on ' + 'x' * 300, ['daemon_tick', 'claimed'])
        self.assertEqual(len(r), REASON_MAX)
        self.assertTrue(r.endswith('; names changed: daemon_tick, claimed'))
        self.assertTrue(_CODE_MARK_RE.match(r))
        self.assertEqual(with_names('1 commit(s) on a', ['b']), '1 commit(s) on a; names changed: b')

    def test_restamp_when_no_named_name_changed(self):
        """R8258: a code change that touches none of the names an entry mentions re-stamps it (runtime state, the
        recorded check stays, R11095-3; no mark, no review); one touching a name marks it with that name; an entry naming nothing is marked as before."""
        from brickyard import knowledge as kn
        base = self.commit_file('src/a.py', 'def compute_total():\n    return 1\n\n\nother = 1\n', 'R1: defs')

        def note(name, body):
            self.write(os.path.join(self.kd, name + '.md'),
                       f'---\ntitle: {name} entry\nanchor: code:src/a.py\n---\n{body}\n')
            _git(self.f.dir, 'add', '--', f'knowledge/{name}.md')
            _git(self.f.dir, 'commit', '-q', '-m', 'add', '--', f'knowledge/{name}.md')
            self.checked(name, base)
        note('total', '`compute_total` returns 1.')
        note('unrelated', 'The `render_page` helper lives here.')
        note('plain', 'body')
        self.assertEqual(self.run_(T0), 'ok')
        self.change('src/a.py', 'R200: an unrelated line')
        out = self.run_(T0 + 10)
        self.assertTrue(out.startswith('marked 1, re-stamped 2'), out)     # plain marked; total, unrelated re-stamped
        head = _git(self.code, 'rev-parse', 'HEAD')
        for n in ('total', 'unrelated'):
            self.assertNotIn('stale', self.fm(n))
            self.assertTrue(head.startswith(self.fm(n)['as_of']), self.fm(n))
            self.assertEqual(kn.checks(self.kd)[n + '.md']['as_of'], base)
        self.assertIn('stale', self.fm('plain'))
        self.assertEqual(_git(self.f.dir, 'status', '--porcelain', '--', 'knowledge'), '')
        self.assertNotIn('re-stamped', _git(self.f.dir, 'log', '--format=%s'))
        self.commit_file('src/a.py', 'def compute_total():\n    return 2\n\n\nother = 1\nz = 2\n', 'R201: rename')
        self.commit_file('src/a.py', 'def compute_total2():\n    return 2\n\n\nother = 1\nz = 2\n', 'R202: rename')
        out = self.run_(T0 + 20)
        self.assertTrue(out.startswith('marked 1, re-stamped 1'), out)
        self.assertIn('names changed: compute_total', self.fm('total')['stale'])
        self.assertNotIn('stale', self.fm('unrelated'))
        rs = self.reviews()
        self.assertEqual(len(rs), 1)
        self.assertNotIn('knowledge/unrelated.md', rs[0]['body'])

    def test_name_check_ignores_noise_and_common_names(self):
        """R11504: a name only in an import line, a comment or a test file is no hit, nor one on a line edited
        around it (as often on the - as on the + side); a name in more than COMMON_FILES non-test files counts only
        where a line defines it; a rare name added or removed counts on any code line."""
        from brickyard.control import knowstale as ks
        for i in range(ks.COMMON_FILES + 1):
            self.commit_file(f'src/use{i}.py', 'x = post_it(1)\n', f'R1: user {i}')
        imp = 'import sys\nfrom os import (\n    sep, AUTO,\n    path)\n\n\n'      # R10936: AUTO only imported
        base = self.commit_file('src/a.py', imp.replace(' AUTO,', '') + 'def post_it(v):\n    return v\n\n\n'
                                'k = keep(1)\n', 'R1: defs')
        fm = {'anchor': 'code:src/a.py', 'watch': ['code:src'], 'cites': 'R100', 'as_of': base}
        text = '---\ntitle: t\n---\n`post_it` returns v; `AUTO`, `keep`, `rare_name` and `tested_name`.\n'
        repo_map, heads = {'code': self.code}, {}

        def hits():
            return ks.name_check(fm, text, repo_map, heads)[1]
        self.commit_file('src/a.py', imp + 'def post_it(v):\n    # rare_name here\n'
                         '    return v\n\n\nk = keep(1)\n', 'R2: import, comment')
        self.commit_file('src/test_a.py', 'tested_name = 1\n', 'R3: a test')
        self.commit_file('src/a.py', imp + 'def post_it(v):\n    # rare_name here\n'
                         '    return post_it(v - 1)\n\n\nk = keep(2)\n', 'R4: a common call, an edited line')
        self.assertEqual(hits(), [])
        self.commit_file('src/a.py', imp + 'def post_it(v, w=0):\n    # rare_name here\n'
                         '    return rare_name(v)\n\n\nk = keep(2)\n', 'R5: definition and a rare name')
        self.assertEqual(hits(), ['post_it', 'rare_name'])
        self.assertFalse(ks._defines('    return post_it(v)', 'post_it'))
        self.assertTrue(ks._defines("    ap.add_argument('--parent', default='')", '--parent'))
        self.assertTrue(ks._defines('    def post(self, x):', 'Board.post'))
        self.assertTrue(ks._is_test('tests/test_a.py') and ks._is_test('x/conftest.py'))
        self.assertFalse(ks._is_test('src/attest.py'))

    def test_name_check_as_of_outside_replaced_history(self):
        """R11504: an as_of the current history does not contain (history replaced, R11464) compares the two trees,
        not sha..HEAD, whose root commit adds every file and so every name."""
        from brickyard.control import knowstale as ks
        base = self.commit_file('src/b.py', 'def foo():\n    return 1\n', 'R1: old history')
        _git(self.code, 'checkout', '-q', '--orphan', 'fresh')
        _git(self.code, 'commit', '-q', '-m', 'initial release')
        self.commit_file('src/b.py', 'def foo():\n    return 1\n\n\nz = 2\n', 'R2: unrelated')
        fm = {'anchor': 'code:src/b.py', 'cites': 'R100', 'as_of': base}
        text = '---\ntitle: t\n---\n`foo` returns 1.\n'
        self.assertEqual(ks.name_check(fm, text, {'code': self.code}, {})[1], [])
        self.commit_file('src/b.py', 'def foo(x):\n    return x\n\n\nz = 2\n', 'R3: foo takes x')
        self.assertEqual(ks.name_check(fm, text, {'code': self.code}, {})[1], ['foo'])

    def test_big_review_goes_out_in_parts(self):
        """R6536: more than REVIEW_PART stale entries -> several review cards (grouped by anchor, even sizes), the
        cross-check pairs only on the first; no new review while any part is open."""
        from brickyard.control.knowstale import REVIEW_PART, review_parts
        self.assertEqual(review_parts([]), [[]])
        rows = [(f'e{i}.md', {'anchor': f'code:src/{"b" if i % 2 else "a"}.py'}) for i in range(REVIEW_PART * 2 + 1)]
        parts = review_parts(rows)
        self.assertEqual([len(p) for p in parts], [6, 6, 5])
        self.assertTrue(all(fm['anchor'].endswith('a.py') for _, fm in parts[0]))
        for i in range(REVIEW_PART + 2):
            self.entry(f'k{i}', anchor='code:src/a.py', as_of=self.base)
        self.assertEqual(self.run_(T0), 'ok')
        self.change('src/a.py', 'R200: someone else changes a.py')
        self.assertTrue(self.run_(T0 + 20).startswith(f'marked {REVIEW_PART + 2}'))
        rs = sorted(self.reviews(), key=lambda i: i['title'])
        self.assertEqual(len(rs), 2)
        self.assertEqual([r['title'][-10:] for r in rs], ['(part 1/2)', '(part 2/2)'])
        self.assertTrue(all('Part ' in r['body'] and 'knowledge/k' in r['body'] for r in rs))
        self.assertEqual(sum(r['body'].count('- knowledge/k') for r in rs), REVIEW_PART + 2)
        self.assertIn('review open', self.run_(T0 + 30))
        self.assertEqual(len(self.reviews()), 2)

    def test_unused_entries_are_delete_candidates(self):
        """R6642 / R13311-1: an entry listed on >= UNUSED_MIN_ITEMS items and opened by none (review/Reflect
        instances left out) is a delete candidate however new it is (the 15-day age floor kept root-fix-check, listed
        on 35 items, out); its stale row says so, a non-stale one gets a row of its own once per UNUSED_DAYS."""
        from unittest import mock
        from brickyard import knowaudit
        from brickyard.control import knowstale
        k = knowstale.UNUSED_MIN_ITEMS
        self.entry('a', anchor='code:src/a.py', as_of=self.base)      # will go stale, unused
        self.entry('c', anchor='code:src/b.py', as_of=self.base)      # not stale, unused
        self.entry('u', anchor='code:src/b.py', as_of=self.base)      # used once
        self.entry('r', anchor='code:src/b.py', as_of=self.base)      # opened only by a review instance
        self.entry('f', anchor='code:src/b.py', as_of=self.base)      # listed on fewer items than the bar
        recs = [{'file': f'{i}.jsonl', 'item': f'R{i}', 'listed': ['a.md', 'c.md', 'u.md', 'r.md']
                 + (['f.md'] if i > 1 else []), 'used': ['u.md'] if i == 1 else []} for i in range(1, k + 1)]
        recs.append({'file': 'rv.jsonl', 'item': 'R99', 'listed': [], 'used': ['r.md']})
        view = {'items': {'R99': {'type': knowstale.REVIEW_TYPE}}}
        with mock.patch.object(knowaudit, 'usage', lambda *a, **kw: (recs, True)):
            self.assertEqual(knowstale.unused(self.f.dir, view, T0), {'a.md': k, 'c.md': k, 'r.md': k})
            self.assertEqual(knowstale.unused(self.f.dir, {'items': {}}, T0), {'a.md': k, 'c.md': k})
        with mock.patch.object(knowaudit, 'usage', lambda *a, **kw: ([], False)):
            self.assertEqual(self.run_(T0), 'ok')       # transcripts not all read: no candidates yet
        self.change('src/a.py', 'R200: someone else changes a.py')
        with mock.patch.object(knowaudit, 'usage', lambda *a, **kw: (recs, True)):
            self.assertTrue(self.run_(T0 + 20).startswith('marked 1'))
        rs = self.reviews()
        self.assertEqual(len(rs), 1)
        body = rs[0]['body']
        self.assertRegex(body, rf'knowledge/a\.md: \d+ commit.*; listed on {k} items in 30 days, opened on none: '
                               'delete it unless')
        self.assertRegex(body, rf'knowledge/c\.md: listed on {k} items')
        for n in ('u', 'f', 'r'):        # r: R99 is no review item on this board, so its open counts
            self.assertNotIn(f'knowledge/{n}.md', body)
        self.assertNotIn('archive', body)
        self.assertEqual(knowstale.listed_entries(body), ['a.md', 'c.md'])
        self.assertIn('knowledge: 2 entries to keep / rewrite / delete', rs[0]['title'])
        self.assertEqual(rs[0]['modify'], 'prompts')    # R16901: it and its fixes may correct a wrong rule
        self.assertIn('move candidate', body)
        # R18430: a number or conclusion is checked against the result it cites and other entries, not only code
        self.assertIn('the result file or card it cites, and the other entries and result files on the same '
                      'quantity', body)
        extra = knowstale.unused_extra({'c.md': k, 'a.md': k}, [], {'unused_seen': {'c.md': T0}}, T0 + 86400)
        self.assertEqual(extra, [('a.md', k)])          # c.md was listed a day ago: not again within 30 days
        self.assertEqual(knowstale.unused_extra({'c.md': k}, [], {'unused_seen': {'c.md': T0}}, T0 + 31 * 86400),
                         [('c.md', k)])

    def test_written_entries_are_called_up_once(self):
        """R13311-1: an entry written or changed (not only re-stamped) goes into the next review; the first pass
        only records what is there; what a review listed is taken as seen once it is over, so the reviewer's own
        rewrite calls up no new review; the result must name every listed entry."""
        from brickyard.control import knowstale
        self.entry('old', anchor='env:setup', expires='never', as_of='2026-11-01')
        self.assertEqual(self.run_(T0), 'ok')
        self.assertEqual(self.reviews(), [])
        self.entry('new', anchor='env:setup', expires='never', as_of='2026-11-01')
        self.assertIn('review posted', self.run_(T0 + 20))
        rs = self.reviews()
        self.assertEqual(len(rs), 1)
        self.assertRegex(rs[0]['body'], r'knowledge/new\.md: written or changed since the last pass')
        self.assertNotIn('knowledge/old.md', rs[0]['body'])
        self.assertEqual(knowstale.unnamed_entries(rs[0], {'explain': 'nothing'}), ['new.md'])
        self.assertEqual(knowstale.unnamed_entries(rs[0], {'explain': 'new.md: keep — read by every merge'}), [])
        self.assertEqual(knowstale.unnamed_entries({'type': 'other', 'body': rs[0]['body']}, {}), [])
        self.entry('new', anchor='env:setup', expires='never', as_of='2026-11-01', note='rewritten by the review')
        b = self.f.at(T0 + 30)
        b.claim(rs[0]['id'], 'scripts', 'w1')
        b.done(rs[0]['id'], 'w1', 'new.md: rewrite')
        far = T0 + 30 + self.DAY
        self.assertNotIn('review posted', self.run_(far))        # the review's own rewrite is no new write
        self.entry('old', anchor='env:setup', expires='never', as_of='2026-12-01')   # a stamp alone (as_of) is no change either
        self.assertNotIn('review posted', self.run_(far + 600))
        self.entry('old', anchor='env:setup', expires='never', as_of='2026-12-01', note='a new sentence')
        self.assertIn('review posted', self.run_(far + 1200))

    def test_other_memory_written_is_called_up_in_the_same_review(self):
        """R13573: a changed goal / direction line, a plan rule and a config go into the same keep / rewrite /
        delete review (one row each, the goal line quoted); the first pass only records; the result must name each;
        what the review listed is seen once it is over; an engine family also gets the shared rules and prefs."""
        from unittest import mock
        from brickyard.control import knowstale
        plan = os.path.join(self.f.dir, 'task_plan.md')
        text = self.read(plan)
        self.write(plan, text.replace('## Goal\n', '## Goal\nKeep the goal line.\n', 1)
                   if '## Goal\n' in text else text + '\n## Goal\nKeep the goal line.\n')
        cfg = os.path.join(self.tmp.name, 'config.toml')
        self.write(cfg, '[user]\nlanguage = "item"\n')
        env = mock.patch.dict(os.environ, {'AB_USER_CONFIG': cfg})
        env.start()
        self.addCleanup(env.stop)
        self.assertEqual(self.run_(T0), 'ok')
        self.assertEqual(self.reviews(), [])
        self.write(plan, self.read(plan) + '\n## Direction\n- Steps run twice, the stricter wins.\n')
        rule = os.path.join(self.f.dir, 'skills', 'jit', 'foo', 'RULE.md')
        os.makedirs(os.path.dirname(rule))
        self.write(rule, '---\nbrief: x\n---\nDo X.\n')
        os.makedirs(os.path.join(self.f.dir, '.brickyard'), exist_ok=True)
        self.write(os.path.join(self.f.dir, '.brickyard', 'guardrails.json'), '{}')
        self.assertIn('review posted', self.run_(T0 + 20))
        rs = self.reviews()
        self.assertEqual(len(rs), 1)
        body = rs[0]['body']
        self.assertIn('other memor', rs[0]['title'])
        self.assertIn('- memory: task_plan.md: 1 Goal / Direction line written', body)
        self.assertIn('    > - Steps run twice, the stricter wins.', body)
        self.assertNotIn('Keep the goal line.', body)
        self.assertIn('- memory: skills/jit/foo: ', body)
        self.assertIn('- memory: guardrails.json: ', body)
        self.assertNotIn('user-prefs', body.split('In the result')[0])       # not the engine family
        self.assertEqual(knowstale.unnamed_entries(rs[0], {'explain': 'task_plan.md: asked R9'}),
                         ['guardrails.json', 'skills/jit/foo'])
        self.assertEqual(knowstale.unnamed_entries(rs[0], {'explain': 'task_plan.md: asked R9; skills/jit/foo: '
                                                                      'delete; guardrails.json: keep'}), [])
        self.write(rule, '---\nbrief: x\n---\nDo X when Y.\n')      # the review's own rewrite
        b = self.f.at(T0 + 30)
        b.claim(rs[0]['id'], 'scripts', 'w1')
        b.done(rs[0]['id'], 'w1', 'skills/jit/foo: rewrite')
        far = T0 + 30 + self.DAY
        self.assertNotIn('review posted', self.run_(far))
        # the family that maintains the engine (its code repo holds the shared rules): those and the prefs too
        shared = os.path.join(self.code, 'prompts', 'brickyard', 'actionrules', 'jit', 'bar', 'RULE.md')
        os.makedirs(os.path.dirname(shared))
        self.write(shared, 'Shared.\n')
        self.write(cfg, '[user]\nlanguage = "zh"\n')
        self.assertIn('review posted', self.run_(far + 600))
        body = [r for r in self.reviews() if r['state'] == 'open'][0]['body']
        self.assertIn('- memory: actionrules/jit/bar: a rule every family shares', body)
        self.assertIn("it carries this card's `modify: prompts`", body)      # R16901: no "needs Allow changes"
        self.assertNotIn('one card per rule', body)       # R19046: the review changes a shared rule or prompt itself
        self.assertIn('RULE.md: change it in your worktree)', body)
        self.assertIn('- memory: user-prefs: ', body)

    def put(self, rel, text, subject):
        """A commit of the code repo that writes one file."""
        p = os.path.join(self.code, *rel.split('/'))
        os.makedirs(os.path.dirname(p), exist_ok=True)
        self.write(p, text)
        _git(self.code, 'add', '-A')
        _git(self.code, 'commit', '-q', '-m', subject)

    def test_a_prompt_is_called_up_when_the_code_it_depends_on_changes(self):
        """R16904 (R16888-8, R16888-9; R13913 took a wake out of the code and the rule about it kept naming it): a rule
        and a prompt in the program go into the review when a commit on the code they name touches a name they mention,
        with the rule's stale_if, though their text did not change. The program's prompts are recorded without a card
        the first time."""
        lib = 'def deliver(rec):\n    return rec\n\n\ndef other():\n    return 1\n'
        msg = ('@@ no\nclass: interface\nwatch: [#refuse, brickyard:src/lib/a.py#other]\n\n'
               '{i}: `claim_it` first, then close this card again\n')
        wake = 'from a import deliver\n\n\ndef point(r):\n    deliver(r)\n'
        self.put('prompts/brickyard/actionrules/jit/wake/RULE.md',
                 '---\nstale_if: no reconcile point wakes a worker any more\n'
                 'watch: [brickyard:src/lib, brickyard:src/lib/a.py#deliver]\n---\nGo on with that card.\n', 'rule')
        self.put('src/lib/a.py', lib, 'lib')
        self.put('src/lib/b.py', wake, 'the wake')
        self.put('src/brickyard/msg.py', 'def refuse(i):\n    return TEXT("no", i=i)\n', 'the program')
        self.put('prompts/brickyard/msg.prompts.md', msg, 'its words')
        self.assertEqual(self.run_(T0), 'ok')                                    # recorded, no card
        self.put('src/lib/b.py', wake.replace('    deliver', '    x = 1\n    deliver'), 'R7: no name it mentions')
        self.assertNotIn('review', self.run_(T0 + 20))
        self.put('src/lib/b.py', 'def point(r):\n    x = 1\n', 'R13913: no point wakes a worker')
        self.assertIn('review posted', self.run_(T0 + 40))

        def open_review():
            return next(r for r in self.reviews() if r['state'] == 'open')

        def close(at):
            rid, b = open_review()['id'], self.f.at(at)
            b.claim(rid, 'scripts', 'w1')
            b.done(rid, 'w1', 'done')
            return at + self.DAY
        body = open_review()['body']
        row = next(ln for ln in body.splitlines() if ln.startswith('- memory: actionrules/jit/wake: '))
        for part in ('its text did not change, the code it depends on did: 1 commit(s)', 'names changed: deliver',
                     'stale_if: no reconcile point wakes a worker any more'):
            self.assertIn(part, row)
        self.assertNotIn('msg.prompts.md#no: ', body)
        t = close(T0 + 60)
        self.assertNotIn('review', self.run_(t))                                # listed once
        # the words of the prompt: its text changed, the code did not
        self.put('prompts/brickyard/msg.prompts.md', msg.replace('first, then', 'before you'), 'R8: words')
        self.assertIn('review posted', self.run_(t + 20))
        self.assertIn('- memory: prompts/brickyard/msg.prompts.md#no: a prompt the program puts together, written or '
                      'changed since the last pass; class: interface (', open_review()['body'])
        t = close(t + 40)
        self.assertNotIn('review', self.run_(t))
        self.put('src/lib/a.py', lib.replace('def other():', 'def other(claim_it):'), 'R9: its code')
        self.assertIn('review posted', self.run_(t + 20))
        body = open_review()['body']
        self.assertIn('names changed: claim_it', body)
        self.assertNotIn('- memory: actionrules/jit/wake', body)

    def test_the_words_of_a_program_file_in_its_text_file(self):
        """R17242 (R17209-2): each section of a `<file>.prompts.md` goes into the review when its words change, when the
        function that gives it or other code it names changes a name it mentions, and, unless it only says how the
        program is used, when a new model runs. The move there from the program calls up nothing."""
        from brickyard.control import knowstale, memreview
        T = 'prompts/brickyard/msg.prompts.md'
        msg = 'def refuse(i, claim_it):\n    return TEXT("no", i=i)\n'
        text = ('@@ no\nclass: habit\nwatch: [#refuse, brickyard:src/lib/a.py#other]\n\n{i}: `claim_it` first\n\n'
                '@@ how\nclass: interface\nwatch: [#refuse]\n\nclose it with `ab done`\n')
        self.put('prompts/brickyard/actionrules/jit/x/RULE.md', '---\nwatch: none (x)\nclass: interface\n---\nGo on.\n', 'r')
        self.put('src/lib/a.py', 'def other():\n    return 1\n', 'lib')
        self.put('src/brickyard/msg.py', msg, 'the program')
        self.put(T, text, 'its words')
        self.assertEqual(self.run_(T0), 'ok')                                    # recorded, no card
        t = T0

        def listed(at):
            """The program's prompts the review posted at `at` lists; it is closed after."""
            self.assertIn('review posted', self.run_(at))
            r, b = next(r for r in self.reviews() if r['state'] == 'open'), self.f.at(at + 5)
            b.claim(r['id'], 'scripts', 'w1')
            b.done(r['id'], 'w1', 'done')
            return [n for n in knowstale.listed_entries(r['body']) if '#' in n]
        for path, new in ((T, text.replace('first', 'now')),                                        # its words
                          ('src/brickyard/msg.py', msg.replace('i, claim_it', 'i')),              # its function
                          ('src/lib/a.py', 'def other(x):\n    return 1\n')):                        # the rest
            t += self.DAY + 60
            self.put(path, new, 'R7: x')
            self.assertEqual(listed(t), [T + '#no'], path)
        self.ran(t + 20, 'claude-a-5')
        t += self.DAY + 60
        from unittest import mock
        from brickyard import famcount
        with mock.patch.object(famcount, 'peer_models', lambda d, since: ({}, [])):
            self.assertEqual(listed(t), [T + '#no'])
        # the state of a daemon that knew them among the code: the new names are taken as seen, a changed rule is not
        st = {'mem_program': True, 'mem_seen': {'src/brickyard/msg.py#refuse': 'a', 'actionrules/jit/x': 'b'}}
        sigs = {T + '#no': 'c', 'actionrules/jit/x': 'd'}
        self.assertEqual(memreview.take_as_seen(st, sigs), {T + '#no'})
        self.assertEqual(knowstale.written_entries(st, sigs, (), 'mem_seen', 'mem_reviewing'), ['actionrules/jit/x'])
        self.assertEqual(memreview.take_as_seen(st, {T + '#later': 'e'}), set())
        # R18242: that of one that knew them as text files next to the program: only the names change, nothing is listed
        old = 'src/brickyard/msg.prompts.md#no'
        st = {'mem_program': 2, 'mem_seen': {old: 'a', 'actionrules/jit/x': 'b'}, 'mem_model': {old: ['m']}}
        self.assertEqual(memreview.take_as_seen(st, {T + '#no': 'a', 'actionrules/jit/x': 'b'}), set())
        self.assertEqual(st, {'mem_program': memreview.FORM, 'mem_seen': {T + '#no': 'a', 'actionrules/jit/x': 'b'},
                              'mem_model': {T + '#no': ['m']}})

    def ran(self, t, model, inst='abcdef12-3456'):
        """A card an instance on `model` worked."""
        b = self.f.at(t)
        i = _id(b.post('request', 'scripts', 'user', 'work'))
        b.claim(i, 'scripts', inst)
        b.ran(i, inst, model, 'medium')
        b.done(i, inst, 'done')

    def test_a_new_model_calls_up_the_prompts_by_class(self):
        """R17239 (R17209-7): the models in use are all new at the first pass; after that only one not seen before
        calls the rules up again, though nothing else moved; a rule that only says how the program is used is not
        listed, one without a class is; `<synthetic>` is no model; the shared rules count every family's models."""
        from unittest import mock
        from brickyard import famcount

        def rule(top, name, cls):
            p = os.path.join(top, 'jit', name, 'RULE.md')
            os.makedirs(os.path.dirname(p))
            self.write(p, f'---\nbrief: x\nwatch: none (a test)\n{cls}---\nDo {name}.\n')
            return p
        own = os.path.join(self.f.dir, 'skills')
        rule(own, 'how', 'class: interface\n')
        rule(own, 'slip', 'class: habit\n')
        rule(own, 'mix', 'class:\n  - wish: never push\n  - interface: the rest\n')
        bare = rule(own, 'bare', '')
        pol = {'plan_knowledge_every': 10}
        self.ran(T0 - 60, 'claude-a-5')

        def open_review():
            got = [r for r in self.reviews() if r['state'] == 'open']
            self.assertEqual(len(got), 1)
            return got[0]

        def listed(body):
            from brickyard.control import knowstale
            return knowstale.listed_entries(body)

        def close(at):
            rid, b = open_review()['id'], self.f.at(at)
            b.claim(rid, 'scripts', 'w1')
            b.done(rid, 'w1', 'done')
            return at + self.DAY
        self.assertIn('review posted', self.run_(T0, **pol))            # the stock, for the model in use now
        body = open_review()['body']
        self.assertEqual(listed(body), ['skills/jit/bare', 'skills/jit/mix', 'skills/jit/slip'])
        self.assertIn('a model runs that did not run before: claude-a-5 (in use in the last 30 days: claude-a-5); '
                      'class: habit', body)
        self.assertIn('class: wish (never push), interface (the rest)', body)
        self.assertIn('it has no `class:` line: add one', body)
        self.assertIn('delete it only when none would', body)
        self.assertIn('whether to make it a check in the program', body)
        t = close(T0 + 60)
        self.write(bare, self.read(bare).replace('watch:', 'class: interface\nwatch:'))     # labelling is no new text
        self.assertNotIn('review', self.run_(t, **pol))
        self.ran(t + 10, '<synthetic>', 'w7')
        self.assertEqual(self.run_(t + 20, **pol), 'same')
        self.ran(t + 30, 'claude-b-6', 'w8')
        self.assertIn('review posted', self.run_(t + 40, **pol))
        body = open_review()['body']
        self.assertEqual(listed(body), ['skills/jit/mix', 'skills/jit/slip'])
        self.assertIn('claude-b-6 (in use in the last 30 days: claude-a-5, claude-b-6)', body)
        t = close(t + 60)
        self.assertNotIn('review', self.run_(t, **pol))
        # the family that keeps the shared rules: another family's model calls those up, not this family's own
        shared = os.path.join(self.code, 'prompts', 'brickyard', 'actionrules')
        rule(shared, 'bar', 'class: habit\n')
        with mock.patch.object(famcount, 'peer_models', lambda d, since: ({'b': {'claude-a-5': t}}, ['c'])):
            self.assertIn('review posted', self.run_(t + 20, **pol))
            body = open_review()['body']
            self.assertIn('- memory: actionrules/jit/bar: a rule every family shares, written or changed', body)
            self.assertNotIn('a model runs that did not run before:', body)         # c is waited for
            t = close(t + 40)
            self.assertIn('review posted', self.run_(t, **pol))                     # ... but not for ever
        body = open_review()['body']
        self.assertIn('not known for c, whose board did not answer', body)
        t = close(t + 40)
        with mock.patch.object(famcount, 'peer_models', lambda d, since: ({'b': {'claude-c-7': t}}, [])):
            self.assertIn('review posted', self.run_(t, **pol))
        body = open_review()['body']
        self.assertEqual(listed(body), ['actionrules/jit/bar'])
        self.assertIn('claude-c-7 (in use', body)

    def test_lint_names_a_family_rule_without_watch(self):
        from brickyard.control import memreview
        for n, line in (('a', ''), ('b', 'watch: none (a habit of search)\n'),
                        ('c', 'watch: [code:src/a.py, nope:x]\n')):
            p = os.path.join(self.f.dir, 'skills', 'jit', n, 'RULE.md')
            os.makedirs(os.path.dirname(p))
            self.write(p, f'---\nbrief: x\nclass: wish\n{line}---\nDo X.\n')
        got = memreview.unwatched(self.f.dir)
        self.assertEqual(len(got), 2, got)
        self.assertIn('skills/jit/a: no `watch:` line', got[0])
        self.assertIn('"nope:x" names no repo', got[1])
        for line, said in (('', 'no `class:` line'), ('class: rule\n', 'not one of interface, wish, habit')):
            self.write(p, f'---\nbrief: x\nwatch: none (x)\n{line}---\nDo X.\n')
            got = memreview.unwatched(self.f.dir)
            self.assertEqual(len(got), 2, got)
            self.assertIn(said, got[1])

    def test_head_move_recomputes_only_entries_whose_paths_it_touched(self):
        """R3342: a new HEAD alone (every merge) no longer recomputes every entry (~30 s in a daemon tick): only
        the ones a commit since their cached HEAD touched."""
        from unittest import mock
        from brickyard.control import knowstale
        self.entry('a', anchor='code:src/a.py', as_of=self.base)
        self.entry('b', anchor='code:src/b.py', as_of=self.base)
        self.assertEqual(self.run_(T0), 'ok')
        real, seen = knowstale.code_reason, []

        def spy(fm, *a):
            seen.append(fm.get('anchor'))
            return real(fm, *a)
        with mock.patch.object(knowstale, 'code_reason', spy):
            self.change('src/b.py', 'R300: b only')
            self.assertTrue(self.run_(T0 + 10).startswith('marked 1'))
            self.assertEqual(seen, ['code:src/b.py'])
            self.assertIn('R300', self.fm('b')['stale'])
            del seen[:]
            self.change('src/a.py', 'R301: a only')
            self.assertTrue(self.run_(T0 + 20).startswith('marked 1'))
            self.assertEqual(seen, ['code:src/a.py'])
            del seen[:]
            self.run_(T0 + 30)
            self.assertEqual(seen, [])                  # nothing moved: no git log per entry

    def test_head_move_scans_only_new_commits_and_skips_plain_watch(self):
        """R3501: a moved HEAD looks at old..new only (not as_of..HEAD again); a commit on a plain watch path
        without the anchor's file sends no entry to git at all."""
        from unittest import mock
        from brickyard.control import knowstale
        self.entry('a', anchor='code:src/a.py', watch='[code:src/b.py]', as_of=self.base)
        self.change('src/a.py', 'R100: own change before the first check')
        self.assertEqual(self.run_(T0), 'ok')
        real, seen, logs = knowstale.code_reason, [], []
        real_git = knowstale._git

        def spy(fm, *a):
            seen.append(a[2] if len(a) > 2 else None)
            return real(fm, *a)

        def git(args, cwd):
            if args[0] == 'log':
                logs.append(args)
            return real_git(args, cwd)
        with mock.patch.object(knowstale, 'code_reason', spy), mock.patch.object(knowstale, '_git', git):
            self.change('src/b.py', 'R300: watch path alone')
            self.assertEqual(self.run_(T0 + 10), 'ok')
            self.assertEqual(seen, [])                  # plain watch alone: the cached '' stands
            old = _git(self.code, 'rev-parse', 'HEAD')
            self.change('src/a.py', 'R301: the anchor')
            del logs[:]
            self.assertTrue(self.run_(T0 + 20).startswith('marked 1'))
            self.assertEqual(seen, [{'code': old}])     # only old..new
            self.assertTrue(any(f'{old}..' in ' '.join(a) for a in logs), logs)
            self.assertFalse(any(f'{self.base}..' in ' '.join(a) for a in logs), logs)
        stale = self.fm('a')['stale']
        self.assertIn('1 commit(s) on code:src/a.py, code:src/b.py since ' + self.base, stale)
        self.assertIn('R301', stale)

    def test_symbol_git_show_runs_once_per_commit_and_file(self):
        """R3501: entries watching symbols of the same file share the git show of each commit (and later checks
        reuse it)."""
        from unittest import mock
        from brickyard.control import knowstale
        base = self.commit_file('src/a.py', 'def f():\n    return 1\n\n\ndef g():\n    return 1\n', 'R1: defs')
        self.entry('f', anchor='code:src/a.py#f', as_of=base)
        self.entry('g', anchor='code:src/a.py#g', as_of=base)
        self.entry('fg', anchor='code:src/b.py', watch='[code:src/a.py#f, code:src/a.py#g]', as_of=base)
        sha = self.commit_file('src/a.py', 'def f():\n    return 1\n\n\ndef g():\n    return 1\n\nq = 1\n', 'R200: neither')
        real_git, shows = knowstale._git, []

        def git(args, cwd):
            if args[0] == 'show' and ':' in args[-1]:
                shows.append(args[-1])
            return real_git(args, cwd)
        with mock.patch.object(knowstale, '_git', git):
            self.assertEqual(self.run_(T0), 'ok')
            self.assertEqual(sorted(shows), sorted([f'{sha}^:src/a.py', f'{sha}:src/a.py']))
            del shows[:]
            self.entry('f2', anchor='code:src/a.py#f', as_of=base)   # a new entry, same commit: no git show
            self.assertEqual(self.run_(T0 + 10), 'review posted')    # R13311-1: a new entry is called up
            self.assertEqual(shows, [])

    def test_fragment_anchor_not_found_goes_stale_with_its_file(self):
        """R442/R1488: a `path#symbol` the symbol finder cannot find on either side ages by the file."""
        self.entry('frag', anchor='code:src/a.py#f', as_of=self.base)
        self.entry('colon', anchor='code:src/a.py:g', as_of=self.base)
        self.entry('other', anchor='code:src/b.py#f', as_of=self.base)
        self.assertEqual(self.run_(T0), 'ok')
        self.change('src/a.py', 'R200: a.py changes')
        self.assertTrue(self.run_(T0 + 10).startswith('marked 2'))
        self.assertIn('code:src/a.py since', self.fm('frag')['stale'])
        self.assertIn('stale', self.fm('colon'))
        self.assertNotIn('stale', self.fm('other'))

    def commit_file(self, path, text, msg):
        self.write(os.path.join(self.code, path), text)
        _git(self.code, 'add', '-A')
        _git(self.code, 'commit', '-q', '-m', msg)
        return _git(self.code, 'rev-parse', '--short', 'HEAD')

    def test_git_log_error_is_unknown_not_unchanged(self):
        """R13889 (audit 1): a failing `git log` is "can't tell": no '' reason, nothing cached, an existing mark kept."""
        from unittest import mock
        from brickyard.control import knowstale
        self.entry('a', anchor='code:src/a.py', as_of=self.base)
        self.change('src/a.py', 'R200: a changes')
        self.assertTrue(self.run_(T0).startswith('marked 1'))
        real_git = knowstale._git

        def git(args, cwd):
            return (128, 'fatal: broken') if args[0] == 'log' else real_git(args, cwd)
        fm = {'anchor': 'code:src/a.py', 'as_of': self.base, 'title': 't', 'cites': 'R100'}
        heads = {'code': _git(self.code, 'rev-parse', 'HEAD')}
        cache = {}
        with mock.patch.object(knowstale, '_git', git):
            self.assertIsNone(knowstale.code_reason(fm, {'code': self.code}, heads))
            self.assertIsNone(knowstale.entry_reason(fm, {'code': self.code}, {}, '2020-01-01', heads, cache, 'x.md'))
            self.assertEqual(cache, {})
            self.change('src/a.py', 'R201: a again')     # HEAD moves: the cached reason is looked at again
            self.run_(T0 + 10)
        self.assertIn('R200', self.fm('a').get('stale', ''))     # the mark is not cleared by a git error

    def test_repo_name_case_does_not_matter(self):
        """R13889 (audit 9): `Code:src/a.py` and `code:src/a.py` both find a repo registered as `Code`."""
        from brickyard.control import knowstale
        self.change('src/a.py', 'R200: a changes')
        heads = {'Code': _git(self.code, 'rev-parse', 'HEAD')}
        for anchor in ('Code:src/a.py', 'code:src/a.py'):
            fm = {'anchor': anchor, 'as_of': self.base, 'title': 't', 'cites': 'R100'}
            r = knowstale.code_reason(fm, {'Code': self.code}, heads)
            self.assertTrue(r and 'R200' in r, (anchor, r))
            self.assertEqual(knowstale.restamp_value(fm, {'Code': self.code}, heads, '2020-01-01'),
                             heads['Code'][:10])

    def test_date_as_of_counts_commits_of_that_day(self):
        """R13889 (audit 21): as_of `YYYY-MM-DD` counts from the start of that day, not its end."""
        from brickyard.control import knowstale
        t = datetime(2030, 1, 5, 12, 0).timestamp()
        with open(os.path.join(self.code, 'src', 'a.py'), 'a', encoding='utf-8') as fh:
            fh.write('z = 2\n')
        d = f'@{int(t)} +0000'
        r = subprocess.run(['git', '-C', self.code, 'commit', '-q', '-am', 'R200: noon that day'], capture_output=True,
                           text=True, stdin=subprocess.DEVNULL,
                           env=dict(os.environ, GIT_AUTHOR_DATE=d, GIT_COMMITTER_DATE=d))
        self.assertEqual(r.returncode, 0, r.stderr)
        fm = {'anchor': 'code:src/a.py', 'as_of': _day(t), 'title': 't', 'cites': 'R100'}
        reason = knowstale.code_reason(fm, {'code': self.code}, {'code': _git(self.code, 'rev-parse', 'HEAD')})
        self.assertIn('R200', reason)

    def test_symbol_anchor_goes_stale_only_when_its_symbol_changes(self):
        """R1488: a commit on the file that leaves the symbol's text alone does not count; one that changes it does."""
        base = self.commit_file('src/a.py', 'def f():\n    return 1\n\n\ndef g():\n    return 1\n\nX = {1: 2}\n', 'R1: defs')
        self.write(os.path.join(self.code, 'src', 'app.js'), 'function mcp() {\n  return 1;\n}\nconst toast = () => 1;\n')
        base = self.commit_file('src/app.js', 'function mcp() {\n  return 1;\n}\nconst toast = () => 1;\n', 'R2: js')
        self.entry('f', anchor='code:src/a.py#f', as_of=base)
        self.entry('g', anchor='code:src/a.py#g', as_of=base)
        self.entry('x', anchor='code:src/a.py#X', as_of=base)
        self.entry('mcp', anchor='code:src/app.js#mcp', as_of=base)
        self.entry('toast', anchor='code:src/app.js#toast', as_of=base)
        self.commit_file('src/a.py', 'def f():\n    return 1\n\n\ndef g():\n    return 2\n\nX = {1: 2}\n', 'R200: g only')
        self.commit_file('src/app.js', 'function mcp() {\n  return 2;\n}\nconst toast = () => 1;\n', 'R201: mcp only')
        out = self.run_(T0)
        self.assertTrue(out.startswith('marked 2'), out)
        self.assertIn('R200', self.fm('g')['stale'])
        self.assertIn('R201', self.fm('mcp')['stale'])
        for n in ('f', 'x', 'toast'):
            self.assertNotIn('stale', self.fm(n), n)
        self.commit_file('src/a.py', 'def f():\n    return 1\n\n\ndef g():\n    return 2\n\nX = {1: 3}\n', 'R202: X')
        self.assertTrue(self.run_(T0 + 10).startswith('marked 1'))
        self.assertIn('R202', self.fm('x')['stale'])
        self.assertNotIn('stale', self.fm('f'))

    def test_class_qualified_symbol_watches_its_own_class(self):
        """R14001: `#B.m` is B's m, not the m of an earlier class A in the same file."""
        src = 'class A:\n    def m(self):\n        return 1\n\n\nclass B:\n    def m(self):\n        return 2\n'
        base = self.commit_file('src/a.py', src, 'R1: classes')
        self.entry('bm', anchor='code:src/a.py#B.m', as_of=base)
        self.entry('am', anchor='code:src/a.py#A.m', as_of=base)
        self.commit_file('src/a.py', src.replace('return 2', 'return 3'), 'R200: B.m only')
        out = self.run_(T0)
        self.assertTrue(out.startswith('marked 1'), out)
        self.assertIn('R200', self.fm('bm')['stale'])
        self.assertNotIn('stale', self.fm('am'))

    def test_plain_watch_counts_only_with_the_anchor_file(self):
        """R1488: a watch path alone does not age an entry with a code anchor; with the anchor's file in the same
        commit it does; a watch `path#symbol` counts by its symbol; a non-code anchor keeps watch as before."""
        base = self.commit_file('src/c.py', 'def h():\n    return 1\n\n\ndef k():\n    return 1\n', 'R1: c')
        self.entry('w', anchor='code:src/a.py', watch='[code:src/b.py]', as_of=base)
        self.entry('ws', anchor='code:src/a.py#nope', watch='[code:src/c.py#h]', as_of=base)
        self.entry('tool', anchor='tool:git', watch='[code:src/b.py]', as_of='2020-01-01')
        self.change('src/b.py', 'R200: b alone')
        self.commit_file('src/c.py', 'def h():\n    return 1\n\n\ndef k():\n    return 2\n', 'R201: c.k only')
        out = self.run_(T0)
        self.assertTrue(out.startswith('marked 1'), out)
        self.assertIn('stale', self.fm('tool'))
        self.assertNotIn('stale', self.fm('w'))
        self.assertNotIn('stale', self.fm('ws'))
        self.commit_file('src/c.py', 'def h():\n    return 2\n\n\ndef k():\n    return 2\n', 'R202: c.h')
        self.assertTrue(self.run_(T0 + 10).startswith('marked 1'))
        self.assertIn('R202', self.fm('ws')['stale'])
        with open(os.path.join(self.code, 'src', 'a.py'), 'a', encoding='utf-8') as fh:
            fh.write('q = 1\n')
        self.change('src/b.py', 'R203: a and b together')
        self.assertTrue(self.run_(T0 + 20).startswith('marked 1'))
        self.assertIn('R203', self.fm('w')['stale'])

    def test_old_file_level_mark_is_cleared(self):
        """R1488: a code mark the current rule no longer gives is removed; expires marks stay. R11095-3: marks an
        older reconcile wrote into the files move to the runtime marks in one commit."""
        base = self.commit_file('src/a.py', 'def f():\n    return 1\n\n\ndef g():\n    return 1\n', 'R1: defs')
        self.commit_file('src/a.py', 'def f():\n    return 1\n\n\ndef g():\n    return 2\n', 'R200: g only')
        self.entry('f', anchor='code:src/a.py#f', as_of=base, stale='"1 commit(s) on code:src/a.py since x: first y"',
                   stale_since=_day(T0))
        self.entry('e', anchor='user:x', expires='never', stale='"expires 2020-01-01 passed"', stale_since=_day(T0))
        out = self.run_(T0)
        self.assertIn('cleared 1', out)
        self.assertNotIn('stale', self.fm('f'))
        self.assertNotIn('stale_since', self.fm('f'))
        self.assertIn('stale', self.fm('e'))
        self.assertNotIn('stale', self.file_fm('e'))
        self.assertEqual(_git(self.f.dir, 'status', '--porcelain', '--', 'knowledge'), '')
        self.assertIn('old header lines moved into git, entries: 2', _git(self.f.dir, 'log', '-1', '--format=%s'))

    def test_stale_command_reports_without_writing(self):
        from brickyard import plan as pl
        import io
        from contextlib import redirect_stdout
        self.entry('a', anchor='code:src/a.py', as_of=self.base)
        self.entry('b', anchor='code:src/b.py', as_of=self.base)
        self.change('src/a.py', 'R200: change')
        buf = io.StringIO()
        with redirect_stdout(buf):
            self.assertEqual(pl.knowledge_main(['stale', self.f.dir]), 0)
        self.assertIn('knowledge/a.md\tSTALE 1 commit(s)', buf.getvalue())
        self.assertIn('1 of 2 entries stale', buf.getvalue())
        self.assertNotIn('stale', self.fm('a'))

    def test_watch_path_and_date_as_of(self):
        self.entry('w', anchor='tool:git', as_of='2020-01-01', watch='[code:src/b.py]')
        self.change('src/b.py', 'R300: b moves')
        self.assertTrue(self.run_(T0).startswith('marked 1'))
        self.assertIn('code:src/b.py', self.fm('w')['stale'])

    def test_expires_and_until(self):
        b = self.f.at(T0)
        rid = _id(b.post('request', 'scripts', 'user', 'temp workaround'))
        self.entry('exp', anchor='user:habits', expires=_day(T0 - 2 * self.DAY))
        self.entry('never', anchor='env:windows', expires='never')
        self.entry('until', anchor='tool:git', until=rid)
        self.assertTrue(self.run_(T0).startswith('marked 1'))
        self.assertIn('expires', self.fm('exp')['stale'])
        self.assertNotIn('stale', self.fm('until'))
        b.claim(rid, 'scripts', 'w1')
        b.done(rid, 'w1', 'gone')
        self.assertTrue(self.run_(T0 + 10).startswith('marked 1'))
        self.assertIn(f'until {rid}', self.fm('until')['stale'])
        self.assertNotIn('stale', self.fm('never'))

    def test_old_header_lines_move_into_git_and_call_nothing_up(self):
        """R17953: evidence / as_of go out of every file in one commit; the mark, the own change and what the review
        state knows stay as they were; an entry someone is writing waits."""
        from brickyard import knowledge as kn
        from brickyard.control import knowstale
        texts = {
            'own': f'---\ntitle: own\nevidence: R100 (x)\nanchor: code:src/a.py\nas_of: {self.base}\n---\nbody\n',
            'other': f'---\ntitle: other\nevidence: [R5]\nanchor: code:src\nas_of: {self.base}\n---\nbody\n',
            'env': '---\ntitle: env\nevidence: R9, _scratch/r9.json\nanchor: env:x\nexpires: never\nas_of: 2026-01-01\n---\n1.7 s\n',
            'busy': '---\ntitle: busy\nevidence: R6\nanchor: env:y\nexpires: never\nas_of: 2026-01-01\n---\nbody\n'}
        for n, t in texts.items():
            self.write(os.path.join(self.kd, n + '.md'), t)
        _git(self.f.dir, 'add', '-A', 'knowledge')
        _git(self.f.dir, 'commit', '-q', '-m', 'R77: entries')
        self.write(os.path.join(self.kd, 'busy.md'), texts['busy'] + 'half a sen')
        self.change('src/a.py', 'R100: the change own.md is about')
        kd, st = self.kd, {'seen': {n + '.md': knowstale._old_sig(t) for n, t in texts.items()}}
        st['seen']['busy.md'] = knowstale._old_sig(texts['busy'] + 'half a sen')
        marks = {'stale': {}, 'stamp': {}}
        self.assertEqual(knowstale._move_headers(kd, self.f.dir, st, marks, '2026-12-16'), 3)
        for n in ('own', 'other', 'env'):
            self.assertFalse({'evidence', 'as_of'} & set(self.file_fm(n)), n)
        self.assertEqual(self.read(os.path.join(kd, 'own.md')), '---\ntitle: own\nanchor: code:src/a.py\n---\nbody\n')
        self.assertTrue(self.read(os.path.join(kd, 'env.md')).endswith('1.7 s\n\nSources: R9, _scratch/r9.json\n'))
        self.assertIn('half a sen', self.read(os.path.join(kd, 'busy.md')))
        self.assertEqual(self.file_fm('busy')['evidence'], 'R6')
        log = kn.checks(kd)
        self.assertEqual((log['own.md']['as_of'], log['own.md']['ids']), (self.base, ['R77', 'R100']))
        self.assertEqual(self.fm('busy')['as_of'], '2026-01-01')
        self.assertEqual(knowstale.written_entries(st, knowstale.entry_sigs(kd)), [])
        self.assertEqual(knowstale._move_headers(kd, self.f.dir, st, marks, '2026-12-16'), 0)
        out = self.run_(T0)
        self.assertIn('marked 1', out)                  # other.md; own.md's own change (R100) still does not count
        self.assertNotIn('stale', self.fm('own'))

    def test_stamp_clears_the_mark(self):
        from brickyard import plan as pl
        self.entry('a', anchor='code:src/a.py', as_of=self.base)
        self.change('src/a.py', 'R200: change')
        self.run_(T0)
        self.assertIn('stale', self.fm('a'))
        self.assertTrue(any('stale' in w for w in pl.knowledge_warnings(self.kd, self.f.dir)))
        self.assertEqual(pl.knowledge_main(['stamp', self.f.dir, 'knowledge/a.md']), 0)
        self.assertFalse(any('stale' in w for w in pl.knowledge_warnings(self.kd, self.f.dir)))
        fm = self.fm('a')
        self.assertNotIn('stale', fm)
        self.assertNotIn('stale_since', fm)
        self.assertEqual(fm['as_of'], _git(self.code, 'rev-parse', '--short', 'HEAD'))
        self.assertEqual(self.run_(T0 + 10), 'ok')

    def test_stale_entry_is_never_deleted_by_age(self):
        """R13311-1: a stale entry waits for the review however long; only the review deletes."""
        self.entry('old', anchor='user:x', expires='never', stale='"was stale"', stale_since=_day(T0 - 30 * self.DAY))
        out = self.run_(T0)
        self.assertNotIn('deleted', out)
        self.assertTrue(os.path.exists(os.path.join(self.kd, 'old.md')))
        self.assertIn('knowledge/old.md: was stale', self.reviews()[0]['body'])

    def test_throttle_and_review_cooldown(self):
        self.entry('a', anchor='code:src/a.py', as_of=self.base)
        self.assertEqual(self.run_(T0, plan_knowledge_every=300), 'ok')
        self.assertEqual(self.run_(T0 + 100, plan_knowledge_every=300), 'wait')
        self.change('src/a.py', 'R200: change')
        self.assertTrue(self.run_(T0 + 400).startswith('marked 1'))
        r = self.reviews()[0]
        self.f.board.claim(r['id'], 'scripts', 'w1')
        self.f.at(T0 + 500).done(r['id'], 'w1', 'kept for now')
        self.assertIn('review cooldown', self.run_(T0 + 600))
        self.assertIn('review posted', self.run_(T0 + 600 + 6 * 3600))

    def test_check_runs_only_when_a_head_an_entry_or_the_day_moved(self):
        """R10660: past the throttle, a pass with every repo HEAD, every knowledge/ file, the day and the review gate
        as the last pass left them is skipped ('same', no git log); any of them moving runs it again."""
        from unittest import mock
        from brickyard.control import knowstale
        every = {'plan_knowledge_every': 300}
        self.entry('a', anchor='code:src/a.py', as_of=self.base)
        self.assertEqual(self.run_(T0, **every), 'ok')
        real_git, logs = knowstale._git, []

        def git(args, cwd):
            if args[0] == 'log':
                logs.append(args)
            return real_git(args, cwd)
        with mock.patch.object(knowstale, '_git', git):
            self.assertEqual(self.run_(T0 + 400, **every), 'same')
        self.assertEqual(logs, [])
        self.change('src/a.py', 'R200: change')                       # the code repo's HEAD moved
        self.assertTrue(self.run_(T0 + 800, **every).startswith('marked 1'))
        self.assertNotEqual(self.run_(T0 + 1200, **every), 'same')  # the review it posted moved the gate
        self.assertEqual(self.run_(T0 + 1600, **every), 'same')
        self.entry('b', commit=False, anchor='user:x', expires='never')   # a knowledge/ file changed
        self.assertNotEqual(self.run_(T0 + 2000, **every), 'same')
        self.assertEqual(self.run_(T0 + 2400, **every), 'same')
        self.assertNotEqual(self.run_(T0 + self.DAY, **every), 'same')   # a new day (expires:, delete age)
        self.assertNotEqual(self.run_(T0 + self.DAY + 1, **{'plan_knowledge_every': 0}), 'same')   # 0: every time

    def test_new_check_code_runs_after_an_old_process_passed_on_its_commit(self):
        """R17953: the daemon still on the old code passes once more after the new code is checked out, so the engine
        HEAD it stores is the new one; the restarted daemon (other check code) must still make its first pass."""
        from unittest import mock
        from brickyard.control import knowstale
        every = {'plan_knowledge_every': 300}
        self.entry('a', anchor='code:src/a.py', as_of=self.base)
        with mock.patch.object(knowstale, 'CODE', 'old', create=True):
            self.assertEqual(self.run_(T0, **every), 'ok')
            self.assertEqual(self.run_(T0 + 400, **every), 'same')
        self.assertNotEqual(self.run_(T0 + 800, **every), 'same')
        self.assertEqual(self.run_(T0 + 1200, **every), 'same')

    def test_user_entry_cross_checked_against_same_topic_code_entry(self):
        """R1491: a user:/env:/tool: entry never goes stale by a commit; a new code entry on its topic is put next
        to it in a review (even with nothing stale), once per pairing; a rewrite makes the pairing new again."""
        def put(name, fm, body):
            self.write(os.path.join(self.kd, name + '.md'), f'---\n{fm}---\n{body}\n')
        put('sizing', 'title: Keep claim ETA estimates small, minutes not thirty\nanchor: user:habits\nexpires: never\n',
            'Pick a small eta estimate at claim time; padding defeats the stuck detection.')
        put('other', f'title: Merge queue bisect\nanchor: code:src/b.py\nas_of: {self.base}\n', 'Bisect failing tests.')
        self.assertEqual(self.run_(T0), 'ok')                  # no code entry on that topic yet
        put('threshold', f'title: ETA no estimate needed at claim, one thirty minute threshold\nanchor: code:src/a.py\n'
                         f'as_of: {self.base}\n', 'No eta estimate at claim; stuck after twice the threshold.')
        self.assertIn('review posted', self.run_(T0 + 10))
        r = self.reviews()[0]
        self.assertIn('cross-check', r['title'])
        self.assertNotIn('stale entr', r['title'])
        self.assertIn('knowledge/sizing.md', r['body'])
        self.assertIn('vs knowledge/threshold.md', r['body'])
        self.assertNotIn('vs knowledge/other.md', r['body'])
        self.f.board.claim(r['id'], 'scripts', 'w1')
        self.f.at(T0 + 20).done(r['id'], 'w1', 'agree')
        self.assertEqual(self.run_(T0 + 30 + 7 * 3600), 'ok')   # that pairing was listed already
        put('sizing', 'title: Keep claim ETA estimates small, minutes not thirty\nanchor: user:habits\nexpires: never\n',
            'Pick a small eta estimate at claim time; rewritten.')
        self.assertIn('review posted', self.run_(T0 + 40 + 7 * 3600))

    def test_cross_pairs_scored_only_when_entries_change_or_a_review_posts(self):
        """R3634: cross_pairs (~3 s on 116 entries) ran on every check; now only when an entry file changed, or to
        write the review that is really posted (not while one is open)."""
        from unittest import mock
        from brickyard import knowhints
        def put(name, fm, body):
            self.write(os.path.join(self.kd, name + '.md'), f'---\n{fm}---\n{body}\n')
        put('sizing', 'title: Keep claim ETA estimates small, minutes not thirty\nanchor: user:habits\nexpires: never\n',
            'Pick a small eta estimate at claim time; padding defeats the stuck detection.')
        real, calls = knowhints.cross_pairs, []

        def spy(*a, **k):
            calls.append(1)
            return real(*a, **k)
        with mock.patch.object(knowhints, 'cross_pairs', spy):
            self.assertEqual(self.run_(T0), 'ok')
            self.assertEqual(len(calls), 1)
            self.assertEqual(self.run_(T0 + 10), 'ok')
            self.assertEqual(len(calls), 1)               # nothing changed: the keys come from state
            put('threshold', f'title: ETA no estimate needed at claim, one thirty minute threshold\nanchor: code:src/a.py\n'
                             f'as_of: {self.base}\n', 'No eta estimate at claim; stuck after twice the threshold.')
            self.assertIn('review posted', self.run_(T0 + 20))
            self.assertEqual(self.run_(T0 + 30), 'ok')    # listed now
            n = len(calls)
            put('threshold2', f'title: Claim ETA threshold minutes, no estimate small\nanchor: code:src/b.py\n'
                              f'as_of: {self.base}\n', 'ETA estimate at claim time: thirty minute stuck threshold.')
            self.assertEqual(self.run_(T0 + 40), 'ok')
            self.assertEqual(self.run_(T0 + 50), 'ok')
            # R4043: an entry changed (fingerprint miss) while a review is open: still no scoring
            self.assertEqual(len(calls), n)
            r = self.reviews()[0]
            self.f.board.claim(r['id'], 'scripts', 'w1')
            self.f.at(T0 + 60).done(r['id'], 'w1', 'agree')
            self.assertEqual(self.run_(T0 + 70), 'ok')    # cooling down: no scoring either
            self.assertEqual(len(calls), n)
            self.assertIn('review posted', self.run_(T0 + 70 + 7 * 3600))   # after it, the new pairing is posted
            self.assertEqual(len(calls), n + 2)           # the keys (fingerprint changed) + the posted review

    def test_head_move_runs_one_git_log_for_all_entries_and_reports_parts(self):
        """R3634: entries sent to git by a new HEAD read one shared `git log old..new` (no per-entry pathspec log);
        the check's parts show up in secs for the slow-tick line."""
        from unittest import mock
        from brickyard.control import knowstale
        for n in 'abc':
            self.entry(n, anchor='code:src/a.py', as_of=self.base)
        self.assertEqual(self.run_(T0), 'ok')
        real_git, logs = knowstale._git, []

        def git(args, cwd):
            if args[0] == 'log':
                logs.append(args)
            return real_git(args, cwd)
        with mock.patch.object(knowstale, '_git', git):
            self.change('src/a.py', 'R300: a')
            self.assertTrue(self.run_(T0 + 10).startswith('marked 3'))
        self.assertEqual(len(logs), 1, logs)
        self.assertNotIn('--', logs[0])
        secs, state = {}, {}
        view = {'items': {}}
        knowstale.check(self.f.dir, 'x', self.f.board.root, view, {}, T0, state, secs=secs)
        self.assertEqual(sorted(secs), ['knowledge.commit', 'knowledge.entries', 'knowledge.heads', 'knowledge.pairs'])

    def test_rename_line_marks_entries_using_the_old_name_once(self):
        """R4115: an engine commit with `rename: <old> -> <new>` marks every entry (any anchor) that still uses the
        old name and not the new one; once per (entry, commit, name), so a re-stamped entry is not marked again."""
        from brickyard import plan as pl
        from brickyard.control import knowstale
        self.engine = os.path.join(self.tmp.name, 'engine')
        _repo(self.engine)
        self.write(os.path.join(self.engine, 'app.js'), 'x\n')
        _git(self.engine, 'add', '-A')
        _git(self.engine, 'commit', '-q', '-m', 'R1: rename the drawer section\n\nrename: Repos to read -> Reference (read only)\n'
             '- rename: `ab foo` -> `ab bar`')

        def put(name, body):
            self.write(os.path.join(self.kd, name + '.md'),
                       f'---\ntitle: {name}\nanchor: env:setup\nexpires: never\n---\n{body}\n')
            _git(self.f.dir, 'add', '--', f'knowledge/{name}.md')
            _git(self.f.dir, 'commit', '-q', '-m', 'add', '--', f'knowledge/{name}.md')
        put('old', 'The settings drawer section "Repos to read" lists outside repos.')
        put('both', 'Repos to read was renamed to Reference (read only).')
        put('cmd', 'Run `ab foo` first.')
        put('none', 'Repos to reading is a different phrase; repos to read in lower case too.')
        now = time.time()
        out = self.run_(now)
        self.assertTrue(out.startswith('marked 2'), out)
        self.assertIn('renamed in brickyard', self.fm('old')['stale'])
        self.assertIn('"Repos to read" is now "Reference (read only)"', self.fm('old')['stale'])
        self.assertIn('"ab foo" is now "ab bar"', self.fm('cmd')['stale'])
        self.assertNotIn('stale', self.fm('both'))
        self.assertNotIn('stale', self.fm('none'))
        self.assertIn('"renamed in brickyard": put in the new name', self.reviews()[0]['body'])
        self.assertEqual(pl.knowledge_main(['stamp', self.f.dir, 'knowledge/old.md']), 0)
        self.assertNotIn('stale', self.fm('old'))
        self.assertFalse(self.run_(now + 10).startswith('marked'))     # fired once
        self.assertEqual(knowstale.parse_renames('rename: "A b" → C\nrename: ab -> ab\nrename: x -> y'), [('A b', 'C')])
        # R4273: an old label that holds a → itself: the ASCII -> is the separator
        self.assertEqual(knowstale.parse_renames('rename: Quote → new task -> Quote'), [('Quote → new task', 'Quote')])
        self.assertEqual(knowstale.parse_renames('rename: no arrow here'), [])

    def test_audit_finding_on_an_entry_marks_it_once(self):
        """R18357-2: an audit problem placed on plan:knowledge/<file>:<line> (or a claim there judged `fails`) marks
        that entry stale with the finding; once per finding, and not when the quoted sentence is gone."""
        import json
        from brickyard import plan as pl
        for n in ('tau', 'claim', 'fixed', 'clean'):
            self.write(os.path.join(self.kd, n + '.md'),
                       f'---\ntitle: {n}\nanchor: env:setup\nexpires: never\n---\n- {n} lowest ratio 0.69 > tau.\n')
            _git(self.f.dir, 'add', '--', f'knowledge/{n}.md')
            _git(self.f.dir, 'commit', '-q', '-m', 'add', '--', f'knowledge/{n}.md')
        now = time.time()
        self.assertFalse((self.run_(now) or '').startswith('marked'))
        ws = os.path.join(self.f.dir, '_runtime', 'audit', '2026-12-17-x')
        os.makedirs(ws)
        issues = [{'title': 'ratios above tau vs 6/12', 'check': 'ledger', 'loc': 'repo:RESULTS.md:43', 'quote': 'x',
                   'also': [{'loc': 'plan:knowledge/tau.md:6', 'quote': '- tau lowest ratio 0.69 > tau.'}]},
                  {'title': 'already fixed', 'loc': 'plan:knowledge/fixed.md:6', 'quote': 'a sentence since rewritten'},
                  {'title': 'code only', 'loc': 'repo:a.py:1', 'quote': 'y'}]
        self.write(os.path.join(ws, 'issues.json'), json.dumps(issues))
        self.write(os.path.join(ws, 'claims.jsonl'),
                   json.dumps({'id': 'c7', 'loc': 'plan:knowledge/claim.md:6', 'quote': 'claim lowest'}) + '\n'
                   + json.dumps({'id': 'c8', 'loc': 'plan:knowledge/clean.md:6', 'quote': 'clean'}) + '\n')
        self.write(os.path.join(ws, 'verdicts.jsonl'),
                   json.dumps({'claim': 'c7', 'verdict': 'fails', 'cite': 'repo:b.py:2'}) + '\n'
                   + json.dumps({'claim': 'c8', 'verdict': 'narrowed'}) + '\n')
        out = self.run_(now + 10)
        self.assertTrue(out.startswith('marked 2'), out)
        self.assertEqual(self.fm('tau')['stale'],
                         'audit 2026-12-17-x: line 6 contradicts repo:RESULTS.md:43 (ratios above tau vs 6/12)')
        self.assertIn('fails (claim c7; see repo:b.py:2)', self.fm('claim')['stale'])
        self.assertNotIn('stale', self.fm('fixed'))
        self.assertNotIn('stale', self.fm('clean'))
        self.assertEqual(pl.knowledge_main(['stamp', self.f.dir, 'knowledge/tau.md']), 0)
        self.assertNotIn('stale', self.fm('tau'))
        self.assertFalse((self.run_(now + 20) or '').startswith('marked'))     # fired once

    def test_no_knowledge_dir_reports_nothing(self):
        os.rmdir(self.kd)
        _, view, _ = self.f.run(T0)
        self.assertNotIn('knowledge', view['plan_upkeep'])


class KnowledgeCondenseRemovedTests(Base):
    """R13568: the condense cards (R6643/R10259) are gone: overlapping entries post no card, and the old policy
    keys knowledge_condense / _cooldown / _per_day are ignored, not an error."""
    setUp = KnowledgeStaleTests.setUp

    def test_no_card_and_old_keys_ignored(self):
        for n, anchor in (('a1', 'code:src/a.py'), ('a2', 'code:src/b.py')):
            self.write(os.path.join(self.kd, n + '.md'),
                       f'---\ntitle: kumquat ledger shard rotation {n}\nevidence: R100\nanchor: {anchor}\n'
                       f'as_of: {self.base}\nexpires: never\n---\nkumquat ledger shard rotation walrus quorum\n')
        _, view, _ = self.f.run(T0, plan_knowledge_every=0, knowledge_condense=1, knowledge_condense_cooldown='2h',
                                knowledge_condense_per_day=3)
        self.assertNotIn('condense', view['plan_upkeep'])
        self.assertNotIn('knowledge_condense', view['policy'])
        self.assertEqual([i for i in self.f.board.fold().values() if i.get('type') == 'knowledge-condense'], [])


class CodifyRemovedTests(Base):
    """R2937: the codify review (R2299) is gone: a type AI-handled many times posts no card, and the old policy
    keys plan_codify / codify_after / codify_cooldown are ignored, not an error."""

    def test_no_card_and_old_keys_ignored(self):
        for k in range(4):
            b = self.f.at(T0 + k)
            i = _id(b.post('request', 'scripts', 'user', f'route {k}', type='route-table'))
            b.claim(i, 'scripts', 'w-x')
            b.done(i, 'w-x', 'ok')
        _, view, _ = self.f.run(T0 + 10, plan_codify=1, codify_after=1, codify_cooldown='1d')
        self.assertNotIn('codify', view.get('plan_upkeep', {}))
        self.assertNotIn('codify_after', view['policy'])
        self.assertEqual([i for i in self.f.board.fold().values() if i.get('type') == 'codify-review'], [])
        self.assertNotIn('ai_by_type', view)   # R3026: the per-type count is gone too


class RuntimeDefaultTests(unittest.TestCase):
    def test_base_runtime_has_none(self):
        from brickyard.runtime import Runtime
        self.assertIsNone(Runtime().plan_archive_cmd())


if __name__ == '__main__':
    unittest.main()
