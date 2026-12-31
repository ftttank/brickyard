"""Runs the experiments of README.md: `check` | `plan` | `run` | `regrade` | `report` <experiment>, `one` for a dry run.

Exit codes: 0 done, 75 waiting for the 5-hour window or for room on the machine (nothing is running), 76 the experiment would cost more than `--cap`, 1 a run stayed void three
times."""
import argparse
import json
import math
import os
import re
import shutil
import statistics as st
import sys
import time

import arms
import common
import grade
import meter

FACTOR = {'board': 1.0, 'fresh': 1.0, 'lead': 2.0}      # cost against the original card, until an arm has own runs
MAX_VOID = 3
EXIT_CAP = 76
WAIT_STEP_S, WAIT_MAX_S = 600, 12 * 3600        # `run --wait`: looks again this often, gives up after this long
refused_until = 0.0                             # the usage limit refused a run: none starts before this


# ---------------------------------------------------------------- what to run
def load_tasks(path=None):
    d = common.read_json(path or common.tasks_path())
    if not d:
        raise SystemExit(f'no task data at {path or common.tasks_path()} (select_tasks.py makes it)')
    return d


def chains(tasks):
    """The tasks whose steps follow one another: the lines where the rule for chains gave none (README "Verdicts")."""
    return tasks.get('chains') or tasks.get('lines') or []


def job(exp, arm, workers, rep, steps, base, mode, name, **kw):
    """One run. `base`: {start, env, suite}; `mode`: chain (one after another) | batch (all at once)."""
    kind = ''.join(f'-{k}' for k in ('kill', 'know') if kw.get({'kill': 'kill', 'know': 'knowledge_commit'}[k]))
    return dict({'exp': exp, 'arm': arm, 'workers': workers, 'rep': rep, 'mode': mode, 'steps': steps, 'task': name,
                 'start': base['start'], 'env': base.get('env') or {}, 'suite': base.get('suite') or {},
                 'id': f'{exp}-{arm}{workers}{kind}-{name}-r{rep}'}, **kw)


def experiment(name, tasks):
    """-> the runs of one experiment, in the order they are made: arms take turns, so that no arm gets one time of
    day."""
    out = []
    ind = tasks.get('independent') or {}
    if name == 'chains':
        for rep in (1, 2):
            for n, c in enumerate(chains(tasks)):
                order = ['board', 'lead', 'fresh']
                k = (n + rep) % 3
                for arm in order[k:] + order[:k]:
                    out.append(job(name, arm, 1 if arm == 'fresh' else 4, rep, c['steps'], c, 'chain', c['id']))
    elif name == 'parallel':
        for rep in (1, 2):
            order = [('board', 1), ('board', 4), ('board', 8), ('lead', 8)]
            for arm, w in order if rep == 1 else order[::-1]:
                out.append(job(name, arm, w, rep, ind['tasks'][:8], ind, 'batch', 'I8'))
    elif name == 'scale16':
        out.append(job(name, 'board', 16, 1, ind['tasks'][:16], ind, 'batch', 'I16'))
    elif name == 'kill':
        for arm in ('board', 'lead'):
            out.append(job(name, arm, 8, 1, ind['tasks'][:8], ind, 'batch', 'I8', kill=True))
    elif name == 'knowledge':
        for on in (True, False):         # those with the entries first: the exam of a new version waits for them
            for rep in (1, 2):
                for t in tasks['knowledge']:
                    out.append(job(name, 'board', 1, rep, [t], t, 'chain', t['id'],
                                   knowledge_commit=t['knowledge_commit'] if on else None))
    else:
        raise SystemExit(f'unknown experiment {name}')
    return out


def runs_dir():
    return os.path.join(common.root(), 'r')


def record(run_id):
    return common.read_json(os.path.join(runs_dir(), run_id, 'run.json'))


def records():
    d = runs_dir()
    names = sorted(os.listdir(d)) if os.path.isdir(d) else []
    return [r for r in (record(n) for n in names if '.void-' not in n) if r]


def usd(r):
    return r['cost']['usd'] + r['cost']['usd_estimated']


def task_usd(r):
    """Without the sessions the trial board gave to a card of its own (`upkeep_usd`)."""
    return usd(r) - r.get('upkeep_usd', 0.0)


