"""R14770: how long the owner's everyday `ab` commands take, cold process start included (each `ab` a worker runs
is a new process). The before/after yardstick of R14508 (step 2: the owner's `ab` goes through the board service).

    python tools/ab_bench.py [--source <family>/_board] [--reps 15] [--via local|service] [--json out.json]

It copies the source board's top-level files (board.jsonl, snapshot.json, decisions.jsonl, ...; it never writes
there) into a temp family folder, then per round runs, each as a fresh `python adapters/claude_code/abx.py ab
--board <copy> --as <family>` process (the way a worker types it today):

    post A; claim A; show A; list; post B; claim B; wait B --on child:A; done A

and prints, per command, the median and p90 (nearest rank) of the wall time in milliseconds, with the machine and
the board size (event lines in board.jsonl, snapshot.json bytes). Every command's exit code is checked: a failing
command stops the run (a fast refusal is no measurement). Only the first post and claim of a round are timed.

--via local   (default) the board files are read and written in each `ab` process itself, the owner's way before
              step 2 (R14784: since then only with AB_BOARD_TRANSPORT=inproc, which the bench sets).
--via owner   R14784: the owner's `ab` today: the bench starts a board service (python -m brickyard.boardsvc) on
              the copy, every command goes through it with the copy's owner token; stopped after the run.
--via service each command runs with AB_REMOTE=<--remote-file> (the settings file `ab` uses to reach a board
              service, remote.py): the after-step-2 measurement. The service must serve a board copy (make one
              with --via local --keep-dir DIR --reps 0). Commands remote `ab` does not offer
              (remote.COMMANDS) are reported as "unsupported" and are not run; step 2 extends REMOTE_COMMANDS
              when it adds them.

--scan        R14986: instead of the commands, reconcile's whole-board read in this process on a copy: the files
              (Board.events + fold) against boardclient.SvcBoard.scan through a board service on the copy, cold
              (holding nothing) and warm (holding the events and snapshot: only new events and alive/ come over).

--console     R15248 (R14993-C): the console's GET /api/state on a copy (board, task_plan.md, plus --siblings small
              families beside it for the picker): a board service and a console (python -m brickyard.ui) started
              from --src (default this repo's src; give an older checkout's src for the before run), then per
              round one unconditional read (always rebuilt), one conditional read with the last ETag (the push
              path: nothing moved, a 304) and GET /api/families. Measure before and after close together and
              compare (knowledge ab-command-latency: the R14787 bar, median +100 ms or 1.5x).

--daemon      R16669: what the daemon's tick asks the board service, on a copy served from --src (default this repo's;
              give an older checkout's src for the before run): per round a note (so the log moved), then the rows
              changed since (items), settle and the alive/ marks, each timed; --load N threads keep asking `ab show`
              meanwhile, as workers do. The copy has no alive/ marks unless --marks N writes some.

Tests never assert these times (knowledge: timing-tests-under-full-suite).
"""
import argparse
import json
import os
import platform
import re
import shutil
import subprocess
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
ABX = os.path.join(REPO, 'adapters', 'claude_code', 'abx.py')
DEFAULT_SOURCE = os.path.join(os.path.expanduser('~'), 'brickyard-plans', 'brickyard', '_board')
COMMANDS = ('show', 'post', 'claim', 'wait', 'done', 'list')
REMOTE_COMMANDS = ('show', 'post', 'done', 'wait')        # those of remote.COMMANDS this bench times
SKIP_FILES = ('board.lock', 'control.lock', 'upkeep.lock', 'wake.port', 'console.wake.port', 'poke')
ID_RE = re.compile(r'\bR\d+(?:-\d+)*\b')


