"""R21543: runs Test 1 (README.md): the answering sessions, the judge's calibration, the judging, the summary.

    run_questions.py setup     --repo <code repo>      the three frozen folders and the board's read-only `ab`
    run_questions.py dry       [--q Q01]               one question per condition, kept apart, never scored
    run_questions.py calibrate                         the judge on 90 made-up answers; judging needs a pass
    run_questions.py answer    [--jobs 4]              what is still missing of the 90 answers (run it again to go on)
    run_questions.py recheck                           the check for reads outside the folder again, on the kept logs
    run_questions.py judge                             the judge on the real answers
    run_questions.py report                            tally, cost, voids -> summary.json

The plan folder comes from RB_PLAN_DIR (replay_bench/common.py). Everything written goes to
<plan>/outputs/memory-bench/questions/ (private: the user's words), the folders to <plan>/_scratch/mbq/.

An answering session: model and effort of replay_bench, tools Bash, Read, Grep, Glob; permission mode dontAsk, so
only reading inside its own folder passes, and readonly_hook.py for the shell; no MCP, no settings files, hooks or CLAUDE.md of this machine. A session that read
something outside its folder, hit a limit, ran on another model or gave no answer is void: kept, counted, run again.
Exit 75: stopped at the 5-hour limit (run again after the reset). Exit 3: the cost limit would be passed.
"""
import argparse
import concurrent.futures as cf
import glob
import hashlib
import json
import os
import re
import sys
import threading
import time

HERE = os.path.dirname(os.path.abspath(__file__))
for _p in (HERE, os.path.join(os.path.dirname(HERE), 'replay_bench')):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import common  # noqa: E402
import meter  # noqa: E402
import readonly_hook as guard  # noqa: E402
import score  # noqa: E402
import session  # noqa: E402
import trial_runtime  # noqa: E402

JUDGE = 'claude-sonnet-5-6'
TOOLS = ['Bash', 'Read', 'Grep', 'Glob']
FOLDER = {'board': 'w1', 'progress': 'w2', 'none': 'w3'}      # the path must not tell a session which condition it is
BUDGET_USD = 50.0
CALIBRATE_MIN = 86
TRIES = 4
LIMIT_S = 15 * 60
FIRST_GUESS_USD = 0.4


def out(*p):
    return os.path.join(common.plan_dir(), 'outputs', 'memory-bench', 'questions', *p)


def work(*p):
    return os.path.join(common.plan_dir(), '_scratch', 'mbq', *p)


def questions():
    return score.rows(os.path.join(common.plan_dir(), 'outputs', 'memory-bench', 'questions.jsonl'))


# ---------------------------------------------------------------- the folders
SHIM = '''#!/bin/sh
# the board copy of this folder, read in this process: no board service, and nothing that writes
case "$1" in show|list) ;; *) echo "read-only copy: only ab show <id> and ab list" >&2; exit 2;; esac
export AB_BOARD_TRANSPORT=inproc AB_INSTANCE=reader AB_FAMILIES_ROOT=off PYTHONDONTWRITEBYTECODE=1 PYTHONUTF8=1
exec python "{w}/repo/adapters/claude_code/abx.py" ab --board "{w}/_board" --as brickyard "$@"
'''


def setup(repo):
    import conditions
    if os.path.exists(work('w1')):
        raise SystemExit(f'{work()} is made already')
    made = conditions.build(common.plan_dir(), repo, work('new'))
    for cond, name in FOLDER.items():
        os.rename(work('new', cond), work(name))
    os.makedirs(work('bin'))
    with open(work('bin', 'ab'), 'w', encoding='utf-8', newline='\n') as fh:
        fh.write(SHIM.replace('{w}', common.posix(work('w1'))))
    made['state'] = {c: fingerprint(work(n)) for c, n in FOLDER.items()}
    common.write_json(out('folders.json'), made)
    return made


def fingerprint(d):
    """Names, sizes and times of a folder's files; git's index is left out (a `git status` refreshes it)."""
    h = hashlib.sha256()
    for root, dirs, files in os.walk(d):
        dirs.sort()
        for n in sorted(files):
            if n not in ('index', 'index.lock'):
                s = os.stat(os.path.join(root, n))
                h.update(f'{os.path.relpath(os.path.join(root, n), d)}|{s.st_size}|{s.st_mtime_ns}\n'.encode())
    return h.hexdigest()


