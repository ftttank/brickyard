"""Family power control (board R2267, plan A from R2286): pause / terminate / start.

Three user-driven controls over a whole plan family, by a marker file — never Windows scheduled tasks:

  pause(fdir, ref)   set every workload's `Desired` to `paused` in task_plan.md and commit (`ref`, the
                     item it came from, goes in the message). The daemon keeps ticking cheaply and
                     the watchdog keeps it alive; reconcile's pause proposals then stop the running instances.
                     Cheapest and reversible. -> {ok, message, changed}.

  terminate(fdir)    write the shutdown marker `_runtime/shutdown.json` ({by, ts, reason}) first, then stop the
                     recorded daemon process (watchdog._kill: pid + creation time must match, whole tree). The
                     console is left running — the user still needs the Start button. The console's Terminate
                     (watchdog_task=True, board R36) also removes the family's watchdog scheduled task; Start
                     re-registers it. -> {ok, message, watchdog_task}.

  start(fdir, ref)   remove the shutdown marker if present, then start the daemon (watchdog.ensure; a family that
                     never ticked and never ran a console board starts too, when the caller passes `first_argv`,
                     see R2286). If any workload is paused, set its `Desired` back to `running` and commit
                     (`resume=False` leaves them paused). -> {ok, message, started, running, resumed,
                     cleared_shutdown, watchdog_task}.

The shutdown marker is the core of plan A: watchdog.ensure/run see it and refuse to start the daemon and post
no restart notice/toast, so a reboot or the 5-minute watchdog never revives a terminated family until Start
removes the marker. The marker lives on disk, so it survives reboots.
"""
import json
import os
import re
import subprocess

from ..control.common import atomic_write, iso, now as _now, paths, read_json
from ..winproc import quiet_kw
from . import selfrestart, watchdog
from .registry import runtime_dir
from ..control.spec import _HEAD, _PAUSED, _SEP, _SYN, _cells, _name

MARKER = 'shutdown.json'


# ------------------------------------------------------------------ shutdown marker
def marker_path(fdir):
    return os.path.join(runtime_dir(fdir), MARKER)


def is_shutdown(fdir):
    """-> True when the family is intentionally stopped (the watchdog must not revive the daemon)."""
    return os.path.exists(marker_path(fdir))


def read_shutdown(fdir):
    rec = read_json(marker_path(fdir), None)
    return rec if isinstance(rec, dict) else None


def write_shutdown(fdir, by='user', reason='', now=None):
    t = _now() if now is None else now
    os.makedirs(runtime_dir(fdir), exist_ok=True)
    atomic_write(marker_path(fdir),
                 json.dumps({'by': by, 't': t, 'ts': iso(t), 'reason': reason}, ensure_ascii=False, indent=1) + '\n')


def clear_shutdown(fdir):
    """Remove the marker. -> True when a marker was there and is gone now."""
    try:
        os.remove(marker_path(fdir))
        return True
    except OSError:
        return False


# ------------------------------------------------------------------ task_plan.md Desired column
def _desired_col(header_line):
    """Index of the `Desired` column in a Workloads header row, or None."""
    for idx, h in enumerate(_cells(re.sub(r'\([^)]*\)', '', header_line))):
        words = re.sub(r'[^a-z]', ' ', h.lower()).split()
        if words and _SYN.get(words[0], words[0]) == 'desired':
            return idx
    return None


