"""R19905: the two candidate pools of the long-term-memory test, drawn from a family's own records (read-only).

    python tools/memory_bench/pools.py questions --plan <plan folder> --out <file.jsonl>
    python tools/memory_bench/pools.py said      --plan <plan folder> --out <file.jsonl>   (to look for later decisions)
    python tools/memory_bench/pools.py tasks     --plan <plan folder> --repo <code repo> --out <file.jsonl>
    python tools/memory_bench/pools.py check     --repo <code repo> --pool <tasks.jsonl> --work <dir> --out <file.jsonl> [--take <id,..>]

    python tools/memory_bench/pools.py export    --repo <code repo> --pool <checked.jsonl> --take <id,id,...>
                                                 --out <tasks.json>

The rules (README.md, "Drawing") are fixed here so that nobody picks by hand: both pools come out in a seeded
random order, and are then walked from the top. Neither looks at whether a knowledge entry covers a decision.
Task texts and user words are private: --out belongs in the plan folder, never in this repository.
"""
import argparse
import ast
import concurrent.futures
import hashlib
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
import xml.etree.ElementTree as ET
from datetime import datetime

FREEZE = '2026-12-27T00:00:00-06:00'      # records after this do not exist for the test
OLD_DAYS = 21                             # "weeks ago": a decision at least this old at FREEZE
KNOW_SINCE = '2026-12-08T00:25:05-06:00'  # the knowledge repository has its own history from here
SEED = 'R19905'
MAX_SRC_LINES = 250                       # added + removed outside tests/: a task one worker does in one turn
WORD = re.compile(r'[A-Za-z_][A-Za-z0-9_]{3,}')
TEXT_EXT = ('.py', '.js', '.md', '.json', '.toml', '.html', '.css', '.ts')


def when(ts):
    return datetime.fromisoformat(ts).timestamp()


def order(key):
    """The seeded random order: a hash, so adding or dropping one candidate moves no other."""
    return hashlib.sha256(f'{SEED}:{key}'.encode()).hexdigest()


def events(plan):
    """Every board event once, oldest first: the live log and the monthly archive overlap."""
    board = os.path.join(plan, '_board')
    arch = os.path.join(board, 'archive')
    paths = [os.path.join(arch, n) for n in sorted(os.listdir(arch))] if os.path.isdir(arch) else []
    seen = {}
    for p in paths + [os.path.join(board, 'board.jsonl')]:
        with open(p, encoding='utf-8') as f:
            for line in f:
                try:
                    e = json.loads(line)
                except ValueError:
                    continue
                if e.get('seq') is not None and e.get('t', 0) < when(FREEZE):
                    seen[e['seq']] = e
    return [seen[k] for k in sorted(seen)]


def said(plan):
    return said_in(events(plan))


def said_in(evs):
    """Every place the user said something, oldest first: cards they typed, and questions they answered."""
    posts = {e['id']: e for e in evs if e['op'] == 'post'}
    out = []
    for e in evs:
        if e['op'] == 'post' and e.get('from') == 'user':
            body = re.split(r'\n*Quoting R\d+', e.get('body') or '')[0].strip()
            title = e.get('title') or ''
            words = body if body.startswith(title.rstrip('…')[:20]) else f'{title}\n{body}'.strip()
            out.append({'id': e['id'], 'ts': e['ts'], 'how': 'typed', 'words': words, 'refs': e.get('refs') or []})
        elif e['op'] == 'done' and e.get('instance') == 'ui' and (posts.get(e['id']) or {}).get('to') == 'user':
            q = posts[e['id']]
            words = e.get('result') or (e.get('fields') or {}).get('conclusion') or ''
            out.append({'id': e['id'], 'ts': e['ts'], 'how': 'answered', 'words': words,
                        'asked': f"{q.get('title')}\n{q.get('body')}", 'refs': q.get('refs') or []})
    return out


def questions(plan):
    """What the user said at least OLD_DAYS before FREEZE, in the drawing order."""
    cut = when(FREEZE) - OLD_DAYS * 86400
    return sorted((c for c in said(plan) if when(c['ts']) <= cut), key=lambda c: order('q:' + c['id']))