def entries_read(r):
    """`entries_opened` less the names that are no entry of this run (a RULE.md of the code, a file that is not there)."""
    d = os.path.join(runs_dir(), r['id'], 'plans', 'rb', '.brickyard', 'knowledge')
    return sorted(set(r.get('entries_opened') or ()) & set(os.listdir(d) if os.path.isdir(d) else ()))


def estimate(j, done):
    """What the arm's runs cost against the original cards, all of them together (`done`, dry runs too: they are the
    first real figures; a small task alone overstates the share of the fixed part), else FACTOR. Runs of the same
    experiment come first; those with the entries say what one without costs, less the upkeep only they have."""
    hist = sum(s.get('hist_usd') or 1.0 for s in j['steps'])
    own, cost = [r for r in done if r['arm'] == j['arm'] and r.get('hist_usd')], usd
    near = [r for r in own if r.get('exp') == j.get('exp')]
    same = [r for r in near if bool(r.get('knowledge_commit')) == bool(j.get('knowledge_commit'))]
    if near and not same and not j.get('knowledge_commit'):
        cost = task_usd
    own = same or near or own
    return hist * (sum(map(cost, own)) / sum(r['hist_usd'] for r in own) if own else FACTOR[j['arm']])


# ---------------------------------------------------------------- one run
def step_text(s):
    t = s['text'].strip()
    if s.get('title') and s['title'].strip() not in t:
        t = s['title'].strip() + '\n\n' + t
    if s.get('interface'):
        t += '\n\n验收测试会用到下面这些名字和文字，请照用：\n' + s['interface'].strip()
    return t


def rework_text(s, g):
    return (f'验收没过（任务 {s["id"]}）。没过的验收测试：\n' + '\n'.join((g['failed'] + g['broke'])[:20])
            + '\n请对照任务原文找出原因，修好并提交。\n\n任务原文：\n' + step_text(s))


def knowledge_at(commit, dest):
    """The knowledge entries as they were at `commit` of the plan's knowledge repository."""
    repo = os.path.join(common.plan_dir(), '.brickyard')
    os.makedirs(dest)
    tar = dest + '.tar'
    common.git(repo, 'archive', '--format=tar', '-o', tar, commit, 'knowledge')
    shutil.unpack_archive(tar, dest, 'tar')
    os.remove(tar)
    return os.path.join(dest, 'knowledge')


def forbidden(folder, pin):
    """-> (folders no worker may name, what may stand there all the same)."""
    code = os.path.dirname(common.REPO)
    plans = os.path.dirname(common.plan_dir())
    bad = [os.path.join(code, 'brickyard'), os.path.join(common.root(), 'ref.git'), common.root(), plans]
    ok = [folder]
    if pin:
        ok.append(os.path.join(pin, 'adapters', 'claude_code', 'abx.py'))
    return bad, ok


def board_events(folder):
    return list(meter.events(os.path.join(folder, 'plans', 'rb', '_board', 'board.jsonl')))


def sessions_of(events, cards):
    return {e.get('instance') for e in events if e['op'] == 'claim' and e['id'] in cards}


def account(rec, folder, dirs, skip=()):
    """Writes the cost of the sessions `dirs` into the record: all of them (`cost`), and of that the ones that did a
    card the trial board posted by itself (`upkeep_usd`: the cross-check of the entries), which is no work on the task;
    and the entries the task's own sessions opened. `skip`: sessions left out (needless rework)."""
    ev = board_events(folder)
    own = sessions_of(ev, {e['id'] for e in ev if e['op'] == 'post' and e.get('from') == 'reconcile'})
    dirs = [d for d in dirs if os.path.basename(d) not in skip]
    upkeep = [d for d in dirs if os.path.basename(d) in own]
    rec['cost'] = meter.total(dirs)
    rec['upkeep_usd'] = usd({'cost': meter.total(upkeep)})
    opened = meter.entries_opened([d for d in dirs if d not in upkeep])
    rec['entries_opened'] = sorted(set().union(*opened.values()))


