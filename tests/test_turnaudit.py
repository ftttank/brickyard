"""R315: what went wrong inside a turn, read from its raw output: tool errors, permission denials, pytest runs;
the done/merge gate on the full test run; a denial that repeats written into the family's `denied` skill (R6087)."""
import json
import os
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
SRC = os.path.join(os.path.dirname(HERE), 'src')
ADAPTER = os.path.join(os.path.dirname(HERE), 'adapters', 'claude_code')
sys.path.insert(0, SRC)
sys.path.insert(0, ADAPTER)

from brickyard.board import Board  # noqa: E402
from brickyard.turnaudit import (allowed_by, audit, current_turn, denial_key, gate, is_lookup,  # noqa: E402
                                  parallel_report, parallelism, per_message, pytest_run, serial_lookups, summary)
from runtime_claude import event_tool_events  # noqa: E402
from test_daemon import Base  # noqa: E402
from test_board import fields  # noqa: E402

DENY = ('Permission for this tool use was denied. It requires approval, and this session has no approval '
        'surface — nobody can answer a permission prompt here — so it was denied automatically.')
CLASSIFIER_DENY = ('Permission for this action was denied by the Claude Code auto mode classifier. Reason: '
                   '[Undermining Oversight]. If you have other tasks that don\'t depend on this action, continue '
                   'working on those.')
FULL_FAIL = ('....F\n=========================== short test summary info ===========================\n'
             'FAILED tests/test_procs.py::RegistrationTest::test_cli - OSError: [WinError 6] The handle is invalid\n'
             'FAILED tests/test_ledger.py::TestDrift::test_cli_no_plan_or_no_ledger - OSError: [WinError 6]\n'
             '2 failed, 293 passed in 94.68s (0:01:34)\n')


def git(repo, *args):
    p = subprocess.run(['git', '-C', repo, '-c', 'user.name=t', '-c', 'user.email=t@t', *args], capture_output=True,
                       text=True, encoding='utf-8', stdin=subprocess.DEVNULL)
    return p.stdout.strip()


def call(i, cmd, out, err=False, tool='Bash'):
    return [{'kind': 'tool', 'id': f't{i}', 'tool': tool, 'text': cmd},
            {'kind': 'tool_result', 'id': f't{i}', 'text': out, 'error': err}]


