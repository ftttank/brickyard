"""R19905: the three folders a question is answered in, each frozen at pools.FREEZE.

    python tools/memory_bench/conditions.py --plan <plan folder> --repo <code repo> --out <dir>

    <out>/none/repo            the code repository at its last commit before FREEZE, with its history
    <out>/progress/...         the same, and PROGRESS.md: one line per finished card and per answer of the user
    <out>/board/...            the same, and _board/ (every event before FREEZE) and knowledge/ (as committed then)

PROGRESS.md is made to be a strong opponent, not a weak one: same period and same records as the board, the user's own
words nearly in full, what they were asked and each result by its opening, nothing summarised away, newest last. A real one is shorter.
"""
import argparse
import io
import json
import os
import re
import shutil
import subprocess
import tarfile

import pools

WORDS_MAX = 600                 # of what the user wrote (longer ones are mostly pasted text)
RESULT_MAX = 300                # of a result: its conclusion field, or an older result's opening
MACHINE = ('daemon', 'reconcile')       # cards the program posts to itself: a progress file would not have them


def one_line(text, limit):
    text = re.sub(r'\s+', ' ', re.sub(r'^\(settled by the board[^)]*\)', '', text or '')).strip()
    return text if len(text) <= limit else text[:limit].rstrip() + '…'


def progress(evs):
    """The text of PROGRESS.md: what a worker that ends each task with a line would have written."""
    posts = {e['id']: e for e in evs if e['op'] == 'post'}
    said = {id_: w for id_, w in ((c['id'], c['words']) for c in pools.said_in(evs))}
    out, day = ['# Progress', ''], None
    for e in evs:
        p = posts.get(e.get('id')) or {}
        if e['op'] != 'done' or p.get('from') in MACHINE or p.get('type'):
            continue
        if e['ts'][:10] != day:
            day = e['ts'][:10]
            out += ['', f'## {day}', '']
        if p.get('to') == 'user':
            asked = one_line(f"{p.get('title')} {p.get('body') or ''}", WORDS_MAX)
            out.append(f"- Asked the user: {asked} | The user answered: "
                       f"{one_line(e.get('result') or (e.get('fields') or {}).get('conclusion'), WORDS_MAX)}")
        else:
            ask = said.get(e['id']) if p.get('from') == 'user' else p.get('title')
            who = 'The user asked' if p.get('from') == 'user' else 'Task'
            result = (e.get('fields') or {}).get('conclusion') or e.get('result')
            out.append(f'- {who}: {one_line(ask, WORDS_MAX)} | Done: {one_line(result, RESULT_MAX)}')
    return '\n'.join(out) + '\n'


def last_before_freeze(repo, *rev):
    return pools.git(repo, 'rev-list', '-1', f'--before={pools.FREEZE}', *(rev or ('HEAD',))).strip()


def clone(repo, dest):
    """The repository with the freeze commit's history and nothing later: no other branch, tag or remote."""
    sha = last_before_freeze(repo, '--first-parent', 'HEAD')
    os.makedirs(dest)
    for args in (['init', '-q', '-b', 'master'], ['fetch', '-q', '--no-tags', os.path.abspath(repo), sha],
                 ['reset', '-q', '--hard', 'FETCH_HEAD']):
        subprocess.run(['git', '-C', dest, *args], check=True)
    os.remove(os.path.join(dest, '.git', 'FETCH_HEAD'))
    return sha


def build(plan, repo, out):
    evs = pools.events(plan)
    know = os.path.join(plan, '.brickyard')
    base = os.path.join(out, 'none', 'repo')
    made = {'repo': clone(repo, base), 'knowledge': last_before_freeze(know), 'events': len(evs)}
    for cond in ('progress', 'board'):
        shutil.copytree(base, os.path.join(out, cond, 'repo'))
    text = progress(evs)
    with open(os.path.join(out, 'progress', 'PROGRESS.md'), 'w', encoding='utf-8', newline='\n') as f:
        f.write(text)
    made['progress_chars'] = len(text)
    os.makedirs(os.path.join(out, 'board', '_board'))
    pools.write(os.path.join(out, 'board', '_board', 'board.jsonl'), evs)
    with tarfile.open(fileobj=io.BytesIO(pools.git(know, 'archive', made['knowledge'], 'knowledge', text=False))) as tar:
        tar.extractall(os.path.join(out, 'board'), filter='data')
    with open(os.path.join(out, 'made.json'), 'w', encoding='utf-8') as f:
        json.dump(made, f, indent=1)
    return made


if __name__ == '__main__':
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    for name in ('plan', 'repo', 'out'):
        ap.add_argument('--' + name, required=True)
    a = ap.parse_args()
    print(json.dumps(build(a.plan, a.repo, a.out)))
