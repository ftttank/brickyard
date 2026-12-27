"""R19954: a machine goes back to its last good version when a new one does not work there (rollback.py,
daemon/goodversion.py, launcher.supervise's guard). Real git copies; test_a_real_daemon... is the whole way with a real
daemon on a real copy of this program."""
import os
import shutil
import subprocess
import sys
import time

import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(os.path.dirname(HERE), 'src'))

from realprocs import end_recorded  # noqa: E402
from test_mergequeue import commit, write  # noqa: E402
from test_ui import make_family  # noqa: E402
from test_worktrees import git  # noqa: E402

from brickyard import launcher, memberhome, release, rollback  # noqa: E402
from brickyard.board import Board  # noqa: E402
from brickyard.daemon import goodversion, selfrestart, watchdog  # noqa: E402
from brickyard.daemon.registry import Registry  # noqa: E402

CORE = 'src/brickyard/core.py'
TRACE = 'Traceback:\n  File "/x/brickyard/core.py", line {n}, in go\nValueError: bad row {n}\n'


@pytest.fixture
def copy(tmp_path, monkeypatch):
    """dev -> stable (the run copy), its first version good, a second one on trial."""
    dev, stable = str(tmp_path / 'dev'), str(tmp_path / 'stable')
    git('init', '-q', '-b', 'master', dev)
    for k, v in (('user.email', 'me@example.com'), ('user.name', 'me')):
        git('-C', dev, 'config', k, v)
    good = commit(dev, CORE, 'v = 1\n')
    git('clone', '-q', dev, stable)
    cfg = tmp_path / 'config.toml'
    cfg.write_text(f'[release]\npath = "{stable.replace(os.sep, "/")}"\npython = "{sys.executable.replace(os.sep, "/")}"\n',
                   encoding='utf-8')
    monkeypatch.setenv('AB_RELEASE', str(cfg))
    assert rollback.confirm(stable, good, 'daemon')

    class C:
        toasts = []

        def ship(self, text):
            sha = commit(dev, CORE, text)
            return sha, release.follow(dev, 'master')['status']
    c = C()
    c.dev, c.stable, c.good, c.toast = dev, stable, good, lambda *a: c.toasts.append(a)
    c.toasts = []
    return c


def run_launcher(copy, exits, tmp_path):
    """A launcher whose children end with `exits` in turn. -> (its exit code, the versions the children ran)."""
    ran = []

    def call(argv, env, cwd):
        ran.append(env[launcher.COPY_ENV].partition('|')[0])
        rc = exits[len(ran) - 1]
        return rc() if callable(rc) else rc
    guard = rollback.Guard(copy.stable, 'daemon', toaster=copy.toast, sleep=lambda s: None)
    rc = launcher.supervise(lambda n: (['p'], {}, None), str(tmp_path / 'l.lock'), call=call, out=lambda m: None,
                            guard=guard)
    return rc, ran


def test_a_version_that_keeps_crashing_is_left_and_not_tried_again_until_the_repair(copy, tmp_path):
    bad, status = copy.ship('v = 2\n')
    assert status == 'moved'
    rc, ran = run_launcher(copy, [1, 1, 1, 0], tmp_path)
    assert (rc, ran) == (0, [bad, bad, bad, copy.good])
    pin = rollback.pinned(copy.stable)
    assert (pin['bad'], pin['good'], pin['repeat'], len(copy.toasts)) == (bad, copy.good, False, 1)
    _, status = copy.ship('v = 3\n')                                # another merge: still the good version
    assert (status, rollback.head(copy.stable)) == ('pinned', copy.good)
    rollback.release(copy.stable)
    assert release.follow(copy.dev, 'master')['status'] == 'moved'


def test_what_is_no_fault_of_a_new_version_leaves_it(copy, tmp_path):
    assert run_launcher(copy, [1], tmp_path)[0] == 1                # the good version crashed: the watchdog's, as before
    bad, _ = copy.ship('v = 2\n')
    for rc in (0, launcher.BUSY, launcher.NOT_CODE, 0xC000013A):    # stopped, a port taken, Ctrl-C
        assert run_launcher(copy, [rc], tmp_path) == (rc, [bad])
    assert run_launcher(copy, [1, 1, 0], tmp_path)[0] == 0          # fewer than FAILS
    assert rollback.head(copy.stable) == bad and not rollback.pinned(copy.stable)
    write(os.path.join(copy.stable, *CORE.split('/')), 'v = "by hand"\n')       # local changes are never lost
    assert run_launcher(copy, [1], tmp_path)[0] == 1
    with open(os.path.join(copy.stable, *CORE.split('/')), encoding='utf-8') as fh:
        assert fh.read() == 'v = "by hand"\n'
    assert not rollback.pinned(copy.stable) and len(copy.toasts) == 1


