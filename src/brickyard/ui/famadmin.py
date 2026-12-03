"""Add / rename / remove a plan family from the console's family picker (board R563).

  add(home, name, goal)     `ab plan init <parent of home>/<name> --goal ...` (planinit.setup): a new board family
                            next to the console's home family, in manual mode (workload paused, no daemon); the
                            console's Start button starts its daemon.
  rename(fams, name, new)   move `<parent>/<name>` to `<parent>/<new>` (its `<name>--<workload>` plan dirs too) and
                            rename the workload row named after the family in task_plan.md, because the daemon finds
                            that workload's plan dir by `workload == family name` (daemon.core.plan_dir_for).
  remove(fams, name)        move the family dir (and its `<name>--*` plan dirs) into `<parent>/_trash/<name>-<stamp>/`.
                            Nothing is deleted: moving it back restores the family. `_trash` carries no `_board`, so
                            no listing picks it up. R7685: what it left outside its folder goes too (_clean_outside):
                            its policy.json section (kept as `policy-section.json` in the trash folder), its
                            instances' clean, merged git worktrees, its watchdog scheduled task. A rename moves the
                            policy.json section to the new name.

rename / remove refuse (Conflict, HTTP 409) unless the family is at rest:
- not the console's home family (the console and its `--family-dir` run from that folder),
- not a folder listed by path in config.toml `family_roots` (the config would point at nothing),
- no daemon holds `_runtime/run.lock`, no recorded daemon / console process is alive, and the daemon was either
  never started or stopped with Terminate (shutdown marker: Terminate also removes the watchdog task, which would
  otherwise start a daemon on the old path again),
- rename only: no open item is addressed to the workload that gets the new name (board items keep the old `to`).
After a rename the stale `_runtime/daemon.json` / `console.json` (their argv carries the old path) are dropped, so
Start begins from the canonical argv.
"""
import os
import re
import time

from ..board import Board, Conflict
from ..control.common import ControlError, UsageError, atomic_write, paths
from ..control.spec import _HEAD, _SEP, _cells, _name

REF = 'R563'    # cited by the task_plan.md commit of a rename (spechook; a refusal there is only noted)
TRASH = '_trash'
_NAME = re.compile(r'[^\W_][\w.-]{0,63}')
_RESERVED = {'con', 'prn', 'aux', 'nul'} | {f'com{i}' for i in range(1, 10)} | {f'lpt{i}' for i in range(1, 10)}
CLOSED = ('done', 'cancelled')


def check_name(name):
    """-> the stripped name, or UsageError. A family name is a folder name and a workload name: letters, digits,
    `.`, `-`, `_` (any script), starting with a letter or digit, no `--` (that marks a workload plan dir)."""
    name = (name or '').strip()
    if not name:
        raise UsageError('a family name is required')
    if not _NAME.fullmatch(name) or '--' in name or name.endswith('.') or name.lower() in _RESERVED:
        raise UsageError(f'bad family name {name!r}: use letters, digits, ".", "-", "_" (max 64, starting with a '
                         'letter or digit, no "--")')
    return name


def _find(fams, name):
    for n, d in fams.listing():
        if n == name:
            return d
    raise ControlError(f'no board family {name!r}')


def _taken(fams, parent, name):
    low = name.lower()
    if any(n.lower() == low for n, _ in fams.listing()):
        return True
    try:
        return any(n.lower() == low for n in os.listdir(parent))
    except OSError:
        return False


def _at_rest(fams, name, d, verb):
    """Raise Conflict unless family `name` at `d` can be moved (see the module docstring)."""
    from ..daemon import console, power, selfrestart, watchdog
    from .server import registered_roots
    if os.path.normcase(d) == os.path.normcase(fams.home.fdir):
        raise Conflict(f'cannot {verb} {name}: this console runs from it (its home family)')
    if os.path.normcase(d) in {os.path.normcase(r) for r in registered_roots()}:
        raise Conflict(f'cannot {verb} {name}: config.toml family_roots lists its folder; change that entry by hand')
    drec = selfrestart.read_record(d)
    if watchdog.lock_held(d) or (drec and console.is_running(drec)):
        raise Conflict(f'cannot {verb} {name}: its daemon is running; switch to it and press Terminate first')
    if drec and not power.is_shutdown(d):
        raise Conflict(f'cannot {verb} {name}: its daemon is not terminated (the watchdog would start it again); '
                       'switch to it and press Terminate first')
    crec = console.read_record(d)
    if crec and console.is_running(crec):
        raise Conflict(f'cannot {verb} {name}: a console (pid {crec.get("pid")}) runs from it; stop that console first')


