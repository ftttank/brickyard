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