def _rewrite_desired(text, target, only_paused):
    """Set the `Desired` cell of each Workloads data row to `target`. `only_paused` True: touch only rows that
    are currently paused (resume); False: touch only rows not already paused (pause). -> (new_text, changed)."""
    lines = text.splitlines(keepends=True)
    fence = False
    start = None
    for i, raw in enumerate(lines):
        s = raw.strip()
        if s.startswith('```'):
            fence = not fence
        if not fence and _HEAD.match(s):
            start = i
            break
    if start is None:
        return text, 0
    tbl = []
    for i in range(start + 1, len(lines)):
        s = lines[i].strip()
        if s.startswith('#'):
            break
        if s.startswith('|'):
            tbl.append(i)
        elif tbl:
            break
    if not tbl:
        return text, 0
    col = _desired_col(lines[tbl[0]])
    if col is None:
        return text, 0
    changed = 0
    for i in tbl[1:]:
        if _SEP.match(lines[i].strip()):
            continue
        cells = _cells(lines[i])
        if col >= len(cells):
            continue
        cur = _name(cells[col]).lower()
        paused = cur in _PAUSED or cur == '0'
        if only_paused != paused:        # resume wants paused rows; pause wants running rows
            continue
        if cur == target:
            continue
        cells[col] = target
        nl = '\n' if lines[i].endswith('\n') else ''
        lines[i] = '| ' + ' | '.join(c.replace('|', '\\|') for c in cells) + ' |' + nl
        changed += 1
    return ''.join(lines), changed


def _drop_manual_note(text):
    """R3319: remove planinit.manual_note() from the Notes of each Workloads row whose Desired is not paused —
    such a row is the daemon's now, so "manual mode … no daemon" is false. Paused rows keep it.
    -> (new_text, changed)."""
    from ..planinit import manual_note
    note = manual_note()
    if note not in text:
        return text, 0
    lines = text.splitlines(keepends=True)
    fence, start = False, None
    for i, raw in enumerate(lines):
        s = raw.strip()
        if s.startswith('```'):
            fence = not fence
        if not fence and _HEAD.match(s):
            start = i
            break
    if start is None:
        return text, 0
    tbl = []
    for i in range(start + 1, len(lines)):
        s = lines[i].strip()
        if s.startswith('#'):
            break
        if s.startswith('|'):
            tbl.append(i)
        elif tbl:
            break
    if not tbl:
        return text, 0
    col = _desired_col(lines[tbl[0]])
    if col is None:
        return text, 0
    changed = 0
    for i in tbl[1:]:
        if note not in lines[i] or _SEP.match(lines[i].strip()):
            continue
        cells = _cells(lines[i])
        if col >= len(cells):
            continue
        cur = _name(cells[col]).lower()
        if cur in _PAUSED or cur == '0':
            continue
        cells = [re.sub(r'\s*;?\s*$', '', re.sub(r'^\s*;?\s*', '', c.replace(note, '')))
                 if note in c else c for c in cells]
        nl = '\n' if lines[i].endswith('\n') else ''
        lines[i] = '| ' + ' | '.join(c.replace('|', '\\|') for c in cells) + ' |' + nl
        changed += 1
    return ''.join(lines), changed


def retire_manual_note(fdir, ref=None):
    """R3319: drop the stale manual-mode note from running workloads and commit task_plan.md. A commit the
    repo refuses (spechook) puts the file back as it was, so no uncommitted spec edit is left behind.
    -> {ok, changed, message}."""
    fdir = os.path.abspath(fdir)
    plan = paths(fdir)['plan']
    if not os.path.isfile(plan):
        return {'ok': True, 'changed': 0, 'message': 'no task_plan.md'}
    with open(plan, encoding='utf-8', newline='') as fh:
        text = fh.read()
    new, changed = _drop_manual_note(text)
    if not changed:
        return {'ok': True, 'changed': 0, 'message': 'no manual-mode note on a running workload'}
    atomic_write(plan, new)
    msg = f'{ref}: ' if ref else ''
    ok, sha, err = _commit_plan(fdir, f'{msg}drop the manual-mode note from {changed} running workload(s)', text)
    if not ok:
        atomic_write(plan, text)
        return {'ok': False, 'changed': 0, 'message': f'manual-mode note kept, commit not made ({err})'}
    return {'ok': True, 'changed': changed, 'message': f'dropped the manual-mode note from {changed} running '
                                                       f'workload(s); committed {sha[:10]}'}