def test_a_good_version_that_fails_too_stops_there(copy, tmp_path):
    copy.ship('v = 2\n')
    rc, ran = run_launcher(copy, [1] * 6, tmp_path)
    assert (rc, len(ran), ran[-1]) == (1, 6, copy.good)
    assert rollback.pinned(copy.stable)['still'] and len(copy.toasts) == 2
    assert run_launcher(copy, [1], tmp_path)[0] == 1 and len(copy.toasts) == 2      # told once


def test_a_daemon_the_watchdog_stops_as_hung_counts_too(copy):
    bad, _ = copy.ship('v = 2\n')
    said = [watchdog._hung('fam', {'head': bad}, 'stuck: tick has run for 31m') for _ in range(rollback.FAILS)]
    assert said[:-1] == ['', ''] and 'last good version' in said[-1]
    assert rollback.head(copy.stable) == copy.good


def test_the_same_fault_has_the_same_key():
    assert rollback.fault_key(TRACE.format(n=3)) == rollback.fault_key('other output\n' + TRACE.format(n=44))
    assert rollback.fault_key(TRACE.format(n=3)) != rollback.fault_key(TRACE.format(n=3).replace('row', 'name'))


def watch(copy, fdir, clock, **kw):
    return goodversion.Watch(fdir, 'daemon', copy={'sha': rollback.head(copy.stable), 'path': copy.stable},
                             clock=lambda: clock[0], toaster=copy.toast, **kw)


def fail_ticks(w, n=1):
    return [w.tick_failed(TRACE.format(n=n)) for _ in range(rollback.FAILS)]


def test_failing_ticks_go_back_and_the_card_decides_when_to_try_again(copy, tmp_path):
    fdir = make_family(str(tmp_path / 'f'), {'worktrees': {'scripts': {'repo': copy.dev, 'base': 'master'}}})
    board, clock = Board(os.path.join(fdir, '_board')), [time.time()]
    bad, _ = copy.ship('v = 2\n')
    assert fail_ticks(watch(copy, fdir, clock)) == [False, False, True]
    w = watch(copy, fdir, clock)
    assert w.tick_ok() is False and not board.fold()                # not yet: the good version may fail too
    clock[0] += 100
    w.tick_ok()
    pin = rollback.pinned(copy.stable)
    card = board.fold()[pin['item']]
    assert (card['to'], card['kind']) == ('scripts', 'request') and card['modify']
    assert 'ValueError: bad row' in card['body'] and bad[:7] in card['body']
    assert [i['kind'] for i in board.fold().values() if i['to'] == 'user'] == ['notice']
    w.tick_ok()
    assert len(board.fold()) == 2 and rollback.pinned(copy.stable)  # posted once, waits for the repair
    fixed, status = copy.ship('v = 3\n')
    assert status == 'pinned'
    board.claim(pin['item'], 'scripts', 'i-1')
    board.done(pin['item'], 'i-1', 'fixed')
    w.tick_ok()
    assert not rollback.pinned(copy.stable) and rollback.head(copy.stable) == fixed
    # the same fault again: only a question, and the answer decides
    assert fail_ticks(watch(copy, fdir, clock), n=9)[-1] is True
    clock[0] += 1000
    w = watch(copy, fdir, clock)
    w.tick_ok()
    pin = rollback.pinned(copy.stable)
    ask = board.fold()[pin['item']]
    assert pin['repeat'] and ask['to'] == 'user' and len(board.fold()) == 3
    board.claim(ask['id'], 'user', 'ui')
    board.done(ask['id'], 'ui', 'repair: ')
    w.tick_ok()
    card = board.fold()[rollback.pinned(copy.stable)['item']]
    assert card['to'] == 'scripts' and rollback.head(copy.stable) == copy.good