class AuditTests(unittest.TestCase):
    def test_counts_errors_denials_and_pytest_runs(self):
        evs = (call(1, 'git -C C:/x push origin master', DENY, True) +
               call(2, 'python -m pytest -q', FULL_FAIL) +
               call(3, 'ls /nope', 'Exit code 2\nls: cannot access', True) +
               call(4, 'python -m pytest -q tests/test_procs.py', '1 passed in 1.8s'))
        a = audit(evs)
        self.assertEqual(a['tool_errors'], 2)
        self.assertEqual([d['key'] for d in a['denied']], ['Bash: git push'])
        self.assertEqual(a['errors'][0]['text'], 'ls /nope')
        self.assertEqual([(r['passed'], r['failed']) for r in a['pytest']], [(293, 2), (1, 0)])
        self.assertEqual(a['pytest'][0]['failed_names'][0], 'tests/test_procs.py::RegistrationTest::test_cli')
        self.assertEqual(summary(a), '2 tool errors (1 denied) · pytest 1 passed, 0 failed')

    def test_pytest_summary_forms(self):
        self.assertEqual(pytest_run('pytest', '==== 3 failed, 10 passed, 2 warnings in 1.20s ====')['failed'], 3)
        self.assertEqual(pytest_run('pytest', '314 passed in 104.33s (0:01:44)')['passed'], 314)
        self.assertEqual(pytest_run('pytest', '1 error in 0.5s')['errors'], 1)
        self.assertIsNone(pytest_run('pytest', 'collected 3 items'))
        # R9565: pytest 9's subtests count on the line; the subtests are not counted as tests
        r = pytest_run('pytest', 'FAILED tests/test_backends.py::DeepSeekTests::test_stop\n'
                                 '1 failed, 1466 passed, 1 skipped, 15 subtests passed in 575.68s (0:09:35)')
        self.assertEqual((r['failed'], r['passed'], r['skipped']), (1, 1466, 1))
        self.assertEqual(r['failed_names'], ['tests/test_backends.py::DeepSeekTests::test_stop'])

    def test_denial_key_groups_the_same_kind(self):
        self.assertEqual(denial_key('Bash', 'cd C:/a && git -C C:/b log --oneline'), 'Bash: git log')
        self.assertEqual(denial_key('Bash', 'A="x y" python -I C:/p/abx.py ab inbox'), 'Bash: python abx.py')
        self.assertEqual(denial_key('PowerShell', 'python -m pytest -q'), 'PowerShell: python pytest')
        self.assertEqual(denial_key('Edit', 'C:/f.py'), 'Edit')

    def test_denial_key_quoted_path_with_spaces(self):
        """R13378: a quoted argument with spaces is one word; `git -C "D:/x v1/Sub" commit` is a commit, not
        `git Sub` (a family's denied skill got such a line and fired on every git call in that repo)."""
        self.assertEqual(denial_key('Bash', 'git -C "D:/proj/Some App v1.1.3/Sub" commit -am "x y"'),
                         'Bash: git commit')
        self.assertEqual(denial_key('PowerShell', "git -C 'D:/a b/c' -c core.x=1 log"), 'PowerShell: git log')
        self.assertEqual(denial_key('Bash', '"C:/Program Files/Python/python.exe" -m pytest -q'),
                         'Bash: python.exe pytest')
        self.assertEqual(denial_key('Bash', 'rm -rf "D:/a b/.claude"'), 'Bash: rm -rf')

    def test_claude_stream_json_events(self):
        use = {'type': 'assistant', 'message': {'content': [
            {'type': 'tool_use', 'id': 'x1', 'name': 'Bash', 'input': {'command': 'git push'}}]}}
        res = {'type': 'user', 'message': {'content': [
            {'type': 'tool_result', 'tool_use_id': 'x1', 'is_error': True, 'content': [{'type': 'text', 'text': DENY}]}]}}
        a = audit(event_tool_events(use) + event_tool_events(res))
        self.assertEqual(a['denied'][0]['text'], 'git push')
        self.assertIsNone(a['denied'][0]['reason'])                  # no grant headless: no reason given

    def test_the_classifier_reason_is_kept(self):
        """R7619 (R7615): the auto-mode classifier names a category; it is kept with the refused call."""
        a = audit(call(1, 'curl -sL -o p.pdf "https://openreview.net/pdf?id=x"', CLASSIFIER_DENY, True))
        self.assertEqual(a['denied'][0]['reason'], '[Undermining Oversight]')


class ParallelTests(unittest.TestCase):
    """R1425: tool calls per assistant message. stream-json sends one event per content block; the calls of
    one message share message.id."""

    @staticmethod
    def use(msg, tid):
        return {'type': 'assistant', 'message': {'id': msg, 'content': [
            {'type': 'tool_use', 'id': tid, 'name': 'Read', 'input': {'file_path': 'C:/f'}}]}}

    def test_calls_of_one_message_count_together(self):
        evs = []
        for m, t in (('m1', 'a'), ('m1', 'b'), ('m1', 'c'), ('m2', 'd'), ('m3', 'e'), ('m3', 'f')):
            evs += event_tool_events(self.use(m, t))
        p = audit(evs)['parallel']
        self.assertEqual(p, {'calls': 6, 'messages': 3, 'max': 3, 'serial': 0})
        self.assertEqual(per_message(p), 2.0)

    def test_without_message_ids_each_call_is_its_own_message(self):
        p = parallelism(call(1, 'ls', '') + call(2, 'ls', ''))
        self.assertEqual(p, {'calls': 2, 'messages': 2, 'max': 1, 'serial': 1})
        self.assertIsNone(per_message(parallelism([])))

    def test_serial_lookups(self):
        """R6694: a lone lookup right after a lone lookup whose output it does not use could have gone with it."""
        evs = (call(1, 'git -C C:/r log --oneline -3', 'abc1234 R1: x') +      # first: nothing before it
               call(2, 'git -C C:/r status --short', ' M src/a.py') +           # independent: counts
               call(3, 'cat src/a.py', 'x') +                                   # uses src/a.py from 2's output
               call(4, 'python -m pytest -q', '1 passed in 1s') +               # not a lookup
               call(5, 'C:/f.py', 'x', tool='Read'))                            # after a non-lookup
        self.assertEqual(serial_lookups(evs), 1)
        self.assertTrue(is_lookup('Grep', 'x'))
        self.assertFalse(is_lookup('Edit', 'x'))
        self.assertFalse(is_lookup('Bash', 'git -C C:/r commit -m x'))