# ------------------------------------------------------------------ git
def _git(repo, *args):
    p = subprocess.run(['git', '-C', repo, *args], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                       stderr=subprocess.PIPE, text=True, encoding='utf-8', errors='replace', timeout=60, **quiet_kw())
    if p.returncode != 0:
        raise RuntimeError(f'git {" ".join(args[:2])}: {(p.stderr or p.stdout).strip()[:200]}')
    return p.stdout


def _only_ours(fdir, before):
    """True when `before`, task_plan.md as it was just before the program's own edit, holds no uncommitted change to a
    section only the user decides on: what is committed there is then the program's edit alone."""
    from ..control import spechook
    try:
        head = _git(fdir, 'show', 'HEAD:./task_plan.md')
    except Exception:
        return False
    return not spechook.changed_sections(head, before) & set(spechook.USER_KEYS)


def _commit_plan(fdir, message, before):
    """Commit task_plan.md with `message`. -> (ok, sha_or_None, error_or_None). A non-repo / hook refusal is
    returned, not raised: the on-disk edit already took effect (reconcile reads the file, not git). R17650: the
    program's own edit (`before`: the text it edited) is not held to the spechook, which asks for a card of this
    family's board and for a running board service; with someone's uncommitted spec edit in the file it is."""
    skip = ['--no-verify'] if _only_ours(fdir, before) else []
    plan = paths(fdir)['plan']
    try:
        _git(fdir, 'add', '--', plan)
        _git(fdir, 'commit', '-q', *skip, '-m', message, '--', plan)
        return True, _git(fdir, 'rev-parse', 'HEAD').strip(), None
    except Exception as e:
        return False, None, str(e)


def _edit_desired(fdir, target, only_paused, ref, verb):
    """Shared body of pause / resume. -> {ok, changed, message}."""
    plan = paths(fdir)['plan']
    if not os.path.isfile(plan):
        return {'ok': False, 'changed': 0, 'message': f'no task_plan.md at {plan}'}
    with open(plan, encoding='utf-8') as fh:
        text = fh.read()
    new, changed = _rewrite_desired(text, target, only_paused)
    if changed == 0:
        return {'ok': True, 'changed': 0, 'message': f'no workload to {verb} (Desired already as wanted)'}
    atomic_write(plan, new)
    msg = f'{ref}: ' if ref else ''
    ok, sha, err = _commit_plan(fdir, f'{msg}{verb} family - set {changed} workload(s) Desired={target}', text)
    tail = f'committed {sha[:10]}' if ok else f'commit not made ({err})'
    return {'ok': True, 'changed': changed, 'message': f'{changed} workload(s) set to {target}; {tail}'}


# ------------------------------------------------------------------ the three controls
def pause(fdir, ref=None, reason=''):
    """Set every workload's Desired to paused and commit (cite the user-decided item in `ref`)."""
    fdir = os.path.abspath(fdir)
    return _edit_desired(fdir, 'paused', only_paused=False, ref=ref, verb='pause')


def terminate(fdir, reason='user terminated the family', kill=watchdog._kill, watchdog_task=False, remove_task=None):
    """Write the shutdown marker (so a racing watchdog will not restart it), then stop the daemon process.
    `watchdog_task` True (the console's Terminate, board R36): also take the family off this machine's watchdog
    list (R14498: the machine's task goes when nothing is left on it), so nothing of the family stays on a schedule;
    Start re-registers it. A failed removal is only noted (the
    marker still keeps the daemon down). `remove_task` defaults to `watchdog.remove_task` at call time (tests stub it)."""
    fdir = os.path.abspath(fdir)
    write_shutdown(fdir, by='user', reason=reason)
    rec = selfrestart.read_record(fdir)
    if rec is None:
        ok, msg = True, 'shutdown marker written; no daemon was recorded'
    elif kill(rec):
        ok, msg = True, f'daemon pid {rec["pid"]} stopped; shutdown marker written'
    else:
        ok, msg = False, f'shutdown marker written, but daemon pid {rec["pid"]} could not be stopped'
    from . import ownerexec       # R14811: the owner's machine stopped: its executor stops too
    had = ownerexec.read_record(fdir)
    xok, xmsg = ownerexec.stop(fdir, kill=kill)
    if had or not xok:
        ok, msg = ok and xok, f'{msg}; {xmsg}'
    task_ok = None
    if watchdog_task:
        try:
            task_ok, tmsg = (remove_task or watchdog.remove_task)(fdir)
        except Exception as e:
            task_ok, tmsg = False, f'watchdog task removal failed: {e!r}'
        msg += '; ' + (tmsg if task_ok else f'watchdog task NOT removed: {tmsg}')
    return {'ok': ok, 'message': msg, 'watchdog_task': task_ok}