def git(repo, *args, text=True):
    r = subprocess.run(['git', '-C', repo, *args], capture_output=True, check=True)
    return r.stdout.decode('utf-8', 'replace') if text else r.stdout


def tree(repo, commit):
    """{path: text} of a commit's text files."""
    out = {}
    with tarfile.open(fileobj=io.BytesIO(git(repo, 'archive', commit, text=False))) as tar:
        for m in tar:
            if m.isfile() and m.name.endswith(TEXT_EXT):
                out[m.name] = tar.extractfile(m).read().decode('utf-8', 'replace')
    return out


def tests_of(source):
    """{node id tail: source} of the test functions in a test file."""
    out = {}
    if not source:
        return out
    top = ast.parse(source)
    for node in top.body:
        group = [(node.name + '::', n) for n in node.body] if isinstance(node, ast.ClassDef) else [('', node)]
        for pre, n in group:
            if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n.name.startswith('test'):
                out[pre + n.name] = ast.get_source_segment(source, n)
    return out


def words(texts):
    """The names in the texts; a card id (in a comment or docstring) is no name."""
    return {w for t in texts for w in WORD.findall(t) if not re.fullmatch(r'R\d+', w)}


def split_tests(before, after, text):
    """The commit's new or changed tests -> (fair, unfair {test: names}). Unfair: it uses a name the commit's source
    brought in and that is neither in the start code nor in the task text, so no worker could know to use it."""
    src = {p for p in after if not p.startswith('tests/') and after[p] != before.get(p)}
    new = words(after[p] for p in src) - words(before.values()) - words([text])
    fair, unfair = [], {}
    for p in sorted(after):
        if re.fullmatch(r'tests/(.+/)?test_\w+\.py', p) and after[p] != before.get(p):
            old = tests_of(before.get(p))
            for name, body in tests_of(after[p]).items():
                if old.get(name) != body:
                    bad = sorted(words([body]) & new)
                    if bad:
                        unfair[f'{p}::{name}'] = bad
                    else:
                        fair.append(f'{p}::{name}')
    return fair, unfair


def one_task(repo, post, claim_t, commit, used, know):
    """-> the candidate, with `out` = the first rule it fails (None: it goes on to `check`)."""
    text = f"{post.get('title')}\n{post.get('body') or ''}"
    c = {'id': post['id'], 'from': post.get('from'), 'text': text, 'used': sorted(used), 'commit': commit,
         'claimed': claim_t, 'out': None}

    def fail(why):
        c['out'] = why
        return c
    if 'Quoting R' in text or post.get('refs'):
        return fail('text not complete: builds on an earlier card')
    if (post.get('title') or '').startswith('[') or post.get('type'):
        return fail('housekeeping card (merge, recheck, playbook)')
    stat = [line.split('\t') for line in git(repo, 'diff', '--numstat', commit + '^', commit).splitlines()]
    src = [(p, int(a) + int(d)) for a, d, p in stat if a != '-' and not p.startswith('tests/')]
    c['src_lines'] = sum(n for _, n in src)
    c['src_files'] = [p for p, _ in src]
    if not any(p.endswith(('.py', '.js')) for p in c['src_files']):
        return fail('changes no code')
    if c['src_lines'] > MAX_SRC_LINES:
        return fail('too large')
    c['start'] = git(repo, 'rev-parse', commit + '^').strip()
    c['knowledge'] = git(know, 'rev-list', '-1', f'--before={int(claim_t)}', 'HEAD').strip()
    have = set(git(know, 'ls-tree', '-r', '--name-only', c['knowledge'], 'knowledge/').split())
    c['used'] = [u for u in c['used'] if 'knowledge/' + u in have]
    if not c['used']:
        return fail('the entry it opened did not exist yet at its start')
    if subprocess.run(['git', '-C', know, 'grep', '-qw', post['id'], c['knowledge'], '--', 'knowledge/']).returncode == 0:
        return fail('the knowledge at its start already names this card')
    c['tests'], c['unfair_tests'] = split_tests(tree(repo, c['start']), tree(repo, commit), text)
    if not c['tests']:
        return fail('no new or changed test a worker could meet from the text alone')
    if len(c['tests']) < len(c['unfair_tests']):
        return fail('most of its tests use names the text does not give')
    return c