def execute(j, ref_repo, dry=False, kill_at=None, pin_sha=None):
    """Make one run in its own folder -> its record (also written to run.json). Raises Void."""
    folder = os.path.join(runs_dir(), j['id'])
    os.makedirs(folder)
    rec = {'id': j['id'], 'exp': j['exp'], 'arm': j['arm'], 'workers': j['workers'], 'rep': j['rep'], 'mode': j['mode'],
           'task': j['task'], 'dry': dry, 'state': 'running', 'model': common.MODEL, 'effort': common.EFFORT,
           'bench_commit': common.git(common.REPO, 'log', '-1', '--format=%H', '--', 'tools/replay_bench'),
           'bench': common.proc_mark(os.getpid()), 'machine_start': common.machine(), 'started_t': time.time(), 'kill_at': kill_at, 'knowledge_commit': j.get('knowledge_commit'), 'steps': [],
           'hist_usd': round(sum(s.get('hist_usd') or 0 for s in j['steps']), 4)}
    path = os.path.join(folder, 'run.json')
    common.write_json(path, rec)
    repo = common.make_repo(ref_repo, j['start'], os.path.join(folder, 'repo'))
    kw, pin = {}, None
    if j['arm'] == 'board':
        pin, rec['pin'] = common.pin_brickyard(pin_sha)
        kw['pin'] = pin
        if j.get('knowledge_commit'):
            kw['knowledge'] = knowledge_at(j['knowledge_commit'], os.path.join(folder, 'k'))
    arm = arms.ARMS[j['arm']](folder, repo, j['suite'], j['env'], j['workers'], **kw)
    scratch = os.path.join(folder, 'grade')
    os.makedirs(scratch)

    def graded(s):
        return grade.grade(repo, arm.rev(), ref_repo, s, scratch)
    try:
        arm.start()
        groups = [[s] for s in j['steps']] if j['mode'] == 'chain' else [j['steps']]
        limit = common.STEP_LIMIT_S if j['mode'] == 'chain' else common.BATCH_LIMIT_S
        wall = 0.0
        for g in groups:
            t0 = time.time()
            landed = arm.hand([(s['id'], step_text(s)) for s in g], t0 + limit, kill_at)
            wall += max(landed.values()) - t0 if len(landed) == len(g) else limit
            first = {}
            for s in g:
                first[s['id']] = graded(s)
                rec['steps'].append({'id': s['id'], 'landed_s': landed.get(s['id']) and landed[s['id']] - t0,
                                     'first': dict(first[s['id']], **({} if s['id'] in landed else {'pass': False})),
                                     'rework': 0})
            for s, row in zip(g, rec['steps'][-len(g):]):
                if not row['first']['pass']:
                    row['rework'] = 1
                    arm.hand([(s['id'], rework_text(s, row['first']))], time.time() + common.STEP_LIMIT_S)
                    row['final'] = graded(s)
                else:
                    row['final'] = row['first']
            rec['wall_s'] = wall
            common.write_json(path, rec)
        rec['stats'] = arm.stats
    except common.Void:
        raise
    except Exception as e:
        raise common.Void('bench', repr(e)[:500]) from e
    finally:
        arm.stop()
    account(rec, folder, arm.dirs())
    if rec['cost']['limit']:
        raise common.Void('limit', '', rec['cost']['limit'].get('resets_t'))
    bad = meter.leaks(arm.dirs(), *forbidden(folder, pin))
    if bad:
        raise common.Void('leak', json.dumps(bad[:5], ensure_ascii=False))
    if [m for m in rec['cost']['models'] if m != common.MODEL]:
        raise common.Void('bench', f'another model ran: {rec["cost"]["models"]}')
    rec.update(state='done', ended_t=time.time(), machine_end=common.machine())
    common.write_json(path, rec)
    return rec


def in_work(rec):
    """Does the bench that began this run still run?"""
    from brickyard.procs import same_process
    m = rec.get('bench') or {}
    return rec['state'] == 'running' and bool(m.get('ctime')) and bool(same_process(m['pid'], m['ctime'], m.get('exe')))


def clean():
    """End the processes of every run whose bench was cut off, and set the run aside. -> their ids."""
    left = [r['id'] for r in records() if r['state'] == 'running' and not in_work(r)]
    for i in left:
        set_aside(i)
    return left