# ---------------------------------------------------------------- one session
class ReadOnlyCli(trial_runtime.PlainCli):
    def __init__(self, cond, mcp_file):
        self.cond = cond
        super().__init__(permission_mode='dontAsk', model=common.MODEL, effort=common.EFFORT, tools=TOOLS,
                         extra_args=['--setting-sources', '', '--mcp-config', common.posix(mcp_file)])

    def instance_settings(self, env, hook_url=None):
        cmd = f'python "{common.posix(guard.__file__)}" "{common.posix(work(FOLDER[self.cond]))}"'
        return dict(super().instance_settings(env), hooks={'PreToolUse': [
            {'matcher': 'Bash', 'hooks': [{'type': 'command', 'command': cmd, 'timeout': 60}]}]})

    def child_env(self, env):
        keep = super().child_env(env)
        base = common.clean_env()
        e = {k: v for k, v in keep.items() if k in base or k not in os.environ}
        if self.cond == 'board':
            e['PATH'] = work('bin') + os.pathsep + e.get('PATH', '')
        return e


def outside(folder, cwd):
    """The tool calls of a session that name a place outside `cwd` -> [{tool, input, read}]. `read` False: the call was
    refused or failed. The log does not say which folder a command ran in (a `cd` stays in force, but not always), so
    `..` counts as outside when it is so from every folder the session went to; readonly_hook.py, which Claude Code
    tells the true folder, has judged each command before it ran."""
    root = guard.norm(cwd).rstrip('/')
    uses, failed, refused = [], set(), set()
    for f in meter.turn_files(folder):
        for o in meter.events(f):
            content = o['message'].get('content') if isinstance(o.get('message'), dict) else None
            for b in content if isinstance(content, list) else []:
                if isinstance(b, dict) and b.get('type') == 'tool_use':
                    uses.append(b)
                elif isinstance(b, dict) and b.get('type') == 'tool_result' and b.get('is_error'):
                    failed.add(b.get('tool_use_id'))
                    if guard.WHY[:60] in str(b.get('content')):
                        refused.add(b.get('tool_use_id'))
    seen, out_ = [root], []
    for b in uses:
        inp = b.get('input') or {}
        if b.get('name') == 'Bash':
            looks = [guard.look(str(inp.get('command') or ''), h, root) for h in seen]
            away = all(a for a, _ in looks)
            if b['id'] not in refused:                       # a refused command never ran, nor did its `cd`
                seen += [h for h in dict.fromkeys(h for _, h in looks) if h not in seen]
        else:
            away = [inp[k] for k in ('file_path', 'path', 'pattern') if inp.get(k)
                    and (k != 'pattern' or b.get('name') == 'Glob') and guard.leaves(str(inp[k]), root, root)]
        if away:
            out_.append({'tool': b['name'], 'input': json.dumps(inp, ensure_ascii=False)[:400],
                         'read': b['id'] not in failed})
    return out_


def refusals(folder):
    """Calls refused by the permission mode or by readonly_hook.py."""
    return sum((o.get('type') == 'system' and o.get('subtype') == 'permission_denied')
               or (o.get('type') == 'user' and guard.WHY[:60] in json.dumps(o, ensure_ascii=False))
               for f in meter.turn_files(folder) for o in meter.events(f))


def given(folder):
    """The final answer in a session's log, when it gave one, else None. A shell command it left running in the
    background keeps session.ask waiting to the time limit, though the answer is there."""
    text = None
    for f in meter.turn_files(folder):
        for o in meter.events(f):
            if o.get('type') == 'result':
                ok = not o.get('is_error') and o.get('subtype') == 'success'
                text = str(o.get('result') or '').strip() if ok else None
            elif o.get('type') in ('assistant', 'user'):
                text = None
    return text or None