def tasks(plan, repo):
    evs, know = events(plan), os.path.join(plan, '.brickyard')
    posts = {e['id']: e for e in evs if e['op'] == 'post'}
    claims, used, commits = {}, {}, {}
    for e in evs:
        if e['op'] == 'claim':
            claims.setdefault(e['id'], e['t'])
    with open(os.path.join(plan, '_runtime', 'knowledge-usage.json'), encoding='utf-8') as f:
        for v in json.load(f).values():
            r = v.get('r') if isinstance(v, dict) else None
            if r and r.get('used'):
                used.setdefault(r['item'], set()).update(r['used'])
    for line in git(repo, 'log', '--first-parent', '--format=%H %s', f'--before={FREEZE}').splitlines():
        m = re.match(r'(\w+) (R\d+):', line)
        if m:
            commits.setdefault(m[2], []).append(m[1])
    todo = [(posts[i], claims[i], commits[i][0], used[i]) for i in used
            if i in posts and i in claims and len(commits.get(i, [])) == 1 and claims[i] > when(KNOW_SINCE)]
    print(f'{len(used)} cards opened an entry; {sum(i in commits for i in used)} of them landed a commit; '
          f'{len(todo)} with exactly one commit since {KNOW_SINCE[:10]}', file=sys.stderr)
    with concurrent.futures.ProcessPoolExecutor(8) as ex:
        out = list(ex.map(one_task, [repo] * len(todo), *zip(*todo), [know] * len(todo)))
    return sorted(out, key=lambda c: order('t:' + c['id']))


def unpack(repo, commit, dest):
    shutil.rmtree(dest, ignore_errors=True)
    os.makedirs(dest)
    with tarfile.open(fileobj=io.BytesIO(git(repo, 'archive', commit, text=False))) as tar:
        tar.extractall(dest, filter='data')


def test_env(root):
    """The environment the old code's tests run in: its own src first and nothing of the session that runs this. A
    worker's PYTHONPATH points at today's brickyard, which a test file that sets no path would import instead."""
    env = {k: v for k, v in os.environ.items() if not k.startswith(('AB_', 'CLAUDE', 'PYTHON'))}
    return {**env, 'PYTHONPATH': os.path.join(root, 'src'), 'PYTHONUTF8': '1'}


def run_tests(root, files, timeout=1500):
    """{node id: passed | failed | skipped} of whole test files, four at a time (the merge queue's file takes many
    minutes in one process)."""
    xml = os.path.join(root, 'junit.xml')
    subprocess.run([sys.executable, '-m', 'pytest', '-q', '-p', 'no:cacheprovider', '-n', '4', f'--junitxml={xml}', *files],
                   cwd=root, env=test_env(root), capture_output=True, timeout=timeout)
    out = {}
    if not os.path.exists(xml):
        return out
    for case in ET.parse(xml).getroot().iter('testcase'):
        cls = case.get('classname') or ''
        path = next((f for f in files if (cls + '.').startswith(f[:-3].replace('/', '.') + '.')), None)
        if path is None:
            continue
        inner = cls[len(path) - 3:].strip('.')
        node = '::'.join(x for x in (path, inner.replace('.', '::'), case.get('name').split('[')[0]) if x)
        bad = case.find('failure') is not None or case.find('error') is not None
        state = 'failed' if bad else 'skipped' if case.find('skipped') is not None else 'passed'
        if out.get(node) != 'failed':
            out[node] = state
    return out