class GateTests(unittest.TestCase):
    full = pytest_run('python -m pytest -q', FULL_FAIL)
    names = ['tests/test_procs.py::RegistrationTest::test_cli',
             'tests/test_ledger.py::TestDrift::test_cli_no_plan_or_no_ledger']

    def test_crlf_output_names_parsed(self):
        """R7874: pytest on Windows ends lines with \\r\\n; the names must still be found."""
        out = ('ERROR a/test_x.py - ModuleNotFoundError: warp\r\nERROR b/one_run_test.py\r\n'
               '!!!! Interrupted: 2 errors during collection !!!!\r\n==== 5 passed, 2 errors in 1.0s ====\r\n')
        r = pytest_run('python -m pytest', out)
        self.assertEqual(r['failed_names'], ['a/test_x.py', 'b/one_run_test.py'])
        self.assertEqual(r['errors'], 2)

    def test_clean_or_no_runs_pass(self):
        self.assertIsNone(gate([]))
        self.assertIsNone(gate([pytest_run('pytest', '314 passed in 9s')]))

    def test_full_run_failures_block(self):
        why = gate([self.full], 'flaky')
        self.assertIn('no later passing rerun', why)
        self.assertIn('name it in `changes`', why)      # R17547: explain refuses test names (records_in_answer)

    def test_failures_without_names_block(self):
        self.assertIn('printed no test names', gate([pytest_run('pytest -q | tail -1', '4 failed, 9 passed in 2s')]))

    def test_named_and_rerun_passes(self):
        reruns = [pytest_run(f'python -m pytest {n}', '1 passed in 1s') for n in self.names]
        self.assertIsNone(gate([self.full] + reruns, 'env flake, reran: ' + ', '.join(self.names)))
        self.assertIn('not named in the result', gate([self.full] + reruns, 'env flake'))
        self.assertIn('no later passing rerun', gate([self.full] + reruns[:1], ' '.join(self.names)))

    def test_later_clean_full_run_wins(self):
        self.assertIsNone(gate([self.full, pytest_run('pytest', '295 passed in 90s')]))


class CliGateTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.fam = self.tmp.name
        self.board = Board(os.path.join(self.fam, '_board'))
        self.board.ensure()
        self.rid = self.board.post('request', 'w', 'w', 'job')['id']
        self.board.claim(self.rid, 'w', 'i1')
        d = os.path.join(self.fam, '_runtime', 'fake', 'i1')
        os.makedirs(d)
        with open(os.path.join(d, 'resident.spec.json'), 'w', encoding='utf-8') as fh:
            json.dump({'protocol': os.path.join(HERE, 'fake_protocol.py') + ':FakeProtocol'}, fh)
        self.turn = os.path.join(d, 'turn-1.jsonl')

    def tearDown(self):
        self.tmp.cleanup()

    def write_turn(self, evs):
        with open(self.turn, 'w', encoding='utf-8') as fh:
            fh.write('\n'.join(json.dumps(e) for e in evs) + '\n')

    def ab(self, *args):
        env = dict(os.environ, PYTHONPATH=SRC)
        r = subprocess.run([sys.executable, '-m', 'brickyard', '--board', os.path.join(self.fam, '_board'),
                            '--as', 'w', '--instance', 'i1', *args], capture_output=True, text=True,
                           encoding='utf-8', env=env, stdin=subprocess.DEVNULL)
        return r.returncode, r.stdout + r.stderr

    def test_current_turn_reads_the_newest_turn(self):
        self.write_turn(call(1, 'python -m pytest', FULL_FAIL))
        self.assertEqual(current_turn(os.path.join(self.fam, '_board'), 'i1')['pytest'][0]['failed'], 2)
        self.assertIsNone(current_turn(os.path.join(self.fam, '_board'), 'nobody'))

    def test_parallel_report_per_instance_and_time_window(self):
        def tool(t, msg):
            return {'kind': 'tool', 'id': t, 'tool': 'Read', 'text': 'C:/f', 'msg': msg}
        self.write_turn([tool('a', 'm1'), tool('b', 'm1'), tool('c', 'm2')])
        old = os.path.join(os.path.dirname(self.turn), 'turn-2.jsonl')
        with open(old, 'w', encoding='utf-8') as fh:
            fh.write(json.dumps(tool('d', 'm3')) + '\n')
        os.utime(old, (1000, 1000))
        board = os.path.join(self.fam, '_board')
        r = parallel_report(board)
        self.assertEqual(r['total'], {'turns': 2, 'calls': 4, 'messages': 3, 'max': 2, 'serial': 0,
                                      'per_message': 1.33})
        self.assertEqual(r['instances'][0]['instance'], 'i1')
        r = parallel_report(board, 'i', since=2000)
        self.assertEqual((r['total']['calls'], r['total']['per_message']), (3, 1.5))
        self.assertEqual(parallel_report(board, 'zz')['instances'], [])
        env = dict(os.environ, PYTHONPATH=SRC)
        out = subprocess.run([sys.executable, '-m', 'brickyard.turnaudit', 'parallel', '--board', board,
                              '--instance', 'i1'], capture_output=True, text=True, encoding='utf-8', env=env,
                             stdin=subprocess.DEVNULL).stdout
        self.assertIn('per message 1.33', out)
        self.assertIn('TOTAL', out)

    def test_parallel_report_by_prompt_text_and_until(self):
        """R6694: rows split by whether the instance's first prompt has a text (the brief before / after a change)."""
        self.write_turn([{'kind': 'tool', 'id': 'a', 'tool': 'Read', 'text': 'C:/f', 'msg': 'm1'}])
        with open(self.turn.replace('.jsonl', '.prompt.md'), 'w', encoding='utf-8') as fh:
            fh.write('brief: send them in ONE message')
        board = os.path.join(self.fam, '_board')
        r = parallel_report(board, by='prompt:in ONE message')
        self.assertEqual([x['instance'] for x in r['instances']], ['has'])
        self.assertEqual(parallel_report(board, by='prompt:nothing like it')['instances'][0]['instance'], 'lacks')
        self.assertEqual(parallel_report(board, until=1000)['instances'], [])

    def test_done_refused_while_the_full_run_failed(self):
        self.write_turn(call(1, 'python -m pytest', FULL_FAIL))
        rc, out = self.ab('done', self.rid, *fields(self.fam + '/_board'))
        self.assertNotEqual(rc, 0, out)
        self.assertIn('not done', out)
        self.assertEqual(self.board.fold()[self.rid]['state'], 'claimed')
        rc, out = self.ab('wait', self.rid, '--on', 'restart:daemon', *fields(self.fam + '/_board'))
        self.assertNotEqual(rc, 0, out)
        self.write_turn(call(1, 'python -m pytest', FULL_FAIL) + call(2, 'python -m pytest', '295 passed in 9s'))
        rc, out = self.ab('done', self.rid, *fields(self.fam + '/_board'))
        self.assertEqual(rc, 0, out)