def start(fdir, ref=None, first_argv=None, console_argv=None, ensure=None, watchdog_task=False, ensure_task=None,
          resume=True):
    """Remove the shutdown marker, un-pause the workloads, and start the daemon. `first_argv` lets a family that
    never recorded a daemon.json start from zero (R2286; the console passes it so Start always spawns, R2701).
    `watchdog_task` True (the console's Start, board R10): also put the family on this machine's watchdog list and
    register the machine's watchdog task when it is missing (R14498), so Start alone keeps the daemon, console,
    board service and owner executor up across reboots and crashes.
    `resume` False: only bring the daemon up; paused workloads stay paused (a client that needs a daemon to act on
    a stop, not a resumed family).
    `ensure` / `ensure_task` are resolved at call time (default `watchdog.ensure` / `watchdog.ensure_task`) so a
    test can inject non-spawning, non-installing stubs.
    Reply: `started` = a daemon was spawned; `running` = a daemon runs afterwards (spawned or already up);
    `resumed` = paused workloads were set to running; `cleared_shutdown` = the shutdown marker was removed."""
    fdir = os.path.abspath(fdir)
    ensure = ensure or watchdog.ensure
    notes = []
    cleared = clear_shutdown(fdir)
    if cleared:
        notes.append('removed the shutdown marker')
    elif is_shutdown(fdir):
        notes.append('could not remove the shutdown marker')
    res = (_edit_desired(fdir, 'running', only_paused=True, ref=ref, verb='resume') if resume
           else {'ok': True, 'changed': 0, 'message': ''})
    if res['changed']:
        notes.append(res['message'])
    from . import ownerexec          # R14498: Start = a given-up owner executor is started again
    ownerexec.reset_gate(fdir)
    note = retire_manual_note(fdir, ref=ref)          # R3319: the family is the daemon's now
    if note['changed'] or not note['ok']:
        notes.append(note['message'])
    out = ensure(fdir, first_argv=first_argv, console_argv=console_argv, with_console=False)
    drec = [r for r in out if r['proc'] == 'daemon']
    started = bool(drec and drec[0].get('action') == 'start' and drec[0].get('ok'))
    # with the marker still there, ensure answers ok without starting anything ("stopped by the user")
    running = bool(drec and drec[0].get('ok')) and not is_shutdown(fdir)
    ok = all(r['ok'] for r in out)
    notes.append('; '.join(f'{r["proc"]}: {r["message"]}' for r in out))
    task_ok = None
    if watchdog_task:
        try:
            task_ok, tmsg = (ensure_task or watchdog.ensure_task)(fdir)
        except Exception as e:          # a failed install must not undo a started daemon
            task_ok, tmsg = False, f'watchdog task check failed: {e!r}'
        notes.append(tmsg if task_ok else f'watchdog task NOT installed: {tmsg}')
    return {'ok': ok, 'message': '; '.join(n for n in notes if n), 'started': started, 'running': running,
            'resumed': bool(res['changed']), 'cleared_shutdown': cleared, 'watchdog_task': task_ok}