def set_aside(run_id, reason=None, detail=''):
    """A run that does not count keeps its folder under another name. -> how many there are now."""
    d = os.path.join(runs_dir(), run_id)
    n = 1
    while os.path.exists(f'{d}.void-{n}'):
        n += 1
    arms.end_left(d)
    rec = record(run_id) or {'id': run_id}
    rec.update(state='void', void=reason or 'bench', void_detail=detail or 'cut off before its end')
    common.write_json(os.path.join(d, 'run.json'), rec)
    for left in range(30, -1, -1):          # Windows: the folder is free a moment after its last process ended
        try:
            os.rename(d, f'{d}.void-{n}')
            break
        except PermissionError:
            if not left:
                raise
            time.sleep(1)
    return n


def voids(run_id):
    d = runs_dir()
    return len([n for n in os.listdir(d) if n.startswith(run_id + '.void-')]) if os.path.isdir(d) else 0


def half_wall(j, done):
    w = [r['wall_s'] for r in done if r['exp'] == 'parallel' and (r['arm'], r['workers']) == (j['arm'], j['workers'])]
    if not w:
        raise SystemExit(f'{j["id"]}: the kill moment is half the wall time of the `parallel` runs; make those first')
    return st.median(w) / 2


def projected(todo, recs):
    """What the experiment costs in the end: its finished runs, and the estimate of the others."""
    done = {r['id']: r for r in recs if r['state'] == 'done'}
    return sum(usd(done[j['id']]) + done[j['id']].get('usd_wasted_rework', 0.0) if j['id'] in done
               else estimate(j, list(done.values())) for j in todo)


def make_waiting(j, *a, **kw):
    """`make`, tried again while it only waits for the window or the machine, WAIT_MAX_S at most."""
    end = time.time() + WAIT_MAX_S
    while True:
        r = make(j, *a, **kw)
        if r != common.EXIT_LIMIT or max(time.time() + WAIT_STEP_S, refused_until) > end:
            return r
        time.sleep(WAIT_STEP_S)


def make(j, ref_repo, dry=False, kill_at=None, pin_sha=None):
    """One run, made again after a void. -> its record, or an exit code."""
    global refused_until
    while True:
        old = record(j['id'])
        if old and old['state'] == 'done':
            return old
        if old and in_work(old):
            print(f'{j["id"]}: another bench is making it', flush=True)
            return 1
        if old:
            set_aside(j['id'])           # a bench that was cut off: its half run does not count
        if not j['suite'].get('cmd'):
            raise SystemExit(f'{j["id"]}: its task has no `suite` (select_tasks.suite measures it): no gate, no run')
        made = [r for r in records() if r['state'] == 'done']
        done = [r for r in made if not r['dry']]
        last = max(records(), key=lambda r: r.get('ended_t') or 0, default={})
        if time.time() < refused_until:
            print(f'{j["id"]}: waiting, the usage limit refused the last run, resets_t={refused_until}', flush=True)
            return common.EXIT_LIMIT
        blocked = common.usage_block(estimate(j, made), (last.get('cost') or {}).get('five_hour'))
        if blocked:
            print(f'{j["id"]}: waiting, the 5-hour window is at {blocked[0]:.0f}%, resets_t={blocked[1]}', flush=True)
            return common.EXIT_LIMIT
        busy = common.machine_block(j['workers'])
        if busy:
            print(f'{j["id"]}: waiting, the machine has no room: {busy}', flush=True)
            return common.EXIT_LIMIT
        print(f'{time.strftime("%H:%M:%S")} {j["id"]}: start', flush=True)
        try:
            r = execute(j, ref_repo, dry, kill_at or (half_wall(j, done) if j.get('kill') else None), pin_sha)
            print(f'{time.strftime("%H:%M:%S")} {line(r)}', flush=True)
            return r
        except common.Void as e:
            n = set_aside(j['id'], e.reason, e.detail)
            print(f'{j["id"]}: void ({e})', flush=True)
            if e.reason == 'limit' and n < MAX_VOID:
                refused_until = float(e.resets_t or time.time() + WAIT_STEP_S)
                return common.EXIT_LIMIT
            if n >= MAX_VOID or dry:
                return 1


# ---------------------------------------------------------------- is the grading itself right?
def check(exp, tasks, only=()):
    """The original change of every step through the bench's own grading -> the steps where it does not pass: there the
    grading is at fault, or the task, and no arm's result counts."""
    bad, seen = [], set()
    for j in experiment(exp, tasks):
        for s in j['steps']:
            if s['id'] in seen or (only and s['id'] not in only):
                continue
            seen.add(s['id'])
            g = grade.grade(tasks['ref_repo'], s['ref'], tasks['ref_repo'], s, os.path.join(common.root(), 'check', s['id']))
            print(f'{s["id"]}: ' + ('ok' if g['pass'] else f'FAILS {(g["failed"] + g["broke"])[:3]}'), flush=True)
            if not g['pass']:
                bad.append(s['id'])
    return bad