def _sub_plans(parent, name):
    """`<name>--<workload>` plan dirs next to the family. -> [dir name]"""
    try:
        return sorted(n for n in os.listdir(parent)
                      if n.startswith(name + '--') and os.path.isdir(os.path.join(parent, n)))
    except OSError:
        return []


def _move(src, dst):
    try:
        os.rename(src, dst)
    except OSError as e:
        raise Conflict(f'could not move {src}: {e} (a program still has files open there?)') from None


def rename_workload_row(text, old, new):
    """Rename the Workloads row named `old` to `new`. -> (new text, changed 0/1)."""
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
    seen_head = False
    for i in range(start + 1, len(lines)):
        s = lines[i].strip()
        if s.startswith('#'):
            break
        if not s.startswith('|'):
            if seen_head:
                break
            continue
        if not seen_head:
            seen_head = True          # the header row
            continue
        if _SEP.match(s):
            continue
        cells = _cells(lines[i])
        if cells and _name(cells[0]) == old:
            cells[0] = cells[0].replace(old, new)
            end = lines[i][len(lines[i].rstrip('\r\n')):]
            lines[i] = '| ' + ' | '.join(c.replace('|', '\\|') for c in cells) + ' |' + end
            return ''.join(lines), 1
    return text, 0


def _forget(fams, d):
    key = os.path.normcase(d)
    with fams.lock:
        fams.apps.pop(key, None)
        fams.counts.pop(key, None)


# ---------------------------------------------------------------------------------------------- the three actions
def add(fams, name, goal=''):
    from .. import planinit
    name = check_name(name)
    parent = os.path.dirname(fams.home.fdir.rstrip('\\/'))
    if _taken(fams, parent, name):
        raise Conflict(f'{name} exists already (a family of that name, or a folder in {parent})')
    d = os.path.join(parent, name)
    notes = []
    planinit.setup(d, 'init', goal=(goal or '').strip() or None, say=notes.append)
    return {'name': name, 'dir': d, 'notes': notes,
            'message': f'Created {name} (paused, no daemon yet: press Start in its Daemon card to run it)'}


def rename(fams, name, new):
    new = check_name(new)
    d = _find(fams, name)
    parent = os.path.dirname(d.rstrip('\\/'))
    if new == name:
        raise UsageError('the new name is the same as the old one')
    _at_rest(fams, name, d, 'rename')
    if new.lower() != name.lower() and _taken(fams, parent, new):
        raise Conflict(f'{new} exists already (a family of that name, or a folder in {parent})')
    plan = paths(d)['plan']
    text = None
    if os.path.isfile(plan):
        with open(plan, encoding='utf-8', newline='') as fh:
            text = fh.read()
    new_text, changed = rename_workload_row(text, name, new) if text is not None else (None, 0)
    if changed:
        items = Board(paths(d)['board']).fold()
        n = sum(1 for it in items.values() if it.get('to') == name and it.get('state') not in CLOSED)
        if n:
            raise Conflict(f'cannot rename {name}: {n} open task(s) are addressed to its workload `{name}`, which '
                           'is renamed with the family; finish or cancel them first')
    subs = _sub_plans(parent, name)
    for s in subs:
        if os.path.exists(os.path.join(parent, new + s[len(name):])):
            raise Conflict(f'{new + s[len(name):]} exists already in {parent}')
    nd = os.path.join(parent, new)
    _move(d, nd)
    notes = []
    for s in subs:
        try:
            os.rename(os.path.join(parent, s), os.path.join(parent, new + s[len(name):]))
        except OSError as e:
            notes.append(f'plan dir {s} not renamed ({e}); rename it by hand')
    for f in ('daemon.json', 'console.json'):
        try:
            os.remove(os.path.join(nd, '_runtime', f))
        except OSError:
            pass
    try:
        from ..daemon import policy
        if policy.rename_family_section(name, new):
            notes.append(f'policy.json section families.{name} renamed to families.{new}')
    except (OSError, UsageError) as e:
        notes.append(f'policy.json section families.{name} not renamed ({e}); rename it by hand')
    if changed:
        from ..daemon import power
        atomic_write(paths(nd)['plan'], new_text)
        ok, _sha, err = power._commit_plan(nd, f'{REF}: family renamed {name} -> {new} - workload row renamed too')
        notes.append(f'workload `{name}` renamed to `{new}` in task_plan.md' + ('' if ok else f' (not committed: {err})'))
    _forget(fams, d)
    return {'name': new, 'dir': nd, 'notes': notes,
            'message': f'Renamed {name} to {new}' + (': ' + '; '.join(notes) if notes else '')}


