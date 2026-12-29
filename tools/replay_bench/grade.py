"""The gate and the hidden tests (README "One run", 3 and 4). Both run in copies the arms never see, with the python and
the environment the tasks were picked with (select_tasks.py): `base_fail` and `fail_to_pass` hold only there."""
import os
import re
import shutil
import stat
import subprocess
import uuid

import common
import select_tasks

RERUN_MAX = 30       # more red tests than this are no flakes: not run again
WORKERS = 4          # pytest processes for the hidden tests


def gate_cmd(suite, python):
    """The one gate command. Tests that failed at the start already are left out."""
    cmd = [python, '-m', 'pytest'] + list(suite['cmd'])
    for n in suite.get('base_fail') or []:
        cmd += ['--deselect', n]
    return cmd


def _writable(fn, path, _exc):
    try:
        os.chmod(path, stat.S_IWRITE)
        fn(path)
    except OSError:
        pass


def failed_names(out):
    return sorted({n.split('@serial')[0] for n in re.findall(r'^(?:FAILED|ERROR) (\S+)', out, re.M)})


def run_gate(cwd, suite, env, scratch, timeout=3600):
    """The gate in checkout `cwd`, for every arm. What fails is run once more by itself and counts only when it fails
    again: the arms load the machine differently, and that must not show as bounces. -> {ok, failed, flaky, out}"""
    home = f'{common.posix(scratch)}/gh/{uuid.uuid4().hex[:8]}'
    try:
        e = dict(select_tasks.clean_env(common.posix(scratch), home), **(env or {}))
        e['PYTHONPATH'] = os.path.join(cwd, 'src')
        python = select_tasks.python_of(common.posix(scratch))

        def go(cmd):
            p = common.run(cmd, cwd=cwd, env=e, timeout=timeout, check=False)
            return p.returncode, p.stdout + p.stderr
        rc, out = go(gate_cmd(suite, python))
        red, flaky = failed_names(out), []
        if rc and 0 < len(red) <= RERUN_MAX:
            rc2, out2 = go([python, '-m', 'pytest', '-q', '-p', 'no:cacheprovider', *red])
            if not rc2:
                rc, red, flaky, out = 0, [], red, out2      # the merge queue reads `out` too: no FAILED line in a green gate
            elif failed_names(out2):
                still = failed_names(out2)
                red, flaky, out = still, [n for n in red if n not in still], out2
        return {'ok': rc == 0, 'failed': red, 'flaky': flaky, 'out': out}
    except subprocess.TimeoutExpired:
        return {'ok': False, 'failed': [], 'flaky': [], 'out': f'the suite did not end within {timeout} s'}
    finally:
        shutil.rmtree(home, onexc=_writable)


def export(repo, rev, dest):
    """`rev` of `repo` as a clone of its own (some tests ask git)."""
    if os.path.exists(dest):
        shutil.rmtree(dest, onexc=_writable)
    common.run(['git', '-c', 'core.longpaths=true', 'clone', '-q', '--no-hardlinks', common.posix(repo), dest])
    common.git(dest, 'checkout', '-q', '--detach', rev)
    return dest


def gate(repo, rev, suite, env, workdir):
    """-> {ok, failed, flaky, tail}: the gate on `rev`."""
    g = run_gate(export(repo, rev, os.path.join(workdir, 'gate')), suite, env, common.root())
    g['tail'] = g.pop('out')[-1500:]
    return g


def run_nodes(cwd, nodeids):
    """Run whole files (one missing node id would stop pytest) and read the listed tests -> {nodeid: passed}."""
    files = sorted({n.split('::')[0] for n in nodeids})
    files = [f for f in files if os.path.isfile(os.path.join(cwd, f))]
    if not files:
        return dict.fromkeys(nodeids, False)
    tree = common.posix(cwd)
    r = select_tasks.run_tests(common.posix(common.root()), tree, files, workers=WORKERS)
    shutil.rmtree(tree + '.home', onexc=_writable)
    other = [p for p in r['src'] if not p.lower().startswith(tree.lower() + '/')]
    if other:
        raise common.Void('bench', f'the hidden tests imported {other[0]}, not the copy under test')
    return {n: r['nodes'].get(n) == 'passed' for n in nodeids}


def grade(repo, rev, ref_repo, step, workdir):
    """The hidden tests of `step` on `rev` -> {pass, failed, broke, n}. A failing test is run once more: only one that
    fails twice counts, so a loaded machine is not held against an arm."""
    d = export(repo, rev, os.path.join(workdir, 'hidden'))
    common.git(d, 'fetch', '-q', '--no-tags', common.posix(ref_repo), step['ref'])
    for f in step['test_files']:
        if common.run(['git', '-C', d, 'checkout', 'FETCH_HEAD', '--', f], check=False).returncode:
            raise common.Void('bench', f'no hidden test file {f} at {step["ref"]}')
    p2p = list(step.get('pass_to_pass') or [])
    res = run_nodes(d, step['fail_to_pass'] + p2p)
    again = [n for n, ok in res.items() if not ok]
    if again:
        res.update(run_nodes(d, again))
    failed = [n for n in step['fail_to_pass'] if not res[n]]
    broke = [n for n in p2p if not res[n]]
    return {'pass': not failed and not broke, 'failed': failed, 'broke': broke,
            'n': [len(step['fail_to_pass']), len(p2p)]}
