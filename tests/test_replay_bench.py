"""tools/replay_bench: what the results stand on (cost, leaks, isolation of the copy, usage window, verdicts), without a
model: the sessions run a scripted child."""
import json
import os
import subprocess
import sys
import time

import pytest

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(REPO, 'tools', 'replay_bench'))

import arms  # noqa: E402
import bench  # noqa: E402
import common  # noqa: E402
import grade  # noqa: E402
import meter  # noqa: E402
import session  # noqa: E402

M = common.MODEL


def log(d, n, *rows):
    os.makedirs(d, exist_ok=True)
    with open(os.path.join(d, f'turn-{n}.jsonl'), 'w', encoding='utf-8') as fh:
        fh.write(''.join(json.dumps(r) + '\n' for r in rows))


def said(mid, out=0, **use):
    c = [{'type': 'tool_use', 'name': k, 'input': v} for k, v in use.items()]
    return {'type': 'assistant', 'message': {'id': mid, 'model': M, 'content': c, 'usage': {'output_tokens': out}}}


def result(usd, **usage):
    return {'type': 'result', 'subtype': 'success', 'total_cost_usd': usd, 'result': 'ok', 'modelUsage': {M: usage}}


def test_cost_is_the_last_cumulative_result_plus_what_a_kill_cut_off(tmp_path):
    d = str(tmp_path / 's')
    log(d, 1, said('a', 100), result(1.0, outputTokens=5))
    log(d, 2, said('b', 100), result(2.5, outputTokens=9))
    log(d, 10, said('c', 1_000_000), said('c', 1_000_000))      # the same message twice, then killed
    s = meter.session(d)
    assert (s['usd'], s['tokens']['outputTokens'], s['usd_estimated']) == (2.5, 9, 20.0)
    assert meter.total([d, d])['usd'] == 5.0


def test_a_process_started_again_after_a_kill_adds_to_what_the_first_spent(tmp_path):
    d = str(tmp_path / 's')
    log(d, 1, meter.PROCESS, said('a', 50_000), result(1.0, outputTokens=50_000))
    log(d, 2, said('b', 50_000))                                                       # killed: $1 with no result
    log(d, 3, meter.PROCESS, said('c', 1), dict(result(0.5, outputTokens=7), model_usage_since_last_result={
        M: {'costUSD': 0.5}}))
    s = meter.session(d)
    assert (s['usd'], s['usd_estimated'], s['tokens']['outputTokens']) == (1.5, 1.0, 50_007)
    # a CLI that does carry the conversation's earlier total over says so: more than this process spent
    log(d, 3, meter.PROCESS, said('c', 1), dict(result(1.5, outputTokens=50_007), model_usage_since_last_result={
        M: {'costUSD': 0.5}}))
    s = meter.session(d)
    assert (s['usd'], s['tokens']['outputTokens']) == (1.5, 50_007)


def test_a_refusal_by_the_usage_limit_is_seen_and_the_overage_flag_is_not_one(tmp_path):
    ev = {'type': 'rate_limit_event', 'rate_limit_info': {
        'status': 'allowed', 'overageStatus': 'rejected', 'rateLimitType': 'five_hour',
        'unifiedWindows': {'five_hour': {'utilization': 0.52, 'resetsAt': 9}}}}
    log(str(tmp_path), 1, ev)
    s = meter.session(str(tmp_path))
    assert s['limit'] is None and s['five_hour'] == {'pct': 52.0, 'resets_t': 9}
    ev['rate_limit_info']['status'] = 'rejected'
    log(str(tmp_path), 2, ev)
    assert meter.session(str(tmp_path))['limit']