def first_handed_in(folder, step_id):
    """-> (the last commit that landed before the step's rework landed anything, the rework card)."""
    ev = board_events(folder)
    card = next(e['id'] for e in ev if e['op'] == 'post' and e.get('from') == 'user'
                and e['title'].startswith(f'验收没过（任务 {step_id}）'))
    rev = None
    for e in ev:
        if e['op'] == 'merge' and e.get('state') == 'merged' and e.get('landed'):
            if e['id'] == card:
                break
            rev = e['landed']
    return rev, card


def regrade(rec, j, ref_repo, slept=False):
    """Grade a finished `board` run of one step again after a fault of the grading was mended (README, R19914). When the
    first hand-in passes, its rework was needless: it leaves the cost and stands apart. The record as it was is kept.
    `slept`: the machine slept through the time limit, so what the first round landed counts as handed in."""
    folder = os.path.join(runs_dir(), rec['id'])
    row, s = rec['steps'][0], j['steps'][0]
    if len(rec['steps']) > 1 or rec['arm'] != 'board' or row['first']['pass']:
        return rec
    keep = os.path.join(folder, 'run-before-regrade.json')
    if not os.path.exists(keep):
        shutil.copyfile(os.path.join(folder, 'run.json'), keep)
    repo, work = os.path.join(folder, 'repo'), os.path.join(folder, 'grade')
    rev, card = first_handed_in(folder, s['id'])
    row['first'] = grade.grade(repo, rev or 'start', ref_repo, s, work)
    if row['landed_s'] is None and not slept:
        row['first']['pass'] = False
    skip = ()
    if row['first']['pass']:
        row.update(rework=0, final=row['first'])
        skip = sessions_of(board_events(folder), {card})
    else:
        row['final'] = grade.grade(repo, common.git(repo, 'rev-parse', 'master'), ref_repo, s, work)
    base = os.path.join(folder, 'plans', 'rb', '_runtime', 'claude')
    dirs = [os.path.join(base, n) for n in sorted(os.listdir(base))]
    whole = usd({'cost': meter.total(dirs)})
    account(rec, folder, dirs, skip)
    rec.update(usd_wasted_rework=round(whole - usd(rec), 6), slept=slept,
               regraded=common.git(common.REPO, 'log', '-1', '--format=%H', '--', 'tools/replay_bench'))
    common.write_json(os.path.join(folder, 'run.json'), rec)
    return rec


# ---------------------------------------------------------------- results
def line(r):
    s = r['steps']
    return (f'{r["id"]}: pass {sum(x["first"]["pass"] for x in s)}/{len(s)} first, '
            f'{sum(x["final"]["pass"] for x in s)}/{len(s)} final, ${usd(r):.2f}, {r["wall_s"] / 60:.1f} min, '
            f'bounces {r["stats"]["bounces"]}, questions {r["stats"]["questions"]}, kills {r["stats"]["kills"]}, '
            f'most at once {r["stats"]["max_parallel"]}')


def verdict(pairs, lower_is_better=True, need=None):
    """README "Verdicts": [(a, b)] per task -> (geometric mean of a/b, 'a' | 'b' | 'none')."""
    pairs = [(a, b) for a, b in pairs if a > 0 and b > 0]
    if not pairs:
        return None, 'none'
    g = math.exp(st.mean(math.log(a / b) for a, b in pairs))
    if len(pairs) < 3 and not need:
        return g, 'none'                 # a batch, or too few tasks to speak of a direction
    need = need or {6: 5, 8: 7}.get(len(pairs), len(pairs))
    less = sum(a < b for a, b in pairs)
    more = sum(a > b for a, b in pairs)
    if g < 1 / 1.1 and less >= need:
        return g, 'a' if lower_is_better else 'b'
    if g > 1.1 and more >= need:
        return g, 'b' if lower_is_better else 'a'
    return g, 'none'


