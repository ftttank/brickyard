"""R8698-2: processes brickyard starts on its own run the [release] copy named in the machine config."""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'src'))

from brickyard import release  # noqa: E402
from brickyard.daemon import console, selfrestart, watchdog  # noqa: E402


def _copy(tmp_path, gui=True):
    root = tmp_path / 'stable'
    scripts = root / '.venv' / 'Scripts'
    scripts.mkdir(parents=True)
    (scripts / 'python.exe').write_text('')
    if gui:
        (scripts / 'pythonw.exe').write_text('')
    cfg = tmp_path / 'config.toml'
    cfg.write_text(f'[release]\npath = "{root.as_posix()}"\npython = "{(scripts / "python.exe").as_posix()}"\n'
                   '[user]\nlanguage = "item"\n', encoding='utf-8')
    return root, scripts, cfg


def test_no_release_section_keeps_this_checkout(tmp_path, monkeypatch):
    cfg = tmp_path / 'config.toml'
    cfg.write_text('[user]\nlanguage = "item"\n', encoding='utf-8')
    monkeypatch.setenv('AB_RELEASE', str(cfg))
    rec = {'argv': [sys.executable, '-m', 'brickyard.daemon', 'run'], 'pythonpath': release.SRC_DIR}
    assert release.target() is None
    assert release.retarget(rec) is rec
    assert release.python() == sys.executable and release.src_dir() == release.SRC_DIR


def test_off_and_missing_python_mean_no_run_copy(tmp_path, monkeypatch):
    root, scripts, cfg = _copy(tmp_path)
    monkeypatch.setenv('AB_RELEASE', 'off')
    assert release.target() is None
    monkeypatch.setenv('AB_RELEASE', str(cfg))
    assert release.target()['src'] == os.path.normpath(str(root / 'src'))
    (scripts / 'python.exe').unlink()
    assert release.target() is None          # a half-removed copy never takes over


def test_retarget_keeps_window_kind_and_other_fields(tmp_path, monkeypatch):
    root, scripts, cfg = _copy(tmp_path)
    monkeypatch.setenv('AB_RELEASE', str(cfg))
    d = {'argv': ['C:/py/python.exe', '-m', 'brickyard.daemon', '--family-dir', 'F', 'run'], 'pythonpath': 'dev/src',
         'cwd': 'C:/x', 'log': 'L'}
    r = release.retarget(d)
    assert r['argv'] == [os.path.normpath(str(scripts / 'python.exe')), '-m', 'brickyard.daemon', '--family-dir', 'F', 'run']
    assert r['pythonpath'] == os.path.normpath(str(root / 'src')) and r['cwd'] == 'C:/x' and r['log'] == 'L'
    assert d['argv'][0] == 'C:/py/python.exe'                       # the record itself is not changed
    c = release.retarget({'argv': ['C:/py/pythonw.exe', '-m', 'brickyard.ui', '--port', '8765']})
    assert c['argv'][0] == os.path.normpath(str(scripts / 'pythonw.exe'))
    dev = tmp_path / 'dev' / 'src'
    (dev / 'brickyard').mkdir(parents=True)
    (dev / 'brickyard' / '__init__.py').write_text('')
    m = release.retarget(dict(d, cwd=str(dev)))   # `-m` would import the dev copy from its cwd
    assert m['cwd'] == os.path.normpath(str(root / 'src'))
    other = {'argv': ['C:/py/python.exe', 'tool.py']}
    assert release.retarget(other) is other                          # only `-m brickyard…` starts are moved


def test_starts_and_restarts_use_the_run_copy(tmp_path, monkeypatch):
    root, scripts, cfg = _copy(tmp_path)
    monkeypatch.setenv('AB_RELEASE', str(cfg))
    fdir = tmp_path / 'fam'
    fdir.mkdir()
    seen = []

    def spawn(argv, log, cwd=None, env=None):
        seen.append((argv[0], env['PYTHONPATH'].split(os.pathsep)[0]))
        return 999999, 'test'

    rec = {'argv': ['C:/py/python.exe', '-m', 'brickyard.daemon', 'run'], 'pythonpath': 'dev/src', 'pid': 1}
    watchdog.start_daemon(str(fdir), rec, spawn=spawn, wait_s=0)
    watchdog.start_console(str(fdir), {'argv': ['C:/py/pythonw.exe', '-m', 'brickyard.ui']}, spawn=spawn, wait_s=0)
    monkeypatch.setattr(selfrestart.detach, 'spawn', spawn)
    selfrestart._spawn(rec, str(fdir))
    console._spawn({'argv': ['C:/py/pythonw.exe', '-m', 'brickyard.ui'], 'pythonpath': 'dev/src'}, str(fdir))
    src = os.path.normpath(str(root / 'src'))
    py, pyw = os.path.normpath(str(scripts / 'python.exe')), os.path.normpath(str(scripts / 'pythonw.exe'))
    assert seen == [(py, src), (pyw, src), (py, src), (pyw, src)]


def test_watchdog_task_runs_the_run_copy(tmp_path, monkeypatch):
    root, scripts, cfg = _copy(tmp_path)
    monkeypatch.setenv('AB_RELEASE', str(cfg))
    exe, args = watchdog.task_command(str(tmp_path / 'fam'))
    if os.name == 'nt':
        assert exe == os.path.normpath(str(scripts / 'pythonw.exe'))
    assert os.path.normpath(str(root / 'src')) in args and selfrestart.SRC_DIR not in args


def test_elsewhere_is_false_inside_the_run_copy(tmp_path, monkeypatch):
    root, scripts, cfg = _copy(tmp_path)
    monkeypatch.setenv('AB_RELEASE', str(cfg))
    assert release.elsewhere()                                     # this checkout is not the run copy
    assert not release.elsewhere(here=str(root / 'src'))
    monkeypatch.setenv('AB_RELEASE', 'off')
    assert not release.elsewhere()


def test_daemon_from_another_checkout_hands_over_to_the_run_copy(tmp_path, monkeypatch):
    from brickyard.daemon import cli
    root, scripts, cfg = _copy(tmp_path)
    fdir = tmp_path / 'fam'
    (fdir / '_board').mkdir(parents=True)
    logged, calls = [], []

    def hand_over(f, rec, rel, reacq):
        calls.append(rec)
        return True, 'handed over'

    monkeypatch.setenv('AB_RELEASE', 'off')
    assert cli._to_run_copy(str(fdir), {'pid': 1}, None, None, logged.append, hand_over=hand_over) is False
    assert calls == [] and logged == []
    monkeypatch.setenv('AB_RELEASE', str(cfg))
    assert cli._to_run_copy(str(fdir), {'pid': 1}, None, None, logged.append, hand_over=hand_over) is True
    assert logged[-1]['id'] == 'run-copy' and logged[-1]['ok'] is True
    failed = lambda *a: (False, 'the new daemon exited at once')
    assert cli._to_run_copy(str(fdir), {'pid': 1}, None, None, logged.append, hand_over=failed) is False
