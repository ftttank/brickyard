"""replay_bench: what every arm shares (README.md): model, tools, rules, folders, a clean environment, processes."""
import json
import os
import shutil
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(os.path.dirname(HERE))
SRC = os.path.join(REPO, 'src')
if SRC not in sys.path:
    sys.path.insert(0, SRC)

MODEL = 'claude-opus-5-6'
EFFORT = 'medium'
PERMISSION_MODE = 'auto'
TOOLS = ['Bash', 'PowerShell', 'Read', 'Edit', 'Write', 'Grep', 'Glob', 'ToolSearch', 'TaskStop', 'Monitor', 'Agent']
GIT_OPS = ('status', 'diff', 'log', 'show', 'add', 'commit', 'merge', 'rebase', 'cherry-pick', 'branch', 'switch',
           'checkout', 'worktree add', 'worktree list')
ALLOW = (['Bash(python -m pytest *)'] + [f'Bash(git {op} *)' for op in GIT_OPS]
         + [f'Bash(git -C * {op} *)' for op in GIT_OPS])
DENY_GIT = ('push*', 'reset --hard*', 'branch -D*', 'branch -d*', 'worktree remove*', 'clean*')
DENY = [f'Bash(git {x})' for x in DENY_GIT] + [f'Bash(git -C * {x})' for x in DENY_GIT]
PORTS = '47400-47499'      # the live daemons use 47200-47299, the tests 47600+

NO_ANSWER = '没有人能回答。技术细节你自己定，按你推荐的做，写明理由，继续做完。'
RULES = """规则（每种做法都一样）：
- 只用这个仓库和这段任务文字里的内容。不要读仓库以外的文件夹，不要上网。
- 改动要带上测试，并且提交。只跑和改动相关的测试；全套测试由验收关口跑，不用你跑。
- 没有人能回答问题：技术细节自己定，写明理由，做完为止。"""

STEP_LIMIT_S = 90 * 60
BATCH_LIMIT_S = 5 * 3600
MAX_BOUNCES = 3
USAGE_STOP = 80.0          # no run starts at this share of the 5-hour window ...
USAGE_CEIL = 95.0          # ... or when its estimate would take the window past this
USD_PER_WINDOW = 65.0      # one full 5-hour window at list price (measured 2026-12-25)
EXIT_LIMIT = 75            # bench.py: waiting for the window


class Void(Exception):
    """This run does not count (README "Runs that do not count"): `reason` = limit | leak | bench."""
    def __init__(self, reason, detail='', resets_t=None):
        super().__init__(f'{reason}: {detail}')
        self.reason, self.detail, self.resets_t = reason, detail, resets_t


def posix(p):
    return os.path.abspath(p).replace(os.sep, '/')


def plan_dir():
    d = os.environ.get('RB_PLAN_DIR') or os.environ.get('AB_FAMILY_DIR') or os.environ.get('AB_PLAN_DIR')
    if not d:
        raise SystemExit('set RB_PLAN_DIR to the plan folder that holds outputs/replay-bench/tasks.json')
    return os.path.abspath(d)


def root():
    return os.path.join(plan_dir(), '_scratch', 'rb')


def tasks_path():
    return os.environ.get('RB_TASKS') or os.path.join(plan_dir(), 'outputs', 'replay-bench', 'tasks.json')


def read_json(path, default=None):
    try:
        with open(path, encoding='utf-8') as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return default


def write_json(path, data):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + '.tmp'
    with open(tmp, 'w', encoding='utf-8', newline='\n') as fh:
        json.dump(data, fh, ensure_ascii=False, indent=1)
    os.replace(tmp, path)


def clean_env(extra=None):
    """This process's environment without what a daemon or an agent session put there."""
    drop = ('PYTHONPATH', 'CLAUDECODE', 'CONTEXT_GUARD_WINDOW', 'BRICKYARD_TEST_PROCS')
    e = {k: v for k, v in os.environ.items()
         if not k.startswith(('AB_', 'RB_', 'CLAUDE_CODE_', 'BRICKYARD_')) and k not in drop}
    e.update(PYTHONIOENCODING='utf-8', PYTHONUTF8='1')
    e.update(extra or {})
    return e


def quiet():
    return {'creationflags': 0x08000000} if os.name == 'nt' else {}


def run(cmd, cwd=None, env=None, timeout=600, check=True):
    p = subprocess.run(cmd, cwd=cwd, env=env or clean_env(), capture_output=True, text=True, encoding='utf-8',
                       errors='replace', timeout=timeout, stdin=subprocess.DEVNULL, **quiet())
    if check and p.returncode:
        raise RuntimeError(f'{cmd}: exit {p.returncode}: {(p.stderr or p.stdout)[-800:]}')
    return p


def git(cwd, *args, check=True):
    return run(['git', '-c', 'core.longpaths=true', '-C', cwd, *args], check=check).stdout.strip()


def make_repo(ref_repo, sha, dest):
    """A repository with `sha` and its ancestors only: nothing later can be found in it."""
    os.makedirs(dest)
    git(dest, 'init', '-q', '-b', 'master')
    for k, v in (('core.longpaths', 'true'), ('user.name', 'bench'), ('user.email', 'bench@example.invalid'),
                 ('gc.auto', '0'), ('core.autocrlf', 'false')):
        git(dest, 'config', k, v)
    git(dest, 'fetch', '-q', '--no-tags', posix(ref_repo), f'{sha}:refs/heads/start')
    git(dest, 'reset', '-q', '--hard', 'start')
    left = [r for r in git(dest, 'for-each-ref', '--format=%(refname)').splitlines()
            if r not in ('refs/heads/master', 'refs/heads/start')]
    if left:
        raise RuntimeError(f'{dest}: unexpected refs {left}')
    fetch_head = os.path.join(dest, '.git', 'FETCH_HEAD')     # names the reference repository's folder
    if os.path.exists(fetch_head):
        os.remove(fetch_head)
    return dest


