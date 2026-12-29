"""R11968-3: the knowledge repository (`<plan folder>/.brickyard`, knowledge.knowledge_repo) refuses, at commit, a
skill file whose front matter cannot be read and a knowledge entry that breaks the entry rules (plan.knowledge_lint).

One place only: the repository's own hooks (pre-commit, pre-merge-commit). A card's knowledge worktree, the main
checkout and the daemon's merges (a card's branch: knowtrees.land, `--no-ff` so a merge always makes a commit and
the hook runs; the cloud join: mergequeue.join) all commit in this one repository, so they all pass it. No train:
each file is checked on its own, under a second, and the result does not flake (R11968).

The daemon writes the hooks (install, every tick, rewritten only when they differ); nobody installs them by hand.
What is checked: only the files the commit adds or changes (an entry that was already wrong elsewhere does not
block an unrelated commit), as they are in the index (what is committed, not the working tree):
- skills/**/RULE.md: actionrules.load reads it (front matter, keys, triggers ...) as the daemon will at the next
  start, and its topic is not a brickyard package skill nor in a second folder;
- knowledge/*.md (not archive/, not `_`/`.` names): plan.knowledge_lint's problems that name it.
A fault of the check itself (not a problem it found) lets the commit through with a note: a broken checker must
not stop every knowledge commit (R11780: one fault stalled every card).
"""
import os
import shutil
import subprocess
import sys
import tempfile

from .prompttext import texts
from .winproc import quiet_kw

TEXT = texts(__file__)
MARK = 'brickyard knowcheck'     # every line the hook prints starts with it (knowtrees.land tells a refusal by it)
HOOKS = ('pre-commit', 'pre-merge-commit')


def _git(args, cwd=None):
    p = subprocess.run(['git'] + args, cwd=cwd, capture_output=True, text=True, encoding='utf-8', errors='replace',
                       stdin=subprocess.DEVNULL, **quiet_kw())
    return p.returncode, p.stdout


def _changed(cwd=None):
    """-> [repo-relative path] the commit adds or changes (index against HEAD; every indexed file before the
    first commit)."""
    rc, out = _git(['diff', '--cached', '--name-only', '--no-renames', '--diff-filter=ACMRT', 'HEAD'], cwd)
    if rc != 0:
        rc, out = _git(['ls-files'], cwd)
    return [l.strip() for l in out.splitlines() if l.strip()] if rc == 0 else []


def _is_entry(p):
    parts = p.split('/')
    return len(parts) == 2 and parts[0] == 'knowledge' and parts[1].endswith('.md') and parts[1][0] not in '_.'


def _is_skill(p):
    return p.startswith('skills/') and p.endswith('/RULE.md')


def check_tree(root, changed):
    """-> [problem] of the `changed` paths (repo-relative, '/') in the tree at `root` (knowledge/, skills/)."""
    from . import plan
    out = []
    entries = {p.split('/')[1] for p in changed if _is_entry(p)}
    kdir = os.path.join(root, 'knowledge')
    if entries and os.path.isdir(kdir):
        probs, _total, _n = plan.knowledge_lint(kdir)
        # its own line, or the other side of a same-title / same-anchor pair ("... same title as <n>")
        out += [f'knowledge/{x}' for x in probs if any(x.startswith(n + ':') or f' as {n}' in x for n in entries)]
    skills = [p for p in changed if _is_skill(p)]
    if skills:
        out += _skill_problems(root, skills)
    return out