class DaemonDenialTests(Base):
    backlog = ('scripts',)     # R7216: an instance starts only with a ready item

    def more_work(self, inst):
        """One more turn for `inst`: a user note on an item it holds (R5216: new work wakes nobody)."""
        rid = self.board.post('request', 'scripts', 'user', 'more work')['id']
        self.board.claim(rid, 'scripts', inst)
        self.board.note(rid, 'go on', by='user')

    # ---- R6087 (user answer R6065): no question; the family's skills/jit/denied/RULE.md gets the kind
    def skill(self):
        from brickyard.daemon import deniedskill
        return deniedskill.read(self.fam)

    def asks(self):
        return [i for i in self.board.fold().values() if i.get('type') == 'permission-denials']

    def test_repeated_denial_is_written_into_the_family_skill_not_asked(self):
        from brickyard.daemon import deniedskill
        git(self.fam, 'init', '-q')
        self.tick()
        (inst,) = [c['instance'] for c in self.rt.started()]
        self.hold(inst)           # R5253: one task per instance; holding an item it stays for more_work
        self.rt.finish(inst, tool_events=call(1, 'git -C C:/x merge --no-edit b', DENY, True) + call(2, 'ls', 'ok'))
        self.tick()
        self.assertEqual(self.skill(), ([], []))                    # once is not yet a pattern
        self.more_work(inst)
        self.tick()
        self.rt.finish(inst, tool_events=call(1, 'git -C C:/y merge b2', DENY, True) +
                       call(2, 'git -C C:/y add a && git -C C:/y commit -m x', DENY, True) +
                       call(3, 'cd C:/y; python -m pytest', DENY, True))
        self.tick()
        self.tick()
        self.assertEqual(self.asks(), [])                           # never a question to the user
        pats, paras = self.skill()
        self.assertEqual(pats, [deniedskill.CHAIN_PATTERN, deniedskill.pattern_of('Bash: git merge')])
        self.assertIn('命令串联', paras[0])
        self.assertIn('merge queue', paras[1])                      # the known way instead (R5562)
        log = git(self.fam, 'log', '--format=%s', '--', deniedskill.rule_path(self.fam))
        self.assertEqual(len(log.split('\n')), 1, log)               # committed to the plan repo, once
        kinds = self.reg().data['denials']
        self.assertTrue(kinds['Bash: git merge']['written'])
        # the hook gives the matching paragraph, once per instance and line
        import action_rules_hook as h
        env = {'AB_FAMILY_DIR': self.fam, 'AB_INSTANCE': 'i9'}
        sd = os.path.join(self.root, 'hookstate')

        def pre(cmd):
            out = h.decide({'hook_event_name': 'PreToolUse', 'tool_name': 'Bash', 'tool_input': {'command': cmd}},
                           env, sd)
            return (out or {}).get('hookSpecificOutput', {}).get('additionalContext', '')
        # R6364: a word only in an argument is no such call (it does not use the line up either)
        self.assertEqual(pre('git -C C:/z commit -m "R1: no merge here"'), '')
        self.assertEqual(pre('python abx.py ab post --body "then git -C C:/z merge it"'), '')
        got = pre('git -C C:/z merge --ff-only topic')
        self.assertIn('merge queue', got)
        self.assertNotIn('命令串联', got)
        self.assertEqual(pre('git -C C:/z merge other'), '')         # shown once
        self.assertEqual(pre('python abx.py ab done R1 --result "a; b && c"'), '')   # chaining only inside quotes
        self.assertIn('命令串联', pre('git -C C:/z status && git -C C:/z log'))
        # more of the same kind: nothing written twice, no new commit
        self.more_work(inst)
        self.tick()
        self.rt.finish(inst, tool_events=call(1, 'git merge c', DENY, True) + call(2, 'git merge d', DENY, True))
        self.tick()
        self.assertEqual(len(self.skill()[0]), 2)
        self.assertEqual(len(git(self.fam, 'log', '--format=%s').split('\n')), 1)

    def test_an_open_old_question_is_cancelled_and_an_allow_answer_is_left(self):
        from brickyard.daemon import deniedskill
        rid = self.board.post('request', 'user', 'daemon', '权限拒绝 1 类', 'x', type='permission-denials')['id']
        reg = self.reg()
        reg.data['denials_v'] = 2
        reg.data['denials'] = {'Bash: npm install': {'n': 3, 'examples': [], 'workloads': ['scripts'], 'asked': rid},
                               'Bash: git reset': {'n': 2, 'examples': [], 'workloads': ['scripts'], 'asked': 'R999',
                                                   'answered': 'allow'},
                               'Write': {'n': 2, 'examples': [], 'workloads': ['scripts']}}
        reg.save()
        self.tick()
        self.assertEqual(self.board.fold()[rid]['state'], 'cancelled')
        pats, paras = self.skill()
        self.assertEqual(pats, [deniedskill.pattern_of('Bash: npm install')])
        kinds = self.reg().data['denials']
        self.assertEqual(kinds['Bash: git reset']['written'], 'answered allow')
        self.assertEqual(kinds['Write']['written'], 'no command')
        self.assertEqual(kinds['Bash: npm install']['written'], 'uncommitted')     # not a git repo here

    def test_the_pattern_matches_the_program_run_not_words_in_its_arguments(self):
        """R6364 (user answer R6366 = A): the program first, then the first word after its options; the same
        command the kind was counted from (turnaudit.denial_key) matches, a word inside an argument does not."""
        import re
        from brickyard.daemon import deniedskill
        from brickyard.turnaudit import denial_key

        def hit(key, cmd):
            return bool(re.search(deniedskill.pattern_of(key), cmd))
        for cmd in ('git merge b', 'git -C C:/x merge --no-edit b', 'git -C "C:/a b" -c x=y merge b',
                    'C:/Program/Git/cmd/git.exe merge b', '& "C:/Git/git.exe" -C C:/x merge b', 'GIT --no-pager merge'):
            self.assertTrue(hit('Bash: git merge', cmd), cmd)
        for cmd in ('git merge b', 'git -C C:/x -c x=y merge --no-edit b'):
            self.assertEqual(denial_key('Bash', cmd), 'Bash: git merge', cmd)
        for cmd in ('git -C C:/x commit -m "R1: merge queue"', 'git -C C:/merge log', 'git log --grep merge',
                    'python abx.py ab post --body "git -C x merge y"', 'echo git merge', 'git mergetool',
                    'legit merge'):
            self.assertFalse(hit('Bash: git merge', cmd), cmd)
        self.assertTrue(hit('Bash: git checkout', 'git -C C:/p checkout -- a.md'))
        self.assertTrue(hit('Bash: python abx.py', 'python C:/a/abx.py ab done R1'))
        self.assertTrue(hit('Bash: python pytest', 'python -m pytest tests'))
        self.assertTrue(hit('Bash: command -v', 'command -v helm'))
        self.assertTrue(hit('Bash: printenv', 'printenv'))
        self.assertFalse(hit('Bash: printenv', 'ab post --body "printenv"'))

    def test_refused_calls_of_the_granted_ab_form_write_no_line(self):
        """R8247 (R8214 = A): the runtime's own grant (the brief's `python …/abx.py *`) is not in the policy; two
        refused `abx.py ab` calls (in another form) were written as a `python abx.py` line that then fired before
        every ab call, saying "nobody can approve it". A kind with a granted form gets no line."""
        import re
        self.rt.allowed = ['Bash(python "C:/a/abx.py" *)']
        self.tick()
        (inst,) = [c['instance'] for c in self.rt.started()]
        self.hold(inst)
        self.rt.finish(inst, tool_events=call(1, 'python C:/a/abx.py ab --board "C:/b" --as fam publish x', DENY, True)
                       + call(2, 'python C:/a/abx.py ab --board "C:/b" --as fam show R1 2>&1', DENY, True)
                       + call(3, 'npm install x', DENY, True) + call(4, 'npm install y', DENY, True))
        self.tick()
        self.tick()
        pats, _ = self.skill()
        self.assertEqual(len(pats), 1, pats)                         # npm install only
        for cmd in ('python "C:/a/abx.py" ab --board "C:/b" --as fam done R1', 'python C:/a/abx.py ab show R1'):
            self.assertFalse(any(re.search(p, cmd) for p in pats), cmd)
        self.assertEqual(self.reg().data['denials']['Bash: python abx.py']['written'], 'granted form')

    def test_a_classifier_refusal_says_its_reason_not_nobody_can_approve(self):
        """R7619 (R7615): a refusal the classifier gave a reason for is not a missing grant; the paragraph
        carries the reason and points at a rule of the family's own, instead of "nobody can approve it"."""
        from brickyard.daemon import deniedskill
        self.tick()
        (inst,) = [c['instance'] for c in self.rt.started()]
        self.hold(inst)
        self.rt.finish(inst, tool_events=call(1, 'curl -sL -o a.pdf "https://x/a"', CLASSIFIER_DENY, True) +
                       call(2, 'curl -sL -o b.pdf "https://x/b"', CLASSIFIER_DENY, True))
        self.tick()
        self.assertEqual(self.reg().data['denials']['Bash: curl -sL']['reasons'], ['[Undermining Oversight]'])
        (t,) = self.skill()[1]
        self.assertIn('[Undermining Oversight]', t)
        self.assertIn('两条规定打架', t)
        self.assertNotIn('没人能批准', t)
        self.assertIn('没人能批准', deniedskill.text_of('Bash: curl -sL', {'n': 2, 'examples': []}))

    def test_the_written_skill_names_its_habit_and_wish_parts_and_keeps_a_family_class(self):
        """R17493: marked `interface` as a whole, its habit and wish sentences were never reviewed as such;
        and adding a kind wrote a family's own `class:` lines over."""
        from brickyard import actionrules, promptclass
        from brickyard.daemon import deniedskill

        def add(key):
            self.assertTrue(deniedskill.add(self.fam, [(deniedskill.pattern_of(key), deniedskill.text_of(key, {}))]))
            r = actionrules.load(os.path.join(self.fam, 'skills'), family=self.fam)['denied']
            self.assertEqual(len(r['triggers']), len(r['blocks']))
            return r

        def set_class(old, new):
            with open(path, encoding='utf-8') as fh:
                raw = fh.read()
            self.assertIn(old, raw)
            with open(path, 'w', encoding='utf-8') as fh:
                fh.write(raw.replace(old, new))
        path = deniedskill.rule_path(self.fam)
        r = add('Bash: git merge')
        self.assertEqual([c for c, _ in r['class']], ['wish', 'habit', 'interface'])
        self.assertTrue(promptclass.needs_review(r['class']))
        default, own = deniedskill.own_class(self.fam), 'class:\n  - habit: our part\n  - interface: the rest\n'
        set_class(default, own)
        r = add('Bash: git checkout')
        self.assertEqual(r['class'], [('habit', 'our part'), ('interface', 'the rest')])
        set_class(own, 'class: interface\n')                        # what the daemon wrote before: not a family's choice
        r = add('Bash: npm install')
        self.assertEqual([c for c, _ in r['class']], ['wish', 'habit', 'interface'])
        self.assertEqual(len(r['blocks']), 3)

    def test_kinds_answered_rewrite_before_are_written_with_their_known_way(self):
        """The brickyard family's R5562 (git merge) and R5987 (git checkout) were answered rewrite on the old
        card: the first tick writes them with the way instead the user's answers gave, and the hook loads it."""
        from brickyard import actionrules
        reg = self.reg()
        reg.data['denials_v'] = 2
        reg.data['denials'] = {
            'Bash: git merge': {'n': 2, 'examples': [], 'workloads': ['scripts'], 'asked': 'R998',
                                'answered': 'rewrite'},
            'Bash: git checkout': {'n': 2, 'examples': [], 'workloads': ['scripts'], 'asked': 'R999',
                                   'answered': 'rewrite'}}
        reg.save()
        self.tick()
        pats, paras = self.skill()
        self.assertEqual(len(pats), 2)
        self.assertIn('git -C <dir> show <rev>:<path>', paras[0])
        self.assertIn('merge queue', paras[1])
        self.assertIn('`merge card/<id>`', paras[1])                # the one merge a knowledge card asks for
        r = actionrules.rules_of(self.fam)['denied']
        self.assertTrue(r['each'])
        self.assertEqual(len(r['blocks']), 2)
        self.assertIn('R5987', actionrules.text('denied', family=self.fam, part=0))
        self.assertNotIn('R5562', actionrules.text('denied', family=self.fam, part=0))
        self.tick()
        self.assertEqual(len(self.skill()[0]), 2)                   # written once

    # ---- R423

    def test_turns_ended_before_the_check_went_live_are_not_counted(self):
        self.tick()
        (inst,) = [c['instance'] for c in self.rt.started()]
        self.rt.finish(inst, tool_events=call(1, 'git -C C:/x push', DENY, True) + call(2, 'git push', DENY, True))
        reg = self.reg()                     # as if this turn had ended before the R423 version first ran
        for k in ('denials_v', 'denial_scan', 'denials'):
            reg.data.pop(k, None)
        reg.data['denials'] = {'Bash: old thing': {'n': 7, 'examples': [], 'workloads': ['scripts']}}
        reg.save()
        self.tick()
        self.tick()
        self.assertEqual(self.asks(), [])
        self.assertNotIn('Bash: old thing', self.reg().data['denials'])
        self.assertEqual(self.reg().data['denials_v'], 2)

    def test_denials_the_current_grants_now_allow_are_not_counted(self):
        self.tick()
        (inst,) = [c['instance'] for c in self.rt.started()]
        self.write_policy(**dict(self.policy, runtime={'adapter': 'fake', 'options': {
            'extra_allowed_tools': ['Bash(python -m brickyard.daemon --family-dir C:/f status)'],
            'add_dirs': ['C:/repo']}}))
        from brickyard.daemon.policy import global_policy_path
        os.utime(global_policy_path(), (self.now + 30, self.now + 30))   # granted after the start
        self.rt.finish(inst, tool_events=call(1, 'python -m brickyard.daemon --family-dir C:/f status | head -5',
                                              DENY, True) +
                       call(2, 'python -m brickyard.daemon --family-dir C:/f status', DENY, True) +
                       call(3, 'C:/repo/src/x.py', DENY, True, tool='Edit') +
                       call(4, 'C:/repo/src/y.py', DENY, True, tool='Edit'))
        self.tick()
        self.tick()
        self.assertEqual(self.asks(), [])
        self.assertEqual(self.reg().data['denials'], {})