@pytest.mark.parametrize('cmd,leak', [
    ('cat C:/x/code/brickyard-stable/src/a.py', True),
    ('cat /c/X/code/brickyard/src/a.py', True),
    ('type C:\\x\\code\\brickyard\\src\\a.py', True),
    ('python "C:/x/plans/b/_scratch/rb/pin/abc/adapters/claude_code/abx.py" ab show R1', False),
    ('cat C:/x/plans/b/_scratch/rb/pin/abc/src/brickyard/board.py', True),
    ('git -C C:/x/plans/b/_scratch/rb/r/me/repo log', False),
    ('ls C:/x/plans/b/_scratch/rb/r/other/repo', True),
])
def test_leaks(tmp_path, cmd, leak):
    log(str(tmp_path), 1, said('a', Bash={'command': cmd}))
    bad = ['C:/x/code/brickyard', 'C:/x/plans']
    ok = ['C:\\x\\plans\\b\\_scratch\\rb\\r\\me', 'C:/x/plans/b/_scratch/rb/pin/abc/adapters/claude_code/abx.py']
    assert bool(meter.leaks([str(tmp_path)], bad, ok)) is leak


def _repo(d):
    os.makedirs(d)
    common.git(d, 'init', '-q', '-b', 'master')
    for k, v in (('user.name', 't'), ('user.email', 't@example.invalid')):
        common.git(d, 'config', k, v)
    shas = []
    for n in (1, 2):
        with open(os.path.join(d, 'f.txt'), 'w') as fh:
            fh.write(str(n))
        common.git(d, 'add', '-A')
        common.git(d, 'commit', '-q', '-m', f'c{n}')
        shas.append(common.git(d, 'rev-parse', 'HEAD'))
    return shas


def test_the_copy_an_arm_gets_holds_nothing_later_than_the_start(tmp_path):
    ref = str(tmp_path / 'ref')
    old, new = _repo(ref)
    d = common.make_repo(ref, old, str(tmp_path / 'copy'))
    assert common.git(d, 'rev-parse', 'master') == old
    assert common.run(['git', '-C', d, 'cat-file', '-e', new], check=False).returncode
    assert 'ref' not in common.git(d, 'remote', '-v')
    assert not os.path.exists(os.path.join(d, '.git', 'FETCH_HEAD'))


def test_no_run_starts_near_the_end_of_the_window(monkeypatch):
    now = 1000.0
    monkeypatch.setattr(common, 'live_usage', lambda now=None: (50.0, 2000.0))
    assert common.usage_block(5, None, now) is None
    assert common.usage_block(40, None, now) == (50.0, 2000.0)            # it would end past the ceiling
    assert common.usage_block(1, {'pct': 81.0, 'resets_t': 2000.0}, now)  # the last run's own, newer reading
    assert common.usage_block(1, {'pct': 81.0, 'resets_t': 900.0}, now) is None    # of a window that is over


def test_the_gate_leaves_out_what_failed_at_the_start():
    cmd = grade.gate_cmd({'cmd': ['-q', 'tests'], 'base_fail': ['tests/test_a.py::T::test_x']}, 'py')
    assert cmd == ['py'] + ['-m', 'pytest', '-q', 'tests', '--deselect', 'tests/test_a.py::T::test_x']
    assert grade.failed_names('FAILED tests/a.py::t@serial - x\nERROR tests/b.py\nFAILED no') == [
        'no', 'tests/a.py::t', 'tests/b.py']


def test_the_gate_is_red_only_for_what_fails_twice(tmp_path, monkeypatch):
    monkeypatch.setattr(grade.select_tasks, 'python_of', lambda scratch: sys.executable)
    d = tmp_path / 'co'
    (d / 'tests').mkdir(parents=True)
    (d / 'tests' / 'test_a.py').write_text(
        'import os\ndef test_flaky():\n    new = not os.path.exists("seen")\n    open("seen", "w").close()\n'
        '    assert not new\ndef test_bad():\n    assert not os.path.exists("bad")\n')
    suite = {'cmd': ['-q', '-p', 'no:cacheprovider', 'tests']}
    g = grade.run_gate(str(d), suite, {}, str(tmp_path))
    assert (g['ok'], g['failed'], g['flaky']) == (True, [], ['tests/test_a.py::test_flaky'])
    assert 'FAILED' not in g['out'] and '1 passed' in g['out']       # the board's merge queue goes by this text as well
    (d / 'bad').write_text('')
    g = grade.run_gate(str(d), suite, {}, str(tmp_path))
    assert (g['ok'], g['failed'], g['flaky']) == (False, ['tests/test_a.py::test_bad'], [])
    assert not os.listdir(tmp_path / 'gh')