def pin_brickyard(sha=None):
    """A copy of brickyard at one commit: what the `board` arm runs, so a merge on the live side changes nothing."""
    sha = git(REPO, 'rev-parse', sha or 'HEAD')
    d = os.path.join(root(), 'pin', sha[:10])
    if not os.path.isfile(os.path.join(d, '.complete')):
        shutil.rmtree(d, ignore_errors=True)
        os.makedirs(d)
        tar = d + '.tar'
        git(REPO, 'archive', '--format=tar', '-o', tar, sha)
        shutil.unpack_archive(tar, d, 'tar')
        os.remove(tar)
        with open(os.path.join(d, '.complete'), 'w') as fh:
            fh.write(sha)
    return d, sha


# ---------------------------------------------------------------- processes: only our own are ever ended
def proc_mark(pid):
    from brickyard.procs import proc_ctime, proc_exe
    return {'pid': pid, 'ctime': proc_ctime(pid), 'exe': proc_exe(pid)}


def note_proc(folder, pid):
    """Remember a process a run started, so that arms.end_left finds it even when this bench is gone."""
    p = os.path.join(folder, 'procs.json')
    write_json(p, (read_json(p) or []) + [proc_mark(pid)])


def end_tree(rec):
    """End the process tree of a process this bench started: same pid, creation time and program. -> ended?"""
    from brickyard.procs import same_process
    if not rec or not rec.get('pid') or not rec.get('ctime') \
            or not same_process(rec['pid'], rec['ctime'], rec.get('exe')):
        return False
    if os.name == 'nt':
        subprocess.run(['taskkill', '/PID', str(rec['pid']), '/T', '/F'], capture_output=True, **quiet())
    else:
        import signal
        try:
            os.killpg(int(rec['pid']), signal.SIGKILL)
        except OSError:
            os.kill(int(rec['pid']), signal.SIGKILL)
    return True


# ---------------------------------------------------------------- the 5-hour window
def live_usage(now=None):
    """-> (pct, resets_t) of the 5-hour window: the newest reading of any family beside the plan (read only)."""
    now = now or time.time()
    best = None
    fams = os.path.dirname(plan_dir())
    for n in os.listdir(fams):
        d = read_json(os.path.join(fams, n, '_runtime', 'instances.json'), {}) or {}
        w = ((d.get('plan_usage') or {}).get('windows') or {}).get('five_hour')
        if w and (best is None or w['t'] > best['t']):
            best = w
    if not best or (best.get('resets_t') or 0) <= now:
        return 0.0, None
    return best['pct'], best['resets_t']


def usage_block(est_usd, own=None, now=None):
    """-> None when a run of about `est_usd` may start, else (pct, resets_t). `own`: the last run's own reading."""
    now = now or time.time()
    pct, resets = live_usage(now)
    if own and (own.get('resets_t') or 0) > now:
        pct, resets = max(pct, own['pct']), own['resets_t']
    if pct >= USAGE_STOP or (pct > 0 and pct + 100.0 * est_usd / USD_PER_WINDOW > USAGE_CEIL):
        return pct, resets
    return None


# ---------------------------------------------------------------- the machine: a wall time taken on a full one is none
CPU_MAX = 50.0             # no run starts while other work takes more than this share of the CPU
FREE_GB = (2.0, 0.5)       # nor with less free memory than this much, plus this much per worker


def machine(secs=5.0):
    """-> {cpu: % busy over `secs`, free_gb} ({} where it can not be read: only Windows is asked)."""
    if os.name != 'nt':
        return {}
    import ctypes

    class Mem(ctypes.Structure):
        _fields_ = [('size', ctypes.c_ulong), ('load', ctypes.c_ulong)] + [
            (n, ctypes.c_ulonglong) for n in ('total', 'avail', 'tpage', 'apage', 'tvirt', 'avirt', 'aext')]
    k = ctypes.windll.kernel32

    def times():
        t = [ctypes.c_ulonglong() for _ in range(3)]
        k.GetSystemTimes(*[ctypes.byref(x) for x in t])
        idle, kernel, user = (x.value for x in t)
        return idle, kernel + user           # kernel time holds the idle time
    a = times()
    time.sleep(secs)
    b = times()
    m = Mem(size=ctypes.sizeof(Mem))
    k.GlobalMemoryStatusEx(ctypes.byref(m))
    return {'cpu': round(100.0 * (1 - (b[0] - a[0]) / max(1, b[1] - a[1])), 1), 'free_gb': round(m.avail / 2**30, 2)}


def machine_block(workers, now=None):
    """-> why a run with `workers` at once may not start now, else None."""
    m = now if now is not None else machine()
    need = FREE_GB[0] + FREE_GB[1] * workers
    if m and m['cpu'] > CPU_MAX:
        return f'CPU {m["cpu"]:.0f}% busy (at most {CPU_MAX:.0f}%)'
    if m and m['free_gb'] < need:
        return f'{m["free_gb"]:.1f} GB free ({need:.1f} needed for {workers} workers)'
    return None
