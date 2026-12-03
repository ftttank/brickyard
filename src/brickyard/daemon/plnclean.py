"""R1169 (R1010 "清"): when an instance ends, remove the planning-with-files pointer files it armed.

Instances started before R1422 ran `pln_pointer_arm.sh <plan>` at start (R1422 dropped that step: the brickyard
hooks use $AB_PLAN_DIR; this stays for those and for any instance that still arms one), which writes, for each id of its
conversation (its session id, plus earlier ids after a resume: <tool home>/scripts/pln_session_chain.py):
  <tool home>/pln_registry/<id>             -> the plan folder's absolute path
  <project>/.planning/_pointers/<id>        -> the plan folder's name
<tool home> is the agent product's own config dir; the core names no product path, so it comes from the runtime
adapter (`Runtime.plan_pointer_home()`); None there = this runtime arms no pointers and nothing is cleared.
Nobody removed them when the instance ended, so they piled up (90+ by 2026-11-18). This is the daemon-side
equivalent of `pln_pointer_clear.sh`, with the same rule made stricter: a file is removed only when its id is one
of the ending instance's ids AND its content names this instance's plan. Anything else (missing file, another plan,
unreadable) is left alone without an error. The one-off cleanup of files that already piled up is not done here.
"""
import os
import re
import subprocess
import sys

_SID = re.compile(r'^[A-Za-z0-9-]+$')


def _norm(p):
    return os.path.normcase(os.path.normpath(os.path.abspath(p.strip().replace('/', os.sep)))) if p else ''


def _read(path):
    try:
        with open(path, encoding='utf-8', errors='replace') as fh:
            return fh.read().strip()
    except OSError:
        return None


def chain(sid, home):
    """Every id of the conversation `sid` belongs to (pln_session_chain.py under the tool home), [sid] when that
    can't be run."""
    script = os.path.join(home, 'scripts', 'pln_session_chain.py')
    if not os.path.isfile(script):
        return [sid]
    try:
        p = subprocess.run([sys.executable, script, sid], capture_output=True, timeout=20,
                           creationflags=0x08000000 if os.name == 'nt' else 0)
    except (OSError, subprocess.SubprocessError):
        return [sid]
    ids = [x.strip() for x in p.stdout.decode('utf-8', errors='replace').splitlines() if x.strip()]
    return ids or [sid]


def instance_ids(rec):
    """The ids the instance is known by: its id (= the --session-id it was started with) and the session id its
    output reported, when different."""
    out = []
    for s in (rec.get('id'), (rec.get('handle') or {}).get('session')):
        if s and _SID.match(str(s)) and s not in out:
            out.append(str(s))
    return out


def clear(rec, plan_dir, home, chain_fn=chain):
    """Remove the ending instance's registry and pointer files that name `plan_dir`. `home` = the tool home
    (see the module doc); falsy -> nothing to do. -> list of removed paths."""
    if not plan_dir or not home:
        return []
    home = os.path.expanduser(home)
    plan = _norm(plan_dir)
    name = os.path.basename(plan.rstrip(os.sep))
    reg_dir = os.path.join(home, 'pln_registry')
    ptr_dir = os.path.join(os.path.dirname(os.path.dirname(plan)), '.planning', '_pointers')
    base = instance_ids(rec)

    def armed(i):
        return os.path.isfile(os.path.join(reg_dir, i)) or os.path.isfile(os.path.join(ptr_dir, i))

    if not any(armed(i) for i in base):
        return []          # never armed (or already cleared): don't spend a chain lookup
    ids = []
    for s in base:
        for i in [s] + list(chain_fn(s, home)):
            if _SID.match(i) and i not in ids:
                ids.append(i)
    removed = []
    for i in ids:
        for path, ok in ((os.path.join(reg_dir, i), lambda c: _norm(c) == plan),
                         (os.path.join(ptr_dir, i), lambda c: c == name)):
            c = _read(path)
            if c is None or not ok(c):
                continue
            try:
                os.remove(path)
                removed.append(path)
            except OSError:
                pass
    return removed