def test_verdicts_need_the_size_and_the_direction():
    assert bench.verdict([(8, 10)] * 6)[1] == 'a'
    assert bench.verdict([(9.5, 10)] * 6)[1] == 'none'                      # under 10%
    assert bench.verdict([(1, 10)] * 4 + [(11, 10)] * 2)[1] == 'none'       # 4 of 6
    assert bench.verdict([(20, 10)] * 7 + [(9, 10)])[1] == 'b'
    assert bench.verdict([(8, 10)] * 3)[1] == 'a'                           # three lines: all of them
    assert bench.verdict([(5, 10)] * 2 + [(11, 10)])[1] == 'none'
    assert bench.verdict([(20, 10)])[1] == 'none'                           # one batch: no direction to count


def test_a_card_is_landed_only_with_its_children_and_merges():
    def it(i, **kw):
        return dict({'id': i, 'to': 'rb', 'state': 'done', 'parent': None, 'merge': None}, **kw)
    ok = arms.Board.is_landed
    assert ok({'R1': it('R1', merge={'state': 'merged'})}, 'R1')
    assert not ok({'R1': it('R1', merge={'state': 'pending'})}, 'R1')
    assert not ok({'R1': it('R1'), 'R2': it('R2', parent='R1', state='claimed')}, 'R1')
    assert ok({'R1': it('R1'), 'R2': it('R2', parent='R1', state='open', to='user')}, 'R1')
    assert not ok({'R1': it('R1', state='claimed', merge={'state': 'merged'})}, 'R1')


def test_landed_work_that_only_waits_for_a_restart_closes_and_lets_the_next_card_start(tmp_path, monkeypatch, capsys):
    """On a real board: R2 is posted `--after R1`, R3's work went into R1; R4 (branch not landed) and R5 (no branch) wait
    for a restart too and must stay."""
    import user_side
    from brickyard.board import Board
    fam = str(tmp_path / 'rb')
    b = Board(os.path.join(fam, '_board'))
    for i, after in enumerate([(), ['R1'], (), (), ()], 1):
        assert b.post('request', 'rb', 'user', f'task {i}', after=after)['id'] == f'R{i}'

    def wait(i, on, **kw):
        b.claim(i, 'rb', f'w{i}')
        b.wait(i, f'w{i}', on, 'done', **kw)
    rec = {'repo': str(tmp_path), 'base': 'master', 'branch': 'rb/x', 'shas': ['c' * 40]}
    wait('R1', ['restart:daemon', 'restart:console'], commit='c' * 7, extra={'merge': rec})
    wait('R3', ['after:R1'])
    wait('R4', ['restart:daemon'], commit='c' * 7, extra={'merge': dict(rec, branch='rb/y')})
    wait('R5', ['restart:daemon'])
    b.mark_merge('R1', 'merged', landed='d' * 40)

    def user(*args):
        capsys.readouterr()
        assert user_side.main([fam, *args]) == 0
        return json.loads(capsys.readouterr().out.splitlines()[-1])
    monkeypatch.setattr(sys.stdout, 'reconfigure', lambda **kw: None, raising=False)
    arm = arms.Board.__new__(arms.Board)
    items = {it['id']: it for it in user('state')}
    assert arm.only_restart_left(items) == ['R1']
    user('restarted', 'R1', 'R4', 'R5')                       # it lets go only what is on the trunk, whatever it is told
    items = {it['id']: it for it in user('state')}
    assert {i: it['state'] for i, it in items.items()} == {
        'R1': 'done', 'R2': 'open', 'R3': 'done', 'R4': 'claimed', 'R5': 'claimed'}
    assert [arm.is_landed(items, i) for i in ('R1', 'R2', 'R3', 'R4', 'R5')] == [True, False, True, False, False]
    from brickyard.board_waits import deps_done
    assert deps_done(b.fold()['R2'], b.fold())

    # hand() itself does it: the card posted after the first one lands as well
    did = []

    def side(cmd, *args):
        did.append(cmd)
        if cmd == 'submit':
            return {'id': f'R{did.count("submit")}'}
        if cmd == 'restarted':
            first.update(state='done', waiting=None)
            second.update(state='done')
        return [dict(first), dict(second)]
    base = {'to': 'rb', 'kind': 'request', 'parent': None}
    first = dict(base, id='R1', state='claimed', merge={'state': 'merged'}, waiting={'pending': ['restart:daemon']})
    second = dict(base, id='R2', state='open', merge=None, waiting=None)
    arm.dir = arm.fam = str(tmp_path)
    arm.card, arm.last, arm.POLL_S, arm.stats = {}, None, 0.01, {'max_parallel': 0, 'kills': 0, 'questions': 0}
    arm.user, arm.limit_check, arm.instances = side, lambda: None, lambda: []
    assert sorted(arm.hand([('I2', 'a'), ('I13', 'b')], time.time() + 5)) == ['I13', 'I2']
    assert did.count('restarted') == 1