def split_records(exp, tasks, recs):
    """-> (the finished runs of the experiment as it is now, those of tasks it no longer holds: their text changed)."""
    ids = {j['id'] for j in experiment(exp, tasks)}
    recs = [r for r in recs if r['exp'] == exp and r['state'] == 'done' and not r['dry']]
    return [r for r in recs if r['id'] in ids], [r for r in recs if r['id'] not in ids]


def report(exp, recs):
    recs = [r for r in recs if r['exp'] == exp and r['state'] == 'done' and not r['dry']]
    out = [line(r) for r in recs]
    groups = {}
    for r in recs:
        groups.setdefault((r['arm'], r['workers'], bool(r.get('knowledge_commit'))), {}).setdefault(r['task'], []).append(r)

    def per_task(g, f):
        return {t: st.mean(f(r) for r in rs) for t, rs in g.items()}
    keys = sorted(groups)
    first = {k: st.mean([x['first']['pass'] for rs in groups[k].values() for r in rs for x in r['steps']]) for k in keys}
    for k in keys:
        out.append(f'{k}: {sum(map(len, groups[k].values()))} runs, first pass {first[k]:.0%}, '
                   f'cost per run ${st.mean(usd(r) for rs in groups[k].values() for r in rs):.2f}, '
                   f'wall {st.mean(r["wall_s"] for rs in groups[k].values() for r in rs) / 60:.1f} min'
                   + (f', of the cost ${st.mean(task_usd(r) for rs in groups[k].values() for r in rs):.2f} on the task itself'
                      f', opened an entry in {sum(bool(entries_read(r)) for rs in groups[k].values() for r in rs)}'
                      if exp == 'knowledge' else ''))
    for n, a in enumerate(keys):
        for b in keys[n + 1:]:
            for what, f in ((('cost', usd), ('wall', lambda r: r['wall_s']))
                            + ((('cost on the task itself', task_usd),) if exp == 'knowledge' else ())):
                pa, pb = per_task(groups[a], f), per_task(groups[b], f)
                both = sorted(set(pa) & set(pb))
                g, who = verdict([(pa[t], pb[t]) for t in both])
                if g is None:
                    continue
                win = {'a': a, 'b': b}.get(who)
                few = ' (few tasks: points that way, preliminary)' if len(both) < 5 else ''
                worse = win and first[win] < first[b if who == 'a' else a] - 0.10
                out.append(f'{what}: {a} / {b} = {g:.2f} over {len(both)} tasks -> '
                           + (f'{win} wins{few}' if win and not worse else f'{win} is lower but worse{few}' if win
                              else 'no difference visible' if len(both) > 1 else 'one batch: see the raw numbers'))
    return '\n'.join(out) or 'no finished run'