def percentile(xs, q):
    """Nearest-rank percentile of a non-empty list (q in 0..100)."""
    s = sorted(xs)
    k = -(-len(s) * q // 100) - 1
    return s[max(0, min(len(s) - 1, int(k)))]


def median(xs):
    s = sorted(xs)
    n = len(s)
    return s[n // 2] if n % 2 else (s[n // 2 - 1] + s[n // 2]) / 2


def copy_board(source, family_dir):
    """Copy the board's top-level files into <family_dir>/_board (board.jsonl cut at its last full line: the
    daemon may be appending while we read). -> the board dir."""
    bdir = os.path.join(family_dir, '_board')
    os.makedirs(bdir, exist_ok=True)
    for name in os.listdir(source):
        src = os.path.join(source, name)
        if name in SKIP_FILES or not os.path.isfile(src):
            continue
        if name == 'board.jsonl':
            with open(src, 'rb') as fh:
                data = fh.read()
            with open(os.path.join(bdir, name), 'wb') as fh:
                fh.write(data[:data.rfind(b'\n') + 1])
        else:
            shutil.copyfile(src, os.path.join(bdir, name))
    return bdir


def board_size(bdir):
    def lines(p):
        if not os.path.exists(p):
            return 0
        with open(p, 'rb') as fh:
            return sum(1 for _ in fh)
    bj, snap = os.path.join(bdir, 'board.jsonl'), os.path.join(bdir, 'snapshot.json')
    return {'board_jsonl_events': lines(bj), 'board_jsonl_bytes': os.path.getsize(bj) if os.path.exists(bj) else 0,
            'snapshot_bytes': os.path.getsize(snap) if os.path.exists(snap) else 0}


def start_service(family_dir, timeout_s=60, src=None):
    """--via owner: a board service on the copy (served in that child, no launcher) -> the process, once its record
    names it. `src`: the brickyard src dir it runs (default this repo's)."""
    rec_path = os.path.join(family_dir, '_runtime', 'boardsvc.json')
    env = dict(child_env(family_dir, 'ab-bench-svc'), PYTHONPATH=src or os.path.join(REPO, 'src'),
               BRICKYARD_LAUNCHER='0')
    proc = subprocess.Popen([sys.executable, '-m', 'brickyard.boardsvc', '--family-dir', family_dir], env=env,
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL)
    end = time.time() + timeout_s
    while time.time() < end:
        try:
            with open(rec_path, encoding='utf-8') as fh:
                if json.load(fh).get('pid') == proc.pid:
                    return proc
        except (OSError, ValueError):
            pass
        if proc.poll() is not None:
            break
        time.sleep(0.1)
    proc.kill()
    raise SystemExit('the board service on the copy did not start')


def child_env(family_dir, instance, remote_file=None, transport=None):
    """The environment of one `ab` process: none of the caller's AB_* (a daemon worker's own card, repos and
    knowledge must not leak in), no user-wide policy / accounts, the bench's own instance and family folder."""
    env = {k: v for k, v in os.environ.items() if not k.startswith('AB_') and k != 'PYTHONPATH'}
    env.update({'PYTHONIOENCODING': 'utf-8', 'AB_GLOBAL_POLICY': 'off', 'AB_ACCOUNTS': 'off',
                'AB_RELEASE': 'off', 'AB_FUNNEL_AUTO': 'off', 'AB_MEMORY_SNAPSHOT': '0',
                'AB_FAMILIES_ROOT': 'off', 'AB_INSTANCE': instance,
                'AB_FAMILY_DIR': family_dir, 'AB_PLAN_DIR': family_dir,
                'AB_RUNTIME_DIR': os.path.join(family_dir, '_runtime')})
    if remote_file:
        env['AB_REMOTE'] = remote_file
    if transport:
        env['AB_BOARD_TRANSPORT'] = transport
    return env


class Runner:
    def __init__(self, bdir, family, env, supported):
        self.bdir, self.family, self.env, self.supported = bdir, family, env, supported
        self.times = {c: [] for c in COMMANDS}

    def ab(self, cmd, *args, timed=True):
        """Run one `ab <cmd>` process -> its stdout, or None when `cmd` is not offered on this path."""
        if cmd not in self.supported:
            return None
        argv = [sys.executable, ABX, 'ab', '--board', self.bdir, '--as', self.family, cmd] + list(args)
        t0 = time.perf_counter()
        r = subprocess.run(argv, capture_output=True, text=True, encoding='utf-8', errors='replace', env=self.env,
                           stdin=subprocess.DEVNULL)
        dt = (time.perf_counter() - t0) * 1000
        if r.returncode != 0:
            raise SystemExit(f'ab {cmd} {" ".join(args)} failed (exit {r.returncode}):\n{r.stdout}{r.stderr}')
        if timed:
            self.times[cmd].append(dt)
        return r.stdout


def posted_id(out):
    """The id `ab post` printed (its first R<digits> token)."""
    m = ID_RE.search(out or '')
    if not m:
        raise SystemExit(f'no id in ab post output:\n{out}')
    return m.group(0)


def write_fields(path, conclusion):
    with open(path, 'w', encoding='utf-8') as fh:
        json.dump({'conclusion': conclusion, 'explain': 'ab_bench round', 'basis': [
            {'fact': 'none (a benchmark round)', 'from': 'none'}], 'knowledge': 'none'}, fh, ensure_ascii=False)
    return path


def one_round(r, n, scratch):
    a = posted_id(r.ab('post', '--to', r.family, '--title', f'ab_bench round {n} A', '--body', 'bench',
                       '--touches', '-'))
    r.ab('claim', a)
    r.ab('show', a)
    r.ab('list')
    b = posted_id(r.ab('post', '--to', r.family, '--title', f'ab_bench round {n} B', '--body', 'bench',
                       '--touches', '-', timed=False))
    r.ab('claim', b, timed=False)
    r.ab('wait', b, '--on', f'child:{a}', '--fields-file',
         write_fields(os.path.join(scratch, f'wait-{n}.json'), 'waits on A'))
    r.ab('done', a, '--no-autocommit', '--fields-file', write_fields(os.path.join(scratch, f'done-{n}.json'), 'done'))


def machine():
    return {'host': platform.node(), 'os': platform.platform(), 'cpu': platform.processor(),
            'cpus': os.cpu_count(), 'python': platform.python_version()}


def summary(times, supported):
    out = {}
    for c in COMMANDS:
        xs = times.get(c) or []
        out[c] = ({'n': len(xs), 'median_ms': round(median(xs)), 'p90_ms': round(percentile(xs, 90))} if xs
                  else {'n': 0, 'note': 'unsupported' if c not in supported else 'not run'})
    return out


def run(source, reps, via='local', remote_file=None, keep_dir=None, family='brickyard', warmup=1):
    base = keep_dir or tempfile.mkdtemp(prefix='ab_bench_')
    family_dir = os.path.join(base, family)
    bdir = os.path.join(family_dir, '_board')
    if not os.path.exists(os.path.join(bdir, 'board.jsonl')):
        copy_board(source, family_dir)
    scratch = os.path.join(base, '_scratch')
    os.makedirs(scratch, exist_ok=True)
    size = board_size(bdir)
    supported = REMOTE_COMMANDS if via == 'service' else COMMANDS
    env = child_env(family_dir, f'ab-bench-{os.getpid()}', remote_file if via == 'service' else None,
                    'inproc' if via == 'local' else None)
    r = Runner(bdir, family, env, supported)
    svc = start_service(family_dir) if via == 'owner' else None
    try:
        for n in range(warmup if reps else 0):      # OS file cache, .pyc writes: not a worker's typical call
            one_round(r, f'w{n}', scratch)
        r.times = {c: [] for c in COMMANDS}
        for n in range(reps):
            one_round(r, n, scratch)
    finally:
        if svc:
            svc.kill()
            svc.wait(10)
        if not keep_dir:
            shutil.rmtree(base, ignore_errors=True)
    return {'via': via, 'reps': reps, 'when': time.strftime('%Y-%m-%d %H:%M'), 'machine': machine(),
            'board': size, 'source': source, 'commands': summary(r.times, supported)}


def scan_bench(source, reps, family='brickyard'):
    """--scan (R14986): reconcile's whole-board read, in this process, on a copy: the files themselves (Board.events +
    fold, before R14986) against SvcBoard.scan through a board service on the copy, cold (this process holds no
    events) and warm (it holds them all: only the fold comes over). -> {name: {median_ms, p90_ms, n}}."""
    sys.path.insert(0, os.path.join(REPO, 'src'))
    os.environ.pop('AB_BOARD_TRANSPORT', None)
    from brickyard import boardclient
    from brickyard.board import Board
    base = tempfile.mkdtemp(prefix='ab_bench_')
    family_dir = os.path.join(base, family)
    bdir = copy_board(source, family_dir)
    svc = start_service(family_dir)
    times = {'files': [], 'service_cold': [], 'service_warm': []}
    try:
        for n in range(reps + 1):           # the first round warms the OS file cache: not timed
            t = time.perf_counter()
            b = Board(bdir)
            b.fold(b.events(), time.time())
            files = time.perf_counter() - t
            boardclient._EVENTS.clear()
            boardclient._SNAPS.clear()
            t = time.perf_counter()
            boardclient.open_board(bdir).scan(time.time())
            cold = time.perf_counter() - t
            t = time.perf_counter()
            boardclient.open_board(bdir).scan(time.time())
            warm = time.perf_counter() - t
            if n:
                for k, v in (('files', files), ('service_cold', cold), ('service_warm', warm)):
                    times[k].append(v * 1000)
    finally:
        svc.kill()
        svc.wait(10)
        size = board_size(bdir)
        shutil.rmtree(base, ignore_errors=True)
    return {'reps': reps, 'when': time.strftime('%Y-%m-%d %H:%M'), 'machine': machine(), 'board': size,
            'scan': {k: {'median_ms': round(median(v)), 'p90_ms': round(percentile(v, 90)), 'n': len(v)}
                     for k, v in times.items()}}


def daemon_bench(source, reps, src=None, load=0, marks=90, family='brickyard'):
    """--daemon (R16669): the daemon's calls on a board service from `src`. -> {name: {median_ms, p90_ms, n}}."""
    import threading
    sys.path.insert(0, os.path.join(REPO, 'src'))
    os.environ.pop('AB_BOARD_TRANSPORT', None)
    from brickyard.daemon.boardport import watch_port
    src = os.path.abspath(src or os.path.join(REPO, 'src'))
    base = tempfile.mkdtemp(prefix='ab_bench_')
    family_dir = os.path.join(base, family)
    bdir = copy_board(source, family_dir)
    os.makedirs(os.path.join(bdir, 'alive'), exist_ok=True)
    for i in range(marks):
        with open(os.path.join(bdir, 'alive', f'bench-{i}'), 'w', encoding='utf-8') as fh:
            fh.write(repr(time.time()))
    svc = start_service(family_dir, src=src)
    times = {'note': [], 'items': [], 'settle': [], 'alive': []}
    stop, threads = threading.Event(), []
    try:
        port = watch_port(family_dir)
        card = port.post('request', family, 'user', 'ab_bench daemon')['id']
        port.load()

        def ask():
            mine = watch_port(family_dir)
            while not stop.is_set():
                mine.owner_call('view', card)
        threads = [threading.Thread(target=ask, daemon=True) for _ in range(load)]
        for t in threads:
            t.start()
        for n in range(reps + 1):                    # the first round warms the service: not timed
            for name, fn in (('note', lambda: port.note(card, f'round {n}', by=family)), ('items', port.load),
                             ('settle', port.settle), ('alive', port.alive)):
                t = time.perf_counter()
                fn()
                if n:
                    times[name].append((time.perf_counter() - t) * 1000)
    finally:
        stop.set()
        for t in threads:
            t.join(30)
        svc.kill()
        svc.wait(10)
        size = board_size(bdir)
        shutil.rmtree(base, ignore_errors=True)
    return {'reps': reps, 'src': src, 'load': load, 'marks': marks, 'when': time.strftime('%Y-%m-%d %H:%M'),
            'machine': machine(), 'board': size,
            'daemon': {k: {'median_ms': round(median(v)), 'p90_ms': round(percentile(v, 90)), 'n': len(v)}
                       for k, v in times.items()}}


def _free_port():
    import socket
    with socket.socket() as s:
        s.bind(('127.0.0.1', 0))
        return s.getsockname()[1]


def _get(port, path, token, etag=None, timeout=120):
    import http.client
    conn = http.client.HTTPConnection('127.0.0.1', port, timeout=timeout)
    try:
        conn.request('GET', path, headers=dict({'Authorization': 'Bearer ' + token}, **({'If-None-Match': etag} if etag else {})))
        r = conn.getresponse()
        r.read()
        return r.status, r.getheader('ETag')
    finally:
        conn.close()


def console_bench(source, reps, src=None, siblings=8, family='brickyard', start_timeout_s=120):
    """--console (R15248): the console's /api/state and /api/families on a copy, served by a board service and a
    console from `src`. -> {name: {median_ms, p90_ms, n}}."""
    src = os.path.abspath(src or os.path.join(REPO, 'src'))
    base = tempfile.mkdtemp(prefix='ab_bench_')
    family_dir = os.path.join(base, family)
    bdir = copy_board(source, family_dir)
    plan = os.path.join(os.path.dirname(os.path.abspath(source)), 'task_plan.md')
    if os.path.isfile(plan):
        shutil.copyfile(plan, os.path.join(family_dir, 'task_plan.md'))
    for i in range(siblings):                       # the picker counts each one (background) and stamps it
        d = os.path.join(base, f'sib{i}')
        os.makedirs(os.path.join(d, '_board'))
        open(os.path.join(d, '_board', 'board.jsonl'), 'w').close()
        with open(os.path.join(d, 'task_plan.md'), 'w', encoding='utf-8') as fh:
            fh.write(f'# sib{i}\n')
    sys.path.insert(0, os.path.join(REPO, 'src'))
    from brickyard import members
    token = members.owner_token(family_dir)        # R16741: the console answers a token only
    env = dict(child_env(family_dir, 'ab-bench-console'), PYTHONPATH=src, BRICKYARD_LAUNCHER='0')
    procs = []
    times = {'state_full': [], 'state_304': [], 'families': []}
    try:
        procs.append(subprocess.Popen([sys.executable, '-m', 'brickyard.boardsvc', '--family-dir', family_dir],
                                      env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                      stdin=subprocess.DEVNULL))
        port = _free_port()
        procs.append(subprocess.Popen([sys.executable, '-m', 'brickyard.ui', '--port', str(port), '--family-dir',
                                       family_dir], env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                      stdin=subprocess.DEVNULL))
        end = time.time() + start_timeout_s
        while True:                                  # the console up and its board service answering
            try:
                if _get(port, '/api/state', token, timeout=30)[0] == 200:
                    break
            except OSError:
                pass
            if time.time() > end or any(p.poll() is not None for p in procs):
                raise SystemExit('the console or board service on the copy did not start')
            time.sleep(0.5)
        for n in range(reps + 1):                    # the first round warms caches: not timed
            t = time.perf_counter()
            code, tag = _get(port, '/api/state', token)
            full = time.perf_counter() - t
            t = time.perf_counter()
            _get(port, '/api/state', token, etag=tag)
            cond = time.perf_counter() - t
            t = time.perf_counter()
            _get(port, '/api/families', token)
            fams = time.perf_counter() - t
            if code != 200:
                raise SystemExit(f'/api/state answered {code}')
            if n:
                for k, v in (('state_full', full), ('state_304', cond), ('families', fams)):
                    times[k].append(v * 1000)
    finally:
        for p in procs:
            p.kill()
            p.wait(10)
        size = board_size(bdir)
        shutil.rmtree(base, ignore_errors=True)
    return {'reps': reps, 'src': src, 'siblings': siblings, 'when': time.strftime('%Y-%m-%d %H:%M'),
            'machine': machine(), 'board': size,
            'console': {k: {'median_ms': round(median(v)), 'p90_ms': round(percentile(v, 90)), 'n': len(v)}
                        for k, v in times.items()}}


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    p.add_argument('--scan', action='store_true', help='R14986: time reconcile\'s whole-board read, files vs service')
    p.add_argument('--console', action='store_true', help='R15248: time the console\'s /api/state on a copy')
    p.add_argument('--daemon', action='store_true', help='R16669: time the daemon\'s calls to a board service')
    p.add_argument('--load', type=int, default=0, help='with --daemon: threads asking `ab show` meanwhile')
    p.add_argument('--marks', type=int, default=90, help='with --daemon: alive/ marks on the copy')
    p.add_argument('--src', help='with --console / --daemon: the brickyard src dir to serve from (default this repo\'s)')
    p.add_argument('--siblings', type=int, default=8, help='with --console: small families beside the copy')
    p.add_argument('--source', default=DEFAULT_SOURCE, help='the board folder to copy (read only)')
    p.add_argument('--reps', type=int, default=15)
    p.add_argument('--warmup', type=int, default=1)
    p.add_argument('--via', choices=('local', 'owner', 'service'), default='local')
    p.add_argument('--remote-file', help='with --via service: the AB_REMOTE settings file')
    p.add_argument('--keep-dir', help='make / reuse the board copy here (default: a temp dir, removed after)')
    p.add_argument('--family', default='brickyard')
    p.add_argument('--json', dest='json_out', help='also write the result here')
    a = p.parse_args(argv)
    if a.via == 'service' and not a.remote_file:
        p.error('--via service needs --remote-file')
    if a.scan or a.console or a.daemon:
        res = (console_bench(a.source, a.reps, a.src, a.siblings, a.family) if a.console
               else daemon_bench(a.source, a.reps, a.src, a.load, a.marks, a.family) if a.daemon
               else scan_bench(a.source, a.reps, a.family))
        what = 'console' if a.console else 'daemon' if a.daemon else 'scan'
        print(f"{what} reps={res['reps']} board={res['board']}\nmachine={res['machine']}")
        for k, s in res[what].items():
            print(f"  {k:13} median {s['median_ms']:>5} ms  p90 {s['p90_ms']:>5} ms  (n={s['n']})")
        if a.json_out:
            with open(a.json_out, 'w', encoding='utf-8') as fh:
                json.dump(res, fh, ensure_ascii=False, indent=1)
        return 0
    res = run(a.source, a.reps, a.via, a.remote_file, a.keep_dir, a.family, a.warmup)
    print(f"via={res['via']} reps={res['reps']} board={res['board']}\nmachine={res['machine']}")
    for c, s in res['commands'].items():
        print(f"  {c:6} " + (f"median {s['median_ms']:>5} ms  p90 {s['p90_ms']:>5} ms  (n={s['n']})" if s['n']
                             else s['note']))
    if a.json_out:
        with open(a.json_out, 'w', encoding='utf-8') as fh:
            json.dump(res, fh, ensure_ascii=False, indent=1)
    return 0


if __name__ == '__main__':
    sys.exit(main())