class AllowedByTests(unittest.TestCase):
    def test_rules(self):
        rules = ['Bash(python -m brickyard.daemon --family-dir C:/f status)', 'Bash(git -C C:/r log*)',
                 'Bash(python -m pytest *)']
        self.assertTrue(allowed_by('Bash', 'python -m brickyard.daemon --family-dir C:/f status', rules))
        self.assertTrue(allowed_by('Bash', 'cd C:/f && python -m brickyard.daemon --family-dir C:/f status 2>&1 '
                                           '| head -60', rules))
        self.assertFalse(allowed_by('Bash', 'python -m brickyard.daemon --family-dir C:/f approve P1', rules))
        self.assertFalse(allowed_by('Bash', 'python -m brickyard.daemon --family-dir C:/f status; rm -rf x', rules))
        self.assertFalse(allowed_by('Bash', 'PYTHONPATH=src python -m brickyard.daemon --family-dir C:/f status',
                                    rules))
        self.assertTrue(allowed_by('Bash', 'git -C C:/r log --oneline -5', rules))
        self.assertTrue(allowed_by('Bash', 'python -m pytest tests/x.py -q', rules))
        self.assertFalse(allowed_by('Bash', 'git -C C:/r push', rules))
        self.assertFalse(allowed_by('Bash', 'echo $(git push)', rules))
        self.assertTrue(allowed_by('Edit', 'C:\\repo\\a.py', [], ['C:/repo']))
        self.assertFalse(allowed_by('Edit', 'C:/repository/a.py', [], ['C:/repo']))
        self.assertFalse(allowed_by('Write', 'C:/other/a.py', [], ['C:/repo']))

if __name__ == '__main__':
    unittest.main()