def check(repo, c, work):
    """Run the commit's test files on the start code and on the landed code. `accept`: failed before, pass after
    (a worker must turn them green); `keep`: passed before and after (a worker must not break them)."""
    files = sorted({t.split('::')[0] for t in c['tests']} | {t.split('::')[0] for t in c['unfair_tests']})
    got = {}
    for side, commit in (('start', c['start']), ('landed', c['commit'])):
        root = os.path.join(work, f"{c['id']}-{side}")
        unpack(repo, commit, root)
        for p in git(repo, 'diff', '--name-only', '--diff-filter=AM', c['start'], c['commit'], '--', 'tests/').split():
            data = git(repo, 'show', f"{c['commit']}:{p}", text=False)
            os.makedirs(os.path.dirname(os.path.join(root, p)), exist_ok=True)
            with open(os.path.join(root, p), 'wb') as f:
                f.write(data)
        try:
            got[side] = run_tests(root, files)
        except subprocess.TimeoutExpired:
            c['out'] = f'not checked: the tests of the {side} code ran past the limit'
            return c
        finally:
            shutil.rmtree(root, ignore_errors=True)
    a, b = got['start'], got['landed']
    c['accept'] = [t for t in c['tests'] if a.get(t) == 'failed' and b.get(t) == 'passed']
    c['keep'] = sorted(t for t in b if b[t] == 'passed' and a.get(t) == 'passed')
    c['landed_failed'] = sorted(t for t in b if b[t] == 'failed')
    c['out'] = None if c['accept'] else 'no fair test fails at the start and passes when landed'
    return c


def write(path, items):
    with open(path, 'w', encoding='utf-8', newline='\n') as f:
        for i in items:
            f.write(json.dumps(i, ensure_ascii=False) + '\n')


def export(repo, pool, take, out):
    """The chosen tasks as the `knowledge` list of tools/replay_bench's task data (R19901). `knowledge_commit`: the
    entries as they were when the task was first claimed. `suite` (what the start code already fails) is not in it:
    replay_bench's select_tasks.suite measures that on the machine that runs."""
    have, tasks_ = {c['id']: c for c in pool}, []
    for i in take:
        c = have[i]
        if c['out']:
            raise SystemExit(f"{i} is out: {c['out']}")
        changed = git(repo, 'diff', '--name-only', '--diff-filter=AM', c['start'], c['commit'], '--', 'tests/').split()
        tasks_.append({'id': i, 'title': c['text'].split('\n')[0], 'text': c['text'], 'start': c['start'],
                       'ref': c['commit'], 'test_files': changed, 'fail_to_pass': c['accept'],
                       'pass_to_pass': c['keep'], 'interface': '', 'knowledge_commit': c['knowledge'],
                       'used': c['used'], 'not_graded': c['unfair_tests']})
    with open(out, 'w', encoding='utf-8', newline='\n') as f:
        json.dump({'knowledge': tasks_}, f, ensure_ascii=False, indent=1)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('what', choices=('said', 'questions', 'tasks', 'check', 'export'))
    for name in ('plan', 'repo', 'pool', 'work', 'take'):
        ap.add_argument('--' + name)
    ap.add_argument('--out', required=True)
    ap.add_argument('--jobs', type=int, default=3)
    a = ap.parse_args(argv)
    if a.what == 'export':
        with open(a.pool, encoding='utf-8') as f:
            return export(a.repo, list(map(json.loads, f)), a.take.split(','), a.out)
    if a.what in ('said', 'questions'):
        out = said(a.plan) if a.what == 'said' else questions(a.plan)
    elif a.what == 'tasks':
        out = tasks(a.plan, a.repo)
    else:
        with open(a.pool, encoding='utf-8') as f:
            pool = [c for c in map(json.loads, f) if not c['out'] and (not a.take or c['id'] in a.take.split(','))]
        done = {}
        if os.path.exists(a.out):               # a finished check is kept: the run can be stopped and started again
            with open(a.out, encoding='utf-8') as f:
                done = {c['id']: c for c in map(json.loads, f)}
        with concurrent.futures.ThreadPoolExecutor(a.jobs) as ex:
            for c in ex.map(lambda c: check(a.repo, c, a.work), [c for c in pool if c['id'] not in done]):
                done[c['id']] = c
                write(a.out, sorted(done.values(), key=lambda c: order('t:' + c['id'])))
        out = sorted(done.values(), key=lambda c: order('t:' + c['id']))
    write(a.out, out)
    tally = {}
    for c in out:
        why = c.get('out') or 'in'
        tally[why] = tally.get(why, 0) + 1
    for why, n in sorted(tally.items(), key=lambda x: -x[1]):
        print(f'{n:4} {why}')


if __name__ == '__main__':
    main()