# ---------------------------------------------------------------- command line
def main(argv=None):
    p = argparse.ArgumentParser(prog='bench.py')
    sub = p.add_subparsers(dest='cmd', required=True)
    for c in ('check', 'plan', 'run', 'regrade', 'report'):
        s = sub.add_parser(c)
        s.add_argument('experiment')
        s.add_argument('--tasks-file')
        if c in ('check', 'regrade'):
            s.add_argument('--only', action='append', default=[], metavar='STEP', help='this step only: parts of the work '
                           'can run side by side')
        if c == 'regrade':
            s.add_argument('--slept', action='append', default=[], metavar='RUN',
                           help='the machine slept through this run\'s time limit: what it landed counts as handed in')
        if c == 'run':
            s.add_argument('--max', type=int, help='make at most this many runs now')
            s.add_argument('--pin', help='the brickyard commit the board arm runs (keep it for a whole experiment)')
            s.add_argument('--wait', action='store_true', help='wait for the window or the machine instead of exit 75')
            s.add_argument('--cap', type=float, help='USD: stop (76) before a run once the experiment is heading past it')
    s = sub.add_parser('clean', help='after a bench was cut off: end what its run still runs, set the run aside')
    s.add_argument('--tasks-file')
    s = sub.add_parser('void', help='set a finished run aside that the bench itself spoiled; `run` makes it again')
    s.add_argument('run_id')
    s.add_argument('--why', required=True, help='the fault of the bench or the machine, never the score')
    s.add_argument('--tasks-file')
    s = sub.add_parser('one', help='a dry run: not in any result')
    s.add_argument('--arm', choices=sorted(arms.ARMS), required=True)
    s.add_argument('--tasks', required=True, help='step ids of one chain or line, or independent tasks: L1.1,L1.2 | I1,I2')
    s.add_argument('--workers', type=int, default=1)
    s.add_argument('--rep', type=int, default=1)
    s.add_argument('--kill-at', type=float, help='seconds after the hand-over')
    s.add_argument('--tasks-file')
    s.add_argument('--pin')
    a = p.parse_args(argv)
    sys.stdout.reconfigure(encoding='utf-8')
    # the arms' sessions inherit this process's environment: keep only what is the bench's own
    keep = {'RB_PLAN_DIR': common.plan_dir(), 'RB_TASKS': os.path.abspath(a.tasks_file or common.tasks_path())}
    env = common.clean_env(keep)
    os.environ.clear()
    os.environ.update(env)
    if a.cmd == 'clean':
        print('\n'.join(clean()) or 'nothing left over')
        return 0
    if a.cmd == 'void':
        r = record(a.run_id)
        if not r or r['state'] != 'done':
            raise SystemExit(f'{a.run_id}: no finished run')
        print(f'{a.run_id}: set aside as void-{set_aside(a.run_id, "bench", a.why)}')
        return 0
    tasks = load_tasks()
    if a.cmd == 'report':
        now, old = split_records(a.experiment, tasks, records())
        print(report(a.experiment, now))
        if old:
            print('\nmade with an earlier task text, compared with nothing above:\n' + '\n'.join(map(line, old)))
        return 0
    if a.cmd == 'one':
        ids = a.tasks.split(',')
        chain = next((c for c in chains(tasks) if ids[0] in [s['id'] for s in c['steps']]), None)
        base = chain or tasks['independent']
        pool = {s['id']: s for s in (chain['steps'] if chain else base['tasks'])}
        j = job('dry', a.arm, a.workers, a.rep, [pool[i] for i in ids], base, 'chain' if chain else 'batch',
                re.sub(r'[^A-Za-z0-9.]+', '_', a.tasks), kill=bool(a.kill_at))
        r = make(j, tasks['ref_repo'], True, a.kill_at, a.pin)
        return r if isinstance(r, int) else 0
    if a.cmd == 'check':
        bad = check(a.experiment, tasks, a.only)
        print(f'the grading fails the original change of {bad}' if bad else 'the grading passes every original change')
        return 1 if bad else 0
    todo = experiment(a.experiment, tasks)
    if a.cmd == 'regrade':
        for j in todo:
            r = record(j['id'])
            if a.only and not {s['id'] for s in j['steps']} & set(a.only):
                continue
            if r and r['state'] == 'done':
                if r['steps'][0]['first']['pass'] and 'upkeep_usd' not in r and r['arm'] == 'board':
                    folder = os.path.join(runs_dir(), r['id'])     # only its cost is split
                    base = os.path.join(folder, 'plans', 'rb', '_runtime', 'claude')
                    account(r, folder, [os.path.join(base, n) for n in sorted(os.listdir(base))])
                    common.write_json(os.path.join(folder, 'run.json'), r)
                print(line(regrade(r, j, tasks['ref_repo'], r['id'] in a.slept)), flush=True)
        return 0
    if a.cmd == 'plan':
        done = [r for r in records() if r['state'] == 'done']
        rest = 0.0
        for j in todo:
            r = record(j['id'])
            e = estimate(j, done)
            fin = r and r['state'] == 'done'
            rest += 0 if fin else e
            print(line(r) if fin else f'{j["id"]}: to do, about ${e:.2f}' + (f', {voids(j["id"])} void' if voids(j['id'])
                                                                              else ''))
        print(f'{len(todo)} runs, left about ${rest:.0f} = {rest / common.USD_PER_WINDOW:.1f} five-hour windows')
        return 0
    n = 0
    for j in todo:
        r = record(j['id'])
        if r and r['state'] == 'done':
            continue
        if a.max is not None and n >= a.max:
            break
        whole = projected(todo, records())
        if a.cap and whole > a.cap:
            print(f'stopped: the experiment is heading for ${whole:.0f}, over the cap of ${a.cap:.0f}', flush=True)
            return EXIT_CAP
        r = (make_waiting if a.wait else make)(j, tasks['ref_repo'], pin_sha=a.pin)
        if isinstance(r, int):
            return r
        n += 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