def test_only_a_job_done_makes_a_version_good(copy, tmp_path):
    fdir = make_family(str(tmp_path / 'f'), {})
    clock = [time.time()]
    new, _ = copy.ship('v = 2\n')
    w = watch(copy, fdir, clock)

    def has(**rec):
        reg = Registry(fdir)
        reg.instances['i'] = dict({'id': 'i', 'workload': 'dev', 'state': 'active', 'started_t': clock[0] + 1}, **rec)
        reg.save()
        w.tick_ok()
        return rollback.read(copy.stable)['good'] == new
    assert not has(turn={'n': 1, 'running': True})
    clock[0] += 10 ** 6                                             # however long it runs
    assert not has(turn={'n': 1, 'running': True})
    assert not has(turn={'n': 1, 'ended_t': clock[0]}, last_error='x')
    assert not has(turn={'n': 1, 'ended_t': clock[0]}, started_t=w.since - 5)       # the version before started it
    assert has(turn={'n': 1, 'ended_t': clock[0]})


def test_a_members_clone_goes_back_and_waits_too(copy, tmp_path):
    """The member's machine judges by its own copy: the owner's stays where it is."""
    repo = memberhome.Repo(copy.dev, str(tmp_path / 'home'))
    repo.pull()
    rollback.confirm(repo.path, repo.head(), 'executor')
    bad = commit(copy.dev, CORE, 'v = 2\n')
    repo.pull()
    assert repo.head() == bad and release.follow(copy.dev, 'master')['status'] == 'moved'
    assert rollback.failed(repo.path, bad, 'executor', 'x', times=3, toaster=copy.toast) == 'back'
    repo.pull()
    assert (repo.head(), rollback.head(copy.stable)) == (copy.good, bad)

    class Host:             # what the executor's port to the host is asked
        posts, items = [], {}

        def post(self, kind, to, frm, title, body='', **kw):
            self.posts.append((kind, to, kw))
            self.items[f'R{len(self.posts)}'] = {'state': 'open'}
            return {'id': f'R{len(self.posts)}'}

        def fold(self):
            return self.items
    host, moved, clock = Host(), [], [time.time() + 100]
    w = goodversion.Watch(str(tmp_path / 'home' / 'fam'), 'executor', board=host, member=True, name='pc-2',
                          moved=lambda: moved.append(1), copy={'sha': copy.good, 'path': repo.path},
                          clock=lambda: clock[0], toaster=copy.toast)
    w.tick_ok()
    assert [p[:2] for p in host.posts] == [('request', 'fam'), ('notice', 'user')]
    host.items['R1'] = {'state': 'claimed', 'merge': {'state': 'merged'}}       # waits on its own restart: merged counts
    w.tick_ok()
    assert moved == [1] and not rollback.pinned(repo.path)


def test_a_child_of_an_old_launcher_gets_a_new_one(copy, monkeypatch, tmp_path):
    started = []
    monkeypatch.setattr('brickyard.detach.stdout_path', lambda: str(tmp_path / 'log'))
    monkeypatch.setattr(launcher, 'OLD', False)
    monkeypatch.setattr(launcher, 'COPY', None)

    def child(copy_env):
        monkeypatch.setenv(launcher.ENV, '1')
        if copy_env is None:
            monkeypatch.delenv(launcher.COPY_ENV, raising=False)
        else:
            monkeypatch.setenv(launcher.COPY_ENV, copy_env)
        launcher.child_of()
        return launcher.renew('brickyard.daemon', ['run'], str(tmp_path / 'own.log'),
                              spawn=lambda argv, log, **k: started.append(argv + [os.path.basename(log)]) or (1, 'x'))
    assert child(None) is True and started[0][1:] == ['-m', 'brickyard.daemon', 'run', 'log']
    assert child('') is False and child(f'abc|{copy.stable}') is False and len(started) == 1
    assert launcher.COPY == {'sha': 'abc', 'path': copy.stable}
    monkeypatch.setattr('brickyard.detach.stdout_path', lambda: None)
    assert child(None) is False and len(started) == 1       # its output is a terminal
    monkeypatch.setattr(sys, 'stdout', None)                # under pythonw the old launcher passed it no output
    assert child(None) is True and started[1][-1] == 'own.log'