def remove(fams, name, now=None):
    d = _find(fams, name)
    parent = os.path.dirname(d.rstrip('\\/'))
    _at_rest(fams, name, d, 'delete')
    stamp = time.strftime('%Y%m%d-%H%M%S', time.localtime(now if now is not None else time.time()))
    trash = os.path.join(parent, TRASH, f'{name}-{stamp}')
    n = 1
    while os.path.exists(trash):
        n += 1
        trash = os.path.join(parent, TRASH, f'{name}-{stamp}-{n}')
    os.makedirs(trash)
    subs = _sub_plans(parent, name)
    try:
        _move(d, os.path.join(trash, name))
    except Conflict:
        try:
            os.rmdir(trash)
        except OSError:
            pass
        raise
    notes = []
    for s in subs:
        try:
            os.rename(os.path.join(parent, s), os.path.join(trash, s))
        except OSError as e:
            notes.append(f'plan dir {s} not moved ({e})')
    notes += _clean_outside(name, d, os.path.join(trash, name), trash)
    _forget(fams, d)
    return {'name': name, 'trash': trash, 'notes': notes,
            'message': f'Deleted {name}: moved to {trash} (move it back to restore)'
                       + (': ' + '; '.join(notes) if notes else '')}


def _instance_records(moved):
    """The instance records of a family (registry + its compacted history), from its moved folder."""
    from ..control.common import read_json, read_jsonl
    rt = os.path.join(moved, '_runtime')
    data = read_json(os.path.join(rt, 'instances.json'), None)
    recs = list((data.get('instances') or {}).values()) if isinstance(data, dict) else []
    try:
        recs += [r for r in read_jsonl(os.path.join(rt, 'instances_history.jsonl')) if isinstance(r, dict)]
    except OSError:
        pass
    return [r for r in recs if isinstance(r, dict)]


def _clean_outside(name, d, moved, trash):
    """R7685: what a family leaves outside its folder, cleaned when it is deleted. -> [note]
    - its `families.<name>` section of the policy file: dropped, and kept as `<trash>/policy-section.json`
      (to restore: move the folder back and put that object back under `families`);
    - its instances' git worktrees that the daemon had not released: removed when clean and merged (the same rule
      as at an instance's end, worktrees.release); one with work not in its base is kept and named;
    - its watchdog scheduled task (Terminate removes it, but a failed removal there is only noted)."""
    import json
    from ..daemon import policy, watchdog, worktrees
    notes = []
    sec = None
    try:
        sec = policy.pop_family_section(name)
    except (OSError, UsageError) as e:
        notes.append(f'policy.json section families.{name} not removed ({e})')
    if sec:
        atomic_write(os.path.join(trash, 'policy-section.json'), json.dumps({name: sec}, indent=2, ensure_ascii=False))
        notes.append(f'removed families.{name} from policy.json (kept in policy-section.json in the trash folder)')
    seen = set()
    for rec in _instance_records(moved):
        wt = rec.get('worktree')
        if not isinstance(wt, dict) or not wt.get('path') or not wt.get('repo') or rec.get('worktree_released'):
            continue
        key = os.path.normcase(os.path.normpath(wt['path']))
        if key in seen or not os.path.isdir(wt['path']):
            continue
        seen.add(key)
        removed, msg = worktrees.release(wt)
        if removed:
            notes.append(msg)
        else:
            notes.append(msg + f' (left in place; remove it by hand: git -C {wt["repo"]} worktree remove '
                               f'{wt["path"]})')
    try:
        ok, msg = watchdog.remove_task(d)
        if not ok:
            notes.append(f'watchdog task not removed: {msg}')
        elif 'removed' in msg:
            notes.append(msg)
    except Exception as e:   # noqa: BLE001 - a scheduler error must not undo a done delete
        notes.append(f'watchdog task not removed: {e!r}')
    return notes


def run(fams, op, name, new=None, goal=None, now=None):
    """POST /api/family {op: add|rename|remove, name, new?, goal?}."""
    if op == 'add':
        return add(fams, name, goal)
    if op == 'rename':
        return rename(fams, name or '', new)
    if op == 'remove':
        return remove(fams, name or '', now)
    raise UsageError('op must be add, rename or remove')