def one(q, cond, prompt, folder):
    """One attempt in its own folder -> the record (void: why it does not count, else None)."""
    os.makedirs(folder)
    mcp = os.path.join(folder, 'mcp.json')
    common.write_json(mcp, {'mcpServers': {}})
    cwd = work(FOLDER[cond])
    s = session.Session(folder, cwd, mcp, cli=ReadOnlyCli(cond, mcp))
    t0, void, res = time.time(), None, {'ok': False, 'text': ''}
    try:
        s.start()
        common.note_proc(folder, s.proc.pid)
        res = s.ask(prompt, t0 + LIMIT_S)
    except (TimeoutError, EOFError) as e:
        s.kill()
        res = {'ok': bool(given(folder)), 'text': given(folder) or ''}
        void = None if res['ok'] else f'bench: {e}'
    finally:
        s.close()
    m = meter.session(folder)
    away = outside(folder, cwd)
    if m['limit']:
        void = 'limit'
    elif any(a['read'] for a in away):
        void = 'leak'
    elif not void and (not res['ok'] or not res['text'].strip()):
        void = 'bench: no answer'
    elif not void and m['models'] != [common.MODEL]:
        void = f"bench: ran on {m['models']}"
    names = [(n, i) for n, i in meter.tool_inputs([folder])]
    rec = {'q': q, 'cond': cond, 'void': void, 'text': res['text'], 'usd': round(m['usd'] + m['usd_estimated'], 6),
           'tokens': m['tokens'], 'models': m['models'], 'secs': round(time.time() - t0, 1), 'calls': len(names),
           'ab_calls': sum(n == 'Bash' and bool(re.search(r'\bab (show|list)\b', i)) for n, i in names),
           'outside': away, 'refused': refusals(folder), 'limit': m['limit'], 'five_hour': m['five_hour']}
    common.write_json(os.path.join(folder, 'record.json'), rec)
    return rec


# ---------------------------------------------------------------- the answers
def records(kind):
    return [r for r in (common.read_json(p) for p in sorted(glob.glob(out(kind, '*', '*', 'record.json')))) if r]


def spent():
    return (sum(r['usd'] for k in ('dry', 'raw') for r in records(k))
            + sum(r.get('usd') or 0 for p in glob.glob(out('judge-*.jsonl')) for r in score.rows(p)))


def end_left(kind):
    """Sessions of a run that was cut off: ended (pid, creation time and program must fit) and kept as void, so that
    their cost still counts."""
    for folder in glob.glob(out(kind, '*', 'try-*')):
        if not os.path.exists(os.path.join(folder, 'record.json')):
            for mark in common.read_json(os.path.join(folder, 'procs.json')) or []:
                common.end_tree(mark)
            m = meter.session(folder)
            q, cond = os.path.basename(os.path.dirname(folder)).split('-')
            common.write_json(os.path.join(folder, 'record.json'), {
                'q': q, 'cond': cond, 'void': 'bench: cut off', 'text': '', 'usd': m['usd'] + m['usd_estimated'],
                'calls': 0, 'ab_calls': 0, 'outside': [], 'secs': None})


def recheck():
    """Looks for reads outside the folder again, in the logs of all answers, with the check as it is now. An answer that
    was void only for that and read nothing outside counts after all, and so does one the runner waited on too long
    though it had been given (`given`); what was drawn in its place is surplus: the first
    answer that counts is the one that is judged."""
    changed = []
    for base in sorted(glob.glob(out('raw', '*'))):
        first = True
        for p in sorted(glob.glob(os.path.join(glob.escape(base), 'try-*', 'record.json'))):
            r = common.read_json(p)
            was = r['void']
            r['outside'] = outside(os.path.dirname(p), work(FOLDER[r['cond']]))
            leak = any(a['read'] for a in r['outside'])
            late = given(os.path.dirname(p)) if 'time limit' in str(was) else None
            if late:
                r['text'] = late
            if was in (None, 'leak') or late:
                r['void'] = 'leak' if leak else None if first else 'surplus'
            first = first and bool(r['void'])
            if r['void'] != was:
                r['void_was'] = was
                changed.append([r['q'], r['cond'], os.path.basename(os.path.dirname(p)), was, r['void']])
            common.write_json(p, r)
    return changed


def check_folders(when):
    want = common.read_json(out('folders.json'))['state']
    bad = [c for c, n in FOLDER.items() if fingerprint(work(n)) != want[c]]
    if bad:
        raise SystemExit(f'{when}: the folder of {bad} was changed: nothing after the last check counts')