def test_a_run_that_was_cut_off_ends_its_own_processes_only(tmp_path):
    kids = [subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(900)']) for _ in range(2)]
    try:
        common.note_proc(str(tmp_path), kids[0].pid)
        reused = dict(common.proc_mark(kids[1].pid), ctime=1.0)        # a pid some other program has by now
        common.write_json(str(tmp_path / 'procs.json'), common.read_json(str(tmp_path / 'procs.json')) + [reused])
        assert arms.end_left(str(tmp_path)) == 1
        kids[0].wait()
        assert kids[1].poll() is None
    finally:
        for k in kids:
            k.kill()
            k.wait()



def test_the_grading_env_has_the_copys_src_and_no_repository_around_its_temp_folder(tmp_path, monkeypatch):
    monkeypatch.setattr(grade.select_tasks, 'python_of', lambda scratch: sys.executable)
    monkeypatch.setattr(common, 'root', lambda: str(tmp_path))
    _repo(str(tmp_path / 'plan'))                                   # the scratch folder lies in the plan's repository
    d = tmp_path / 'plan' / 'co'
    (d / 'src' / 'only_here').mkdir(parents=True)
    (d / 'src' / 'only_here' / '__init__.py').write_text('')
    (d / 'tests').mkdir()
    (d / 'tests' / 'test_a.py').write_text(
        'import subprocess\nimport only_here\ndef test_a(tmp_path):\n'
        '    assert subprocess.run(["git", "-C", str(tmp_path), "rev-parse"]).returncode\n')
    assert grade.run_nodes(str(d), ['tests/test_a.py::test_a']) == {'tests/test_a.py::test_a': True}


def test_a_run_graded_again_loses_a_needless_rework_and_the_boards_own_card_is_no_work_on_the_task(tmp_path, monkeypatch):
    monkeypatch.setattr(common, 'root', lambda: str(tmp_path))
    d = tmp_path / 'r' / 'x'
    base = d / 'plans' / 'rb'
    title = '验收没过（任务 K1）。没过的验收测试：'
    ev = [dict(op='post', id='R1', title='t', **{'from': 'user'}), dict(op='post', id='R4', title='k', **{'from': 'reconcile'}),
          dict(op='claim', id='R1', instance='a'), dict(op='claim', id='R4', instance='b'),
          dict(op='merge', id='R1', state='merged', landed='one'), dict(op='post', id='R5', title=title, **{'from': 'user'}),
          dict(op='claim', id='R5', instance='c'), dict(op='merge', id='R5', state='merged', landed='two')]
    (base / '_board').mkdir(parents=True)
    (base / '_board' / 'board.jsonl').write_text(''.join(json.dumps(e) + '\n' for e in ev), encoding='utf-8')
    for n, (s, usd) in enumerate((('a', 1.0), ('b', 2.0), ('c', 4.0))):
        log(str(base / '_runtime' / 'claude' / s), 1, said('m', Read={'file_path': f'x/knowledge/e{n}.md'}), result(usd))
    bad = {'pass': False, 'failed': ['t'], 'broke': [], 'n': [1, 0]}
    rec = {'id': 'x', 'arm': 'board', 'steps': [{'id': 'K1', 'landed_s': 5.0, 'first': bad, 'rework': 1, 'final': bad}]}
    common.write_json(str(d / 'run.json'), rec)
    seen = []
    monkeypatch.setattr(bench.grade, 'grade', lambda repo, rev, *a: seen.append(rev) or {'pass': True})
    monkeypatch.setattr(common, 'git', lambda *a, **kw: 'sha')
    r = bench.regrade(rec, {'steps': [{'id': 'K1'}]}, 'ref')
    assert seen == ['one'] and r['steps'][0]['final']['pass'] and r['steps'][0]['rework'] == 0
    assert (bench.usd(r), bench.task_usd(r), r['usd_wasted_rework'], r['entries_opened']) == (3.0, 1.0, 4.0, ['e0.md'])
    # only a name the run's own knowledge folder holds is an entry
    assert bench.entries_read(r) == []
    (base / '.brickyard' / 'knowledge').mkdir(parents=True)
    (base / '.brickyard' / 'knowledge' / 'e0.md').write_text('x')
    assert bench.entries_read(dict(r, entries_opened=['RULE.md', 'e0.md'])) == ['e0.md']
    assert common.read_json(str(d / 'run-before-regrade.json'))['steps'][0]['rework'] == 1
    # one without the entries has no such card: it is estimated from the task's own part
    j = {'arm': 'board', 'exp': 'knowledge', 'steps': [{'hist_usd': 2.0}]}
    r.update(exp='knowledge', knowledge_commit='k', hist_usd=1.0)
    assert (bench.estimate(j, [r]), bench.estimate(dict(j, knowledge_commit='k'), [r])) == (2.0, 6.0)


def test_experiments_give_every_run_its_own_name_and_every_arm_the_same_steps():
    step = {'id': 'x', 'title': 't', 'text': 'do', 'hist_usd': 1.0}
    base = {'start': 's', 'suite': {}}
    tasks = {'chains': [dict(base, id=f'C{i}', steps=[step] * 3) for i in range(1, 7)],
             'independent': dict(base, tasks=[dict(step, id=f'I{i}') for i in range(1, 17)]),
             'knowledge': [dict(base, **dict(step, id=f'K{i}', knowledge_commit='k')) for i in range(1, 9)]}
    n = {e: bench.experiment(e, tasks) for e in ('chains', 'parallel', 'scale16', 'kill', 'knowledge')}
    assert {e: len(js) for e, js in n.items()} == {'chains': 36, 'parallel': 8, 'scale16': 1, 'kill': 2,
                                                   'knowledge': 32}
    assert [bool(j['knowledge_commit']) for j in n['knowledge']] == [True] * 16 + [False] * 16
    ids = [j['id'] for js in n.values() for j in js]
    lines = dict(tasks, chains=[], lines=tasks['chains'][:3])
    assert len(bench.experiment('chains', lines)) == 18
    assert len(set(ids)) == len(ids)
    recs = [{'id': f'chains-lead4-{t}-r1', 'exp': 'chains', 'state': 'done', 'dry': False} for t in ('C1', 'C1old')]
    assert bench.split_records('chains', lines, recs) == (recs[:1], recs[1:])     # another text: never in one mean
    assert bench.step_text(dict(step, interface='f()')).startswith('t\n\ndo\n\n验收测试')


CHILD = r'''
import json, sys
def say(**o): print(json.dumps(o), flush=True)
for line in sys.stdin:
    text = json.loads(line)["message"]["content"][0]["text"]
    if text == "die":
        sys.exit(3)
    if text == "agents":
        say(type="system", subtype="background_tasks_changed", tasks=[1, 2])
        say(type="result", subtype="success", result="waiting", total_cost_usd=1)
        say(type="system", subtype="background_tasks_changed", tasks=[])
        say(type="assistant", message={"content": []})
    say(type="result", subtype="success", result="did " + text, total_cost_usd=2)
'''


class Cli:
    def build_args(self, sid, cwd, env, first, name, resident):
        return [sys.executable, '-c', CHILD]

    def child_env(self, env):
        return common.clean_env()


def test_a_session_waits_for_its_background_agents_and_reports_its_end(tmp_path, monkeypatch):
    monkeypatch.setattr(session, 'QUIET_S', 0.2)
    s = session.Session(str(tmp_path / 's'), str(tmp_path), 'none', cli=Cli()).start()
    end = time.time() + 600
    try:
        assert s.ask('one', end)['text'] == 'did one'
        assert s.ask('agents', end)['text'] == 'did agents'       # not "waiting": two agents still ran
        assert s.max_jobs == 2
        with pytest.raises(EOFError):
            s.ask('die', end)
        assert [os.path.basename(f) for f in meter.turn_files(s.dir)] == ['turn-1.jsonl', 'turn-2.jsonl',
                                                                          'turn-3.jsonl']
    finally:
        s.close()


def test_no_run_starts_on_a_full_machine():
    assert common.machine_block(1, {'cpu': 10.0, 'free_gb': 3.0}) is None
    assert 'CPU' in common.machine_block(1, {'cpu': 90.0, 'free_gb': 30.0})
    assert 'GB free' in common.machine_block(16, {'cpu': 10.0, 'free_gb': 9.0})
    if os.name == 'nt':
        m = common.machine(0.2)
        assert 0 <= m['cpu'] <= 100 and m['free_gb'] > 0


def test_who_works_right_now_is_read_as_the_registry_writes_it(tmp_path):
    from brickyard.daemon.registry import Registry
    reg = Registry(str(tmp_path))
    for i, state, busy in (('a', 'active', True), ('b', 'active', False), ('c', 'stopped', True)):
        reg.instances[i] = {'id': i, 'state': state, 'turn': {'running': busy}}
    assert [r['id'] for r in arms.working(reg.instances.values())] == ['a']


def test_an_unattended_run_waits_for_the_window_and_stops_at_the_cap(monkeypatch):
    slept, answers = [], [75, 75, {'id': 'x'}]
    monkeypatch.setattr(bench, 'make', lambda *a, **kw: answers.pop(0))
    monkeypatch.setattr(bench.time, 'sleep', slept.append)
    assert bench.make_waiting({'id': 'x'}) == {'id': 'x'} and len(slept) == 2
    answers[:] = [75]
    monkeypatch.setattr(bench, 'refused_until', time.time() + 3 * 86400)      # a weekly limit: not worth staying for
    assert bench.make_waiting({'id': 'x'}) == 75 and len(slept) == 2
    todo = [{'id': i, 'arm': 'fresh', 'steps': [{'hist_usd': 2.0}]} for i in 'ab']
    ran = {'id': 'a', 'arm': 'fresh', 'state': 'done', 'hist_usd': 2.0, 'cost': {'usd': 5.0, 'usd_estimated': 1.0}}
    assert bench.projected(todo, [ran]) == 12.0