def test_a_real_daemon_leaves_a_broken_version_and_comes_back_with_the_repair(tmp_path, monkeypatch):
    """The whole way: a job makes the version good; a version that cannot start goes back by itself and posts its card;
    the closed card lets the repaired version in, and a job makes that one good."""
    root, dev, stable = os.path.dirname(HERE), str(tmp_path / 'dev'), str(tmp_path / 'stable')
    for d in ('src', 'adapters', 'prompts'):
        shutil.copytree(os.path.join(root, d), os.path.join(dev, d), ignore=shutil.ignore_patterns('__pycache__'))
    gv = os.path.join(dev, 'src', 'brickyard', 'daemon', 'goodversion.py')
    with open(gv, encoding='utf-8') as fh:
        text = fh.read()
    assert 'SETTLE_S = 60.0' in text
    write(gv, text.replace('SETTLE_S = 60.0', 'SETTLE_S = 1.0'))
    git('init', '-q', '-b', 'master', dev)
    git('-C', dev, 'config', 'core.autocrlf', 'false')
    git('-C', dev, 'add', '-A')
    git('-C', dev, 'commit', '-q', '-m', 'v1')
    git('clone', '-q', dev, stable)
    py = getattr(sys, '_base_executable', None) or sys.executable       # as test_daemon_restart: no venv launcher
    cfg = tmp_path / 'config.toml'
    cfg.write_text(f'[release]\npath = "{stable.replace(os.sep, "/")}"\npython = "{py.replace(os.sep, "/")}"\n',
                   encoding='utf-8')
    monkeypatch.setenv('AB_RELEASE', str(cfg))
    fdir = make_family(str(tmp_path / 'f'), {'interval': '1s', 'require_approval': [], 'owner_executor': False,
                                             'worktrees': {'scripts': {'repo': dev, 'base': 'master'}}})
    board, log = Board(os.path.join(fdir, '_board')), tmp_path / 'daemon.out.txt'
    env = dict(os.environ, PYTHONPATH=os.path.join(stable, 'src'))
    env.pop('AB_PROMPTS')
    end = time.time() + 150

    def wait(what, why):
        while not what():
            assert time.time() < end, f'{why}\n{log.read_text(encoding="utf-8", errors="replace")[-6000:]}'
            time.sleep(0.3)

    def job(title, to='scripts'):
        board.post('request', to, 'user', title, 'x')
    recs = []
    with open(log, 'a', encoding='utf-8') as out:
        subprocess.Popen([py, '-m', 'brickyard.daemon', '--family-dir', fdir, '--runtime', 'fake', '--runtime-opt',
                          'auto_finish=true', 'run'], env=env, stdin=subprocess.DEVNULL, stdout=out,
                         stderr=subprocess.STDOUT, cwd=str(tmp_path))
    try:
        wait(lambda: selfrestart.read_record(fdir), 'no daemon')
        recs.append(selfrestart.read_record(fdir)['launcher'])
        v1 = rollback.head(stable)
        job('first')
        wait(lambda: rollback.read(stable).get('good') == v1, 'the first version was not confirmed')
        core = 'src/brickyard/daemon/core.py'
        with open(os.path.join(dev, *core.split('/')), encoding='utf-8') as fh:
            works = fh.read()
        bad = commit(dev, core, works + '\nraise RuntimeError("broken on purpose")\n')
        assert release.follow(dev, 'master')['status'] == 'moved'
        job('second')
        wait(lambda: (rollback.pinned(stable) or {}).get('item'), 'it did not go back and tell')
        pin = rollback.pinned(stable)
        assert (pin['bad'], pin['good'], rollback.head(stable)) == (bad, v1, v1)
        assert 'broken on purpose' in board.fold()[pin['item']]['body']
        v3 = commit(dev, core, works + '\n# repaired\n')
        assert release.follow(dev, 'master')['status'] == 'pinned'
        board.cancel(pin['item'], 'ui', 'closed by the test')
        wait(lambda: rollback.head(stable) == v3, 'the repaired version was not taken')
        wait(lambda: (selfrestart.read_record(fdir) or {}).get('head') == v3, 'the daemon does not run it')
        job('third', 'female')       # the first two still hold the places of scripts
        wait(lambda: rollback.read(stable).get('good') == v3, 'the repaired version was not confirmed')
        assert not rollback.pinned(stable)
    finally:
        rec = selfrestart.read_record(fdir)
        end_recorded(recs)
        end_recorded([rec] if rec else [])