def answer(kind, jobs, only=None):
    end_left(kind)
    check_folders('before')
    todo = [p for p in score.ask(questions()) if not only or p['q'] == only]
    have = {(r['q'], r['cond']) for r in records(kind) if not r['void']}
    todo = [p for p in todo if (p['q'], p['cond']) not in have]
    stop, lock = [], threading.Lock()
    running = [0]

    def work_one(p):
        base = out(kind, f"{p['q']}-{p['cond']}")
        for _ in range(TRIES):
            with lock:
                recs = records(kind)
                mean = sum(r['usd'] for r in recs) / len(recs) if len(recs) >= 9 else FIRST_GUESS_USD
                done = sum(not r['void'] for r in recs)
                if not stop and common.usage_block(mean * (running[0] + 1)):
                    stop.append((common.EXIT_LIMIT, f'5-hour window: {common.live_usage()}'))
                total = spent() + mean * (len(have) + len(todo) - done)
                if not stop and kind == 'raw' and total > BUDGET_USD:
                    stop.append((3, f'{total:.1f} USD expected in all, limit {BUDGET_USD}'))
                if stop:
                    return
                running[0] += 1
                n = 1 + len(glob.glob(os.path.join(glob.escape(base), 'try-*')))
            try:
                r = one(p['q'], p['cond'], p['prompt'], os.path.join(base, f'try-{n}'))
            finally:
                with lock:
                    running[0] -= 1
            print(p['q'], p['cond'], r['void'] or 'ok', f"{r['usd']:.3f} USD {r['secs']:.0f}s {r['calls']} calls", flush=True)
            if r['void'] == 'limit':
                stop.append((common.EXIT_LIMIT, 'refused by the limit'))
            if not r['void']:
                return
        print(p['q'], p['cond'], f'no answer that counts after {TRIES} tries', flush=True)

    with cf.ThreadPoolExecutor(jobs) as ex:
        for f in [ex.submit(work_one, p) for p in todo]:
            f.result()
    check_folders('after')
    got = {(r['q'], r['cond']) for r in records(kind) if not r['void']}
    left = sum((p['q'], p['cond']) not in got for p in todo)
    print(json.dumps({'left': left, 'usd_all': round(spent(), 3), 'stopped': stop[:1]}, ensure_ascii=False))
    return stop[0][0] if stop else int(left > 0)


# ---------------------------------------------------------------- the judge
def template_id():
    return hashlib.sha256(score.template('judge').encode()).hexdigest()[:12]


def judge(name, answers, jobs):
    """Sends the prompts still without a readable reply -> verdict rows. An unreadable reply is asked again, not guessed."""
    qs = {q['id']: q for q in questions()}
    prompts = score.judge_prompts(list(qs.values()), answers)
    score.write(out(f'prompts-{name}.jsonl'), prompts)
    path = out(f'judge-{name}.jsonl')
    rows = score.rows(path) if os.path.exists(path) else []
    lock = threading.Lock()

    def readable(p, reply):
        try:
            got = score.parse(reply)
            return all(score.verdict(qs[p['q']], got[k]) for k in p['letters'])
        except (KeyError, ValueError, TypeError):
            return False

    def send(p):
        sha = hashlib.sha256(p['prompt'].encode()).hexdigest()[:12]
        for _ in range(3):
            if any(r['q'] == p['q'] and r['sha'] == sha and r['ok'] for r in rows):
                return
            r = trial_runtime.PlainCli(model=JUDGE).ask(p['prompt'], model=JUDGE, timeout=300)
            if r.get('model') == common.MODEL:
                raise SystemExit('the judge ran on the answering model')
            row = {'q': p['q'], 'sha': sha, 'ok': r['ok'] and readable(p, r['text']), 'reply': r['text'],
                   'usd': r['cost_usd'], 'model': r.get('model'), 'error': r.get('error')}
            with lock:
                rows.append(row)
                with open(path, 'a', encoding='utf-8', newline='\n') as fh:
                    fh.write(json.dumps(row, ensure_ascii=False) + '\n')

    with cf.ThreadPoolExecutor(jobs) as ex:
        list(ex.map(send, prompts))
    shas = {p['q']: hashlib.sha256(p['prompt'].encode()).hexdigest()[:12] for p in prompts}
    return prompts, [r for r in rows if r['ok'] and r['sha'] == shas.get(r['q'])]


