"""The gate and the hidden tests (README "One run", 3 and 4). Both run in copies the arms never see."""
import os
import re
import shutil
import stat
import sys
import xml.etree.ElementTree as ET

import common

XDIST = ['-n', 'auto', '--dist', 'loadgroup']


def gate_cmd(suite):
    """The one gate command. Tests that failed at the start already are left out."""
    cmd = list((suite or {}).get('cmd') or [])
    if not cmd:
        cmd = [sys.executable, '-m', 'pytest', '-q', '-p', 'no:cacheprovider'] + XDIST
    elif cmd[0].startswith(('-', 'tests')):
        cmd = [sys.executable, '-m', 'pytest'] + cmd
    for n in (suite or {}).get('base_fail') or []:
        cmd += ['--deselect', n]
    return cmd


def test_env(cwd, extra=None):
    """As the merge queue runs a suite: no AB_*, the checkout's own src first."""
    e = common.clean_env(extra)
    e['PYTHONPATH'] = os.path.join(cwd, 'src')
    return e


def _writable(fn, path, _exc):
    try:
        os.chmod(path, stat.S_IWRITE)
        fn(path)
    except OSError:
        pass


def export(repo, rev, dest):
    """`rev` of `repo` as a clone of its own (some tests ask git)."""
    if os.path.exists(dest):
        shutil.rmtree(dest, onexc=_writable)
    common.run(['git', '-c', 'core.longpaths=true', 'clone', '-q', '--no-hardlinks', common.posix(repo), dest])
    common.git(dest, 'checkout', '-q', '--detach', rev)
    return dest


def failed_names(out):
    return sorted(set(re.findall(r'^(?:FAILED|ERROR) (\S+)', out, re.M)))


def gate(repo, rev, suite, env, workdir, timeout=3600):
    """-> {ok, failed, tail}: the gate on `rev`."""
    d = export(repo, rev, os.path.join(workdir, 'gate'))
    p = common.run(gate_cmd(suite), cwd=d, env=test_env(d, env), timeout=timeout, check=False)
    out = p.stdout + p.stderr
    return {'ok': p.returncode == 0, 'failed': failed_names(out), 'tail': out[-1500:]}


def _key(nodeid):
    f, *rest = nodeid.split('::')
    cls = (f[:-3] if f.endswith('.py') else f).replace('/', '.')
    return '.'.join([cls] + rest[:-1]), rest[-1] if rest else ''


def run_nodes(cwd, nodeids, env, timeout=1800):
    """Run whole files (one missing node id would stop pytest) and read the listed tests -> {nodeid: passed}."""
    files = sorted({n.split('::')[0] for n in nodeids})
    files = [f for f in files if os.path.isfile(os.path.join(cwd, f))]
    if not files:
        return dict.fromkeys(nodeids, False)
    xml = os.path.join(os.path.dirname(cwd), 'hidden.xml')
    if os.path.exists(xml):
        os.remove(xml)
    cmd = [sys.executable, '-m', 'pytest', '-q', '-p', 'no:cacheprovider', '--continue-on-collection-errors',
           f'--junitxml={xml}'] + XDIST + files
    common.run(cmd, cwd=cwd, env=test_env(cwd, env), timeout=timeout, check=False)
    got = {}
    if os.path.isfile(xml):
        for c in ET.parse(xml).getroot().iter('testcase'):
            got[(c.get('classname') or '', c.get('name') or '')] = not any(
                x.tag in ('failure', 'error', 'skipped') for x in c)
    return {n: bool(got.get(_key(n))) for n in nodeids}


def grade(repo, rev, ref_repo, step, env, workdir):
    """The hidden tests of `step` on `rev` -> {pass, failed, broke, n}. A failing test is run once more: only one that
    fails twice counts, so a loaded machine is not held against an arm."""
    d = export(repo, rev, os.path.join(workdir, 'hidden'))
    common.git(d, 'fetch', '-q', '--no-tags', common.posix(ref_repo), step['ref'])
    for f in step['test_files']:
        if common.run(['git', '-C', d, 'checkout', 'FETCH_HEAD', '--', f], check=False).returncode:
            raise common.Void('bench', f'no hidden test file {f} at {step["ref"]}')
    p2p = list(step.get('pass_to_pass') or [])
    res = run_nodes(d, step['fail_to_pass'] + p2p, env)
    again = [n for n, ok in res.items() if not ok]
    if again:
        res.update(run_nodes(d, again, env))
    failed = [n for n in step['fail_to_pass'] if not res[n]]
    broke = [n for n in p2p if not res[n]]
    return {'pass': not failed and not broke, 'failed': failed, 'broke': broke,
            'n': [len(step['fail_to_pass']), len(p2p)]}
