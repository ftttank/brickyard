"""R10306-4: the one launcher behind `daemon run`, the console and a member's runner."""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'src'))

from brickyard import launcher  # noqa: E402
from brickyard.lock import FileLock  # noqa: E402


def test_restart_code_starts_a_new_child_with_a_fresh_command(tmp_path):
    calls, built = [], []

    def command(n):
        built.append(n)
        return ['prog', str(n)], {'X': '1'}, str(tmp_path)

    def call(argv, env, cwd):
        calls.append((argv, env[launcher.ENV], env['X'], cwd))
        return launcher.RESTART if len(calls) < 3 else 7
    assert launcher.supervise(command, str(tmp_path / 'l.lock'), call=call, out=lambda m: None) == 7
    assert built == [0, 1, 2]                                  # the command is worked out again for every child
    assert [c[0] for c in calls] == [['prog', '0'], ['prog', '1'], ['prog', '2']]
    assert {c[1] for c in calls} == {str(os.getpid())}


def test_a_second_launcher_does_not_start(tmp_path):
    lock = str(tmp_path / 'l.lock')
    said, calls = [], []
    with FileLock(lock, timeout=1):
        rc = launcher.supervise(lambda n: (['p'], {}, None), lock, call=lambda *a, **k: calls.append(a) or 0,
                                out=said.append, lock_wait=0.2)
    assert rc == launcher.BUSY and calls == [] and 'another launcher' in said[0]


def test_no_restart_once_what_it_serves_is_gone(tmp_path):
    """R18800: a child asking for new code is not started again when its family is gone."""
    calls, said = [], []
    rc = launcher.supervise(lambda n: (['p'], {}, None), str(tmp_path / 'l.lock'),
                            call=lambda *a, **k: calls.append(a) or launcher.RESTART, out=said.append,
                            gone=lambda: True)
    assert rc == 0 and len(calls) == 1 and 'gone' in said[0]


def test_family_gone_and_watch(tmp_path):
    import threading
    fam = tmp_path / 'fam'
    assert launcher.family_gone(str(fam))                       # no folder
    (fam / '_board').mkdir(parents=True)
    assert launcher.family_gone(str(fam))                       # an empty board folder left behind
    (fam / '_board' / 'board.jsonl').write_text('', encoding='utf-8')
    assert not launcher.family_gone(str(fam))
    stopped = threading.Event()
    t = launcher.watch_family(str(fam), stopped.set, every=0.01)
    assert t is not None and not stopped.wait(0.1)
    (fam / '_board' / 'board.jsonl').unlink()
    assert stopped.wait()                                       # the folder deleted: the child is told to stop
    assert launcher.watch_family(str(tmp_path / 'none'), stopped.set) is None


def test_launchers_and_children_note_themselves_for_the_test_session(tmp_path, monkeypatch):
    monkeypatch.setenv(launcher.TEST_PROCS_ENV, str(tmp_path / 'procs'))
    env = {launcher.ENV: '1'}
    launcher.child_of(env)                                      # a given env (a test's): nothing noted
    assert not (tmp_path / 'procs').exists()
    monkeypatch.setenv(launcher.ENV, '1')
    assert launcher.child_of() == 1
    import json
    rec = json.loads((tmp_path / 'procs' / f'{os.getpid()}.json').read_text(encoding='utf-8'))
    assert rec['pid'] == os.getpid() and launcher.running({'launcher': rec})


def test_the_session_ends_what_was_noted(tmp_path):
    """R18800: conftest's end of session ends a noted process that still runs, and skips a pid now used by another."""
    import json
    import subprocess
    from conftest import end_test_procs
    real_py = getattr(sys, '_base_executable', None) or sys.executable
    p = subprocess.Popen([real_py, '-c', 'import time; time.sleep(120)'], stdin=subprocess.DEVNULL)
    try:
        d = tmp_path / 'procs'
        d.mkdir()
        (d / f'{p.pid}.json').write_text(json.dumps(launcher.info(p.pid)), encoding='utf-8')
        (d / f'{os.getpid()}.json').write_text(json.dumps(dict(launcher.info(os.getpid()), ctime=1.0)),
                                               encoding='utf-8')
        assert end_test_procs(str(d), own=True) == [p.pid]
        p.wait()
        assert not d.exists()
    finally:
        if p.poll() is None:
            p.kill()


def test_child_of_takes_the_variable_out():
    env = {launcher.ENV: '123', 'A': 'b'}
    assert launcher.child_of(env) == 123 and env == {'A': 'b'}
    assert launcher.child_of(env) is None
    assert launcher.child_of({launcher.ENV: 'x'}) == 0


def test_running_needs_the_same_process():
    rec = {'launcher': launcher.info(os.getpid())}
    assert launcher.running(rec)
    assert not launcher.running({'launcher': dict(rec['launcher'], ctime=1.0)})
    assert not launcher.running({}) and not launcher.running(None)