def calibrate(jobs):
    qs = questions()
    prompts, rows = judge('calibrate-' + template_id(), score.calibration(qs), jobs)
    t = score.tally(qs, prompts, rows)
    off = [{'q': q, 'made as': c, 'judged': v} for q, m in t['marks'].items() for c, v in m.items() if v != c]
    good = sum(v == c for m in t['marks'].values() for c, v in m.items())
    rec = {'template': template_id(), 'judge': JUDGE, 'right': good, 'of': 3 * len(qs), 'passed': good >= CALIBRATE_MIN,
           'off': off, 'missing': t['missing']}
    common.write_json(out(f'calibration-{template_id()}.json'), rec)
    return rec


def judge_real(jobs):
    cal = common.read_json(out(f'calibration-{template_id()}.json'), {})
    if not cal.get('passed') or cal.get('judge') != JUDGE:
        raise SystemExit('this judge prompt has not passed the calibration')
    good = [r for r in records('raw') if not r['void']]
    if len(good) != 3 * len(questions()):
        raise SystemExit(f'{len(good)} answers of {3 * len(questions())}')
    answers = [{'q': r['q'], 'cond': r['cond'], 'text': r['text']} for r in good]
    score.write(out('answers.jsonl'), answers)
    prompts, rows = judge('real', answers, jobs)
    score.write(out('verdicts.jsonl'), [{'q': r['q'], 'reply': r['reply']} for r in rows])
    return score.tally(questions(), prompts, rows)


def report():
    t = score.tally(questions(), score.rows(out('prompts-real.jsonl')), score.rows(out('verdicts.jsonl')))
    recs = records('raw')
    changed = {q['id'] for q in questions() if q['changed']}
    for c in score.CONDS:
        good = [r for r in recs if r['cond'] == c and not r['void']]
        t['conds'][c].update(
            {f'{v}_changed': sum(m[c] == v for q, m in t['marks'].items() if q in changed)
             for v in ('right', 'wrong', 'unknown')},
            usd_per_question=round(sum(r['usd'] for r in good) / max(1, len(good)), 4),
            usd=round(sum(r['usd'] for r in good), 3), calls=round(sum(r['calls'] for r in good) / max(1, len(good)), 1),
            refused_calls=sum(r['refused'] for r in good), used_ab=sum(r['ab_calls'] > 0 for r in good),
            outside_refused=sum(not a['read'] for r in good for a in r['outside']))
    t['voids'] = [{'q': r['q'], 'cond': r['cond'], 'why': r['void'], 'usd': r['usd']} for r in recs if r['void']]
    t['usd'] = {'answers': round(sum(r['usd'] for r in recs if not r['void']), 3),
                'voids': round(sum(r['usd'] for r in recs if r['void']), 3),
                'dry': round(sum(r['usd'] for r in records('dry')), 3), 'all': round(spent(), 3)}
    t['usd']['judge'] = round(t['usd']['all'] - t['usd']['answers'] - t['usd']['voids'] - t['usd']['dry'], 3)
    common.write_json(out('summary.json'), t)
    return t


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('what', choices=('setup', 'dry', 'calibrate', 'answer', 'recheck', 'judge', 'report'))
    ap.add_argument('--repo')
    ap.add_argument('--q', default='Q01')
    ap.add_argument('--jobs', type=int, default=4)
    a = ap.parse_args(argv)
    if a.what in ('dry', 'answer'):
        return answer('dry' if a.what == 'dry' else 'raw', a.jobs, a.q if a.what == 'dry' else None)
    r = {'setup': lambda: setup(a.repo), 'calibrate': lambda: calibrate(a.jobs), 'judge': lambda: judge_real(a.jobs),
         'recheck': recheck, 'report': report}[a.what]()
    print(json.dumps(r, ensure_ascii=False, indent=1))
    return 0


if __name__ == '__main__':
    sys.exit(main())
