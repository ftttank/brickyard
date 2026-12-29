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
from brickyard.daemon import goodversion, selfrestart  # noqa: E402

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


@pytest.mark.always
def test_a_good_version_that_fails_too_stops_there(copy, tmp_path):
    copy.ship('v = 2\n')
    rc, ran = run_launcher(copy, [1] * 6, tmp_path)
    assert (rc, len(ran), ran[-1]) == (1, 6, copy.good)
    assert rollback.pinned(copy.stable)['still'] and len(copy.toasts) == 2
    assert run_launcher(copy, [1], tmp_path)[0] == 1 and len(copy.toasts) == 2      # told once


def watch(copy, fdir, clock, **kw):
    return goodversion.Watch(fdir, 'daemon', copy={'sha': rollback.head(copy.stable), 'path': copy.stable},
                             clock=lambda: clock[0], toaster=copy.toast, **kw)


def fail_ticks(w, n=1):
    return [w.tick_failed(TRACE.format(n=n)) for _ in range(rollback.FAILS)]


@pytest.mark.always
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


@pytest.mark.always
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


@pytest.mark.always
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

    def wait(what, why):        # R11189: no deadline; only a launcher that ended (it gave up) can no longer get there
        while not what():
            assert p.poll() is None, f'{why}\n{log.read_text(encoding="utf-8", errors="replace")[-6000:]}'
            time.sleep(0.3)

    def job(title, to='scripts'):
        board.post('request', to, 'user', title, 'x')
    recs = []
    with open(log, 'a', encoding='utf-8') as out:
        p = subprocess.Popen([py, '-m', 'brickyard.daemon', '--family-dir', fdir, '--runtime', 'fake', '--runtime-opt',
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


# ---- R21429: a fast-forward of the run copy that fails half way (release.undo_half)
OLD, NEW = 'src/brickyard/old.py', 'src/brickyard/more/new.py'


def there(copy, name):
    with open(os.path.join(copy.stable, name), encoding='utf-8') as fh:
        return fh.read()


def local_changes(copy):
    return release._git(['-C', copy.stable, 'status', '--porcelain'])[1]


def half(on_fail=lambda: None, broken=None):
    """A git whose `merge --ff-only` stops after the files and the index, as when it cannot write the branch.
    `on_fail` runs right after it; the command `broken` fails."""
    def run(args, cwd=None, timeout=60):
        if args[2] == 'merge':
            rc, out = release._git(args[:2] + ['read-tree', '-m', '-u', 'HEAD', args[-1]])
            assert rc == 0, out
            on_fail()
            return 128, "fatal: update_ref failed for ref 'HEAD'"
        if args[2] == broken:
            return 1, f'{broken} is broken'
        return release._git(args, cwd=cwd, timeout=timeout)
    return run


@pytest.fixture
def next_version(copy):
    """The run copy has CORE and OLD; the version to take changes CORE, deletes OLD and adds NEW."""
    commit(copy.dev, OLD, 'old\n')
    assert release.follow(copy.dev, 'master')['status'] == 'moved'
    git('-C', copy.dev, 'rm', '-q', OLD)
    commit(copy.dev, NEW, 'new\n')
    commit(copy.dev, CORE, 'v = 2\n')
    return copy


@pytest.mark.parametrize('real', [False, pytest.param(True, marks=pytest.mark.skipif(
    os.name != 'nt', reason='only Windows refuses to replace a file that is open'))])
def test_a_half_done_update_is_taken_back_and_the_next_merge_followed(next_version, real):
    c = next_version
    if real:        # any program that has the branch file open is enough
        with open(os.path.join(c.stable, '.git', 'refs', 'heads', 'master'), encoding='utf-8'):
            first = release.follow(c.dev, 'master')
    else:
        first = release.follow(c.dev, 'master', run=half())
    assert (first['status'], first['new']) == ('error', first['old'])
    assert 'update_ref' in first['output'] and 'taken back' not in first['output']
    assert local_changes(c) == '' and (there(c, CORE), there(c, OLD)) == ('v = 1\n', 'old\n')
    assert not os.path.exists(os.path.join(c.stable, os.path.dirname(NEW)))
    commit(c.dev, CORE, 'v = 3\n')
    assert release.follow(c.dev, 'master')['status'] == 'moved'
    assert (there(c, CORE), there(c, NEW), local_changes(c)) == ('v = 3\n', 'new\n', '')


def test_the_users_files_in_the_run_copy_are_kept(next_version):
    c = next_version
    write(os.path.join(c.stable, NEW), 'new\n')         # untracked, in the way: git refuses before it changes anything
    assert release.follow(c.dev, 'master', run=lambda a, **kw: (1, 'refused') if a[2] == 'merge' else
                          release._git(a, **kw))['status'] == 'error'
    assert there(c, NEW) == 'new\n'
    os.remove(os.path.join(c.stable, NEW))

    def edit():
        for name in (CORE, OLD, NEW):
            write(os.path.join(c.stable, name), 'mine\n')
    assert release.follow(c.dev, 'master', run=half(edit))['status'] == 'error'     # edited while the update ran
    for _ in range(2):
        assert release.follow(c.dev, 'master')['status'] == 'dirty'
        assert [there(c, n) for n in (CORE, OLD, NEW)] == ['mine\n'] * 3


@pytest.mark.parametrize('command', ['read-tree', 'checkout-index'])
def test_a_half_done_update_that_cannot_be_taken_back_is_told(next_version, command):
    out = release.follow(next_version.dev, 'master', run=half(broken=command))
    assert out['status'] == 'error' and f'could not be taken back: {command} is broken' in out['output']


# ---- R21434: the same in a member's clones (memberhome.Repo, memberhome.KnowledgeRepo)
@pytest.fixture(params=['code', 'knowledge'])
def member(request, copy, tmp_path):
    """A member's clone on a version with CORE and OLD; the next one changes CORE, deletes OLD and adds NEW."""
    commit(copy.dev, OLD, 'old\n')
    home = str(tmp_path / 'home')
    repo = memberhome.Repo(copy.dev, home) if request.param == 'code' else memberhome.KnowledgeRepo(copy.dev, home)
    repo.pull()
    git('-C', copy.dev, 'rm', '-q', OLD)
    commit(copy.dev, NEW, 'new\n')
    commit(copy.dev, CORE, 'v = 2\n')
    copy.repo, copy.stable = repo, repo.path        # there() and local_changes() read it
    return copy


def held_pull(c):
    """A pull while another program has the branch: git has changed the files by the time it finds out."""
    lock = os.path.join(c.stable, '.git', 'refs', 'heads', 'master.lock')
    write(lock, '')
    try:
        with pytest.raises(memberhome.MemberError) as e:
            c.repo.pull()
    finally:
        os.remove(lock)
    return str(e.value)


def test_a_members_half_done_update_is_taken_back_and_the_next_one_taken(member):
    """What the member changed there is kept all the way."""
    c, other, gone = member, 'notes.md', 'gone.md'
    commit(c.dev, other, 'theirs\n')
    commit(c.dev, gone, 'x\n')
    c.repo.pull()
    write(os.path.join(c.stable, other), 'mine\n')
    write(os.path.join(c.stable, 'untracked.md'), 'mine\n')
    os.remove(os.path.join(c.stable, gone))
    changes = local_changes(c)
    git('-C', c.dev, 'rm', '-q', NEW)
    commit(c.dev, OLD, 'back\n')
    commit(c.dev, CORE, 'v = 3\n')
    assert 'taken back' not in held_pull(c)
    assert (there(c, CORE), local_changes(c), there(c, other)) == ('v = 2\n', changes, 'mine\n')
    assert there(c, NEW) == 'new\n' and not os.path.exists(os.path.join(c.stable, OLD))
    commit(c.dev, CORE, 'v = 4\n')
    c.repo.pull()                   # the next one, which touches none of the member's files, is taken
    assert (there(c, CORE), local_changes(c)) == ('v = 4\n', changes)
    commit(c.dev, other, 'theirs 2\n')
    with pytest.raises(memberhome.MemberError):
        c.repo.pull()
    assert (there(c, other), local_changes(c)) == ('mine\n', changes)
    git('-C', c.stable, 'checkout', '-q', '--', other, gone)
    c.repo.pull()
    git('-C', c.stable, '-c', 'user.name=me', '-c', 'user.email=me@example.com', 'commit', '-q', '--allow-empty',
        '-m', 'own')
    c.repo.pull()                   # nothing new there: a commit of its own is no fault