def _skill_problems(root, skills):
    from . import actionrules as ar
    out = []
    sroot = os.path.join(root, 'skills')
    topics = {}
    for _k, topic, p in ar.rule_places(sroot):
        topics.setdefault(topic, []).append(os.path.relpath(p, root).replace('\\', '/'))
    for rel in skills:
        sub = rel.split('/')[1:]        # <kind>/<topic>/RULE.md, or <topic>/RULE.md (the layout before R4844)
        topic = sub[-2] if len(sub) >= 2 else ''
        tmp = tempfile.mkdtemp(prefix='knowcheck-')
        try:
            dst = os.path.join(tmp, *sub)
            os.makedirs(os.path.dirname(dst), exist_ok=True)
            shutil.copyfile(os.path.join(root, *rel.split('/')), dst)
            try:
                ar.load(tmp, family='check')
            except Exception as e:      # whatever the loader trips on, the daemon's start would trip on too
                msg = str(e) or type(e).__name__
                out.append(f'{rel}: {msg.replace(dst, "").lstrip(": ")}')
                continue
        finally:
            shutil.rmtree(tmp, ignore_errors=True)
        if topic in ar.RULES:
            out.append(TEXT('skill.package-name', rel=rel, topic=topic))
        if len(topics.get(topic, ())) > 1:
            out.append(TEXT('skill.twice', rel=rel, topic=topic, others=", ".join(t for t in topics[topic] if t != rel)))
    return out


def check_index(cwd=None):
    """-> [problem] of what the commit being made in the checkout `cwd` adds or changes, read from its index."""
    changed = [p for p in _changed(cwd) if _is_entry(p) or _is_skill(p)]
    if not changed:
        return []
    tmp = tempfile.mkdtemp(prefix='knowcheck-')
    try:
        rc, out = _git(['checkout-index', '-a', '-f', '--prefix=' + tmp.replace('\\', '/') + '/'], cwd)
        if rc != 0:
            raise RuntimeError(f'git checkout-index failed: {out[-200:]}')
        return check_tree(tmp, changed)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def main(argv=None):
    hook = (argv or sys.argv[1:] or ['pre-commit'])[0]
    try:
        probs = check_index()
    except Exception as e:      # the checker's own fault: let the commit through, say so
        print(TEXT('broken', mark=MARK, e=f'{e!r}'), file=sys.stderr)
        return 0
    if not probs:
        return 0
    print(TEXT('refused', mark=MARK, hook=hook), file=sys.stderr)
    for p in probs:
        print(f'{MARK}: {p}', file=sys.stderr)
    return 1


def where(python=None, src=None):
    """-> (Python, package source folder) a hook file runs with, posix: the daemon's own by default."""
    py = python or sys.executable
    d, b = os.path.split(py)
    if b.lower() == 'pythonw.exe':          # no console: what the hook prints would be lost
        py = os.path.join(d, 'python.exe')
    src = src or os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    return py.replace('\\', '/'), src.replace('\\', '/')


def script(python=None, src=None):
    """The hook file: runs this module with the daemon's Python and package; passes (with a note) when either is
    gone, so a moved install does not stop every knowledge commit."""
    py, src = where(python, src)
    return TEXT('hook-script', py=py, src=src, mark=MARK)


def install(repo, python=None, src=None):
    """Write the hooks into knowledge repository `repo` (shared by its card worktrees). -> True when something was
    written. Idempotent."""
    return write_hooks(repo, HOOKS, script(python, src))


def write_hooks(repo, names, body):
    """Write `body` as the hooks `names` of `repo` (control/spechook.py installs the plan folder's with it) and point
    core.hooksPath at them (over a global hooksPath, as runner.py does). -> True when something was written."""
    gd = os.path.join(repo, '.git')
    if not os.path.isdir(gd):
        return False
    hooks = os.path.join(gd, 'hooks')
    os.makedirs(hooks, exist_ok=True)
    wrote = False
    for h in names:
        p = os.path.join(hooks, h)
        try:
            with open(p, encoding='utf-8') as fh:
                if fh.read() == body:
                    continue
        except OSError:
            pass
        with open(p, 'w', encoding='utf-8', newline='\n') as fh:
            fh.write(body)
        try:
            os.chmod(p, 0o755)
        except OSError:
            pass
        wrote = True
    want = hooks.replace('\\', '/')
    rc, cur = _git(['-C', repo, 'config', '--local', '--get', 'core.hooksPath'])
    if rc != 0 or cur.strip() != want:
        _git(['-C', repo, 'config', '--local', 'core.hooksPath', want])
        wrote = True
    return wrote


if __name__ == '__main__':
    sys.exit(main())
