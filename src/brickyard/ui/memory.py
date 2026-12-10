"""R13384 (R13306-2): one fixed console entry to add, edit and delete every kind of this plan's memory, through one
shared path (R13359: the kinds do not each get their own).

The kinds (KINDS): knowledge entries (no archive layer since R13568), the plan's own skills (rule layer), task_plan.md (goal,
direction, phases), guardrails.json and approval.json. Each is a file or a set of files under a root; adding is
saving a name that does not exist yet, editing is saving over a `base` (the sha256 of the text the box was loaded
with: a file changed meanwhile is refused, not overwritten), deleting needs a reason (R13359: a deletion says why).
Every write goes the same way: write the file, run the reader's own check of that kind (the one the code that reads
it uses: plan lint for knowledge, actionrules for skills, planschema for task_plan.md, guardrails.load_spec,
policy.family_approval) and put the old text back when the change adds a problem; then record a done item from the
user (the change shows on the board, as the Goal box and User preferences box do) and commit the file in the
repository that holds it, citing that item (the plan repo's spechook lets a plan change in only that way).

Not here: the user's config.toml (its own box, userprefs.save_text, one file for every family and not in git) and
the skills built into brickyard (code in the brickyard repo: changed by a card through the merge queue). Which
entries to keep, rewrite or delete is decided elsewhere (R13311-1); this only gives every kind the same way in."""
import hashlib
import os
import re
import shutil

from ..control.common import ControlError, UsageError, paths

_NAME = re.compile(r'^[^\\/:*?"<>|\x00-\x1f]+$')


def _root(fdir):
    from .. import knowledge as kn
    return kn.home(fdir)


def _hd(fdir):
    from .. import knowledge as kn
    return os.path.join(fdir, kn.HOME_DIR)


# kind -> label, what it holds (one line, English: the console is English-only, R435), and whether it is a set of
# entries ('many') or one file; `create`/`delete` say what a one-file kind allows
KINDS = {
    'knowledge': {'label': 'Knowledge entries', 'many': True,
                  'what': 'knowledge/<name>.md: verified findings a new worker is pointed to by title.'},
    'skills': {'label': 'This plan\'s skills (rule layer)', 'many': True,
               'what': 'skills/<jit|principle|playbooks>/<name>/RULE.md: rules for this family only. The skills '
                       'for every plan are brickyard code: change them through a card.'},
    'plan': {'label': 'task_plan.md (goal, direction)', 'many': False, 'create': False, 'delete': False,
             'what': 'The plan: Goal, Direction and the rest; checked against the plan schema on save.'},
    'guardrails': {'label': 'guardrails.json (guardrail metrics)', 'many': False, 'create': True, 'delete': True,
                   'what': 'Daily numbers judged over every family; no file = no guardrails for this family.'},
    'approval': {'label': 'approval.json (approval classes)', 'many': False, 'create': True, 'delete': True,
                 'what': 'Kinds of action that wait for you, added to the policy file\'s list; no file = none '
                         'added.'},
}
SKILL_KINDS = ('jit', 'principle', 'playbooks', 'manual')


def _one_path(fdir, kind):
    from ..daemon.policy import APPROVAL_FILE
    from ..guardrails import spec_path
    if kind == 'plan':
        return paths(fdir)['plan']
    if kind == 'guardrails':
        return spec_path(fdir)
    return os.path.join(_hd(fdir), APPROVAL_FILE)


def _dir(fdir, kind):
    if kind == 'knowledge':
        return os.path.join(_root(fdir), 'knowledge')
    return os.path.join(_root(fdir), 'skills')


def _clean(name):
    name = (name or '').strip().replace('\\', '/')
    parts = name.split('/')
    if not name or any(not p or p in ('.', '..') or p[0] in '._' or not _NAME.match(p) for p in parts):
        raise UsageError(f'{name!r} is not an entry name')
    return parts


def path_of(fdir, kind, name=''):
    """-> the absolute path of `name` of `kind` (one-file kinds ignore `name`); UsageError on a name that would
    leave the kind's folder or is not that kind's shape."""
    if kind not in KINDS:
        raise UsageError(f'unknown memory kind {kind!r} (kinds: {", ".join(KINDS)})')
    if not KINDS[kind]['many']:
        return _one_path(fdir, kind)
    parts = _clean(name)
    if kind == 'skills':
        if len(parts) != 2 or parts[0] not in SKILL_KINDS:
            raise UsageError(f'a skill is named <{"|".join(SKILL_KINDS[:3])}>/<name>, not {name!r}')
        return os.path.join(_dir(fdir, kind), parts[0], parts[1], 'RULE.md')
    if len(parts) != 1:
        raise UsageError(f'{name!r}: an entry name has no folder part')
    n = parts[0] if parts[0].endswith('.md') else parts[0] + '.md'
    return os.path.join(_dir(fdir, kind), n)


def _names(fdir, kind):
    d = _dir(fdir, kind)
    if kind == 'skills':
        out = []
        for k in SKILL_KINDS:
            try:
                topics = sorted(os.listdir(os.path.join(d, k)))
            except OSError:
                continue
            out += [f'{k}/{t}' for t in topics if os.path.isfile(os.path.join(d, k, t, 'RULE.md'))]
        return out
    try:
        return sorted(n[:-3] for n in os.listdir(d)
                      if n.endswith('.md') and n[0] not in '._' and os.path.isfile(os.path.join(d, n)))
    except OSError:
        return []


def listing(fdir):
    """-> [{kind, label, what, many, create, delete, entries: [name], path, exists}] for the drawer's Memory
    section: every kind, also one with no file yet (it can be added). R13724: the section is the drawer's only
    list of this plan's files (the old "This plan" group is gone), so each row also carries `is_dir` for its
    Open folder / Show in folder button (ui.actions.reveal allows these paths), task_plan.md `edit: 'goal'` for
    the one-line Goal box, and the skills row a note when skills sit in the layout before R4844."""
    out = []
    for kind, k in KINDS.items():
        row = {'kind': kind, 'label': k['label'], 'what': k['what'], 'many': k['many']}
        if k['many']:
            d = _dir(fdir, kind)
            row.update(create=True, delete=True, entries=_names(fdir, kind), path=d.replace('\\', '/'),
                       exists=os.path.isdir(d), is_dir=True)
            if kind == 'skills' and _old_layout(d):
                row['what'] += (' Some skills here are in the layout before R4844 (<name>/RULE.md straight in '
                                'skills/): still read, not listed here; move each into jit/, principle/ or '
                                'playbooks/.')
        else:
            p = _one_path(fdir, kind)
            row.update(create=k['create'], delete=k['delete'], entries=[], path=p.replace('\\', '/'),
                       exists=os.path.isfile(p), is_dir=False)
            if kind == 'plan':
                row['edit'] = 'goal'    # R1891: the `## Goal` line, saved by POST /api/goal
        out.append(row)
    return out


def _old_layout(d):
    try:
        return any(os.path.isfile(os.path.join(d, n, 'RULE.md')) for n in os.listdir(d))
    except OSError:
        return False


def paths_listed(fdir):
    """-> the absolute paths of the Memory rows (ui.actions.reveal: the drawer may open these)."""
    return [m['path'] for m in listing(fdir)]


def _read(p):
    try:
        with open(p, encoding='utf-8', newline='') as fh:
            return fh.read()
    except OSError:
        return None


def _base(text):
    return '' if text is None else hashlib.sha256(text.encode('utf-8')).hexdigest()


def read(fdir, kind, name=''):
    """-> {kind, name, path, text, base, exists}: what the editor box loads (base '' = no such file yet)."""
    p = path_of(fdir, kind, name)
    text = _read(p)
    return {'kind': kind, 'name': name or '', 'path': p.replace('\\', '/'), 'text': text or '',
            'base': _base(text), 'exists': text is not None}


def problems(fdir, kind, p):
    """The reader's own check of `kind` as the files are now -> [problem]. The same check the code that reads
    the file uses, so a save the console lets in is one that reader takes."""
    try:
        if kind == 'knowledge':
            from ..plan import knowledge_lint
            d = os.path.dirname(p)
            return knowledge_lint(d)[0] if os.path.isdir(d) else []
        if kind == 'skills':
            from .. import actionrules
            actionrules.rules_of(fdir)
            return []
        if kind == 'plan':
            from ..control.planschema import check, goal_text
            text = _read(p) or ''
            return list(check(text)) + ([] if goal_text(text) else ['task_plan.md: the Goal is empty'])
        if kind == 'guardrails':
            from ..guardrails import load_spec
            load_spec(fdir)
            return []
        from ..daemon.policy import family_approval
        family_approval(os.path.dirname(p))
        return []
    except Exception as e:      # a reader that raises on the file: that is the problem
        return [f'{os.path.basename(p)}: {e}']


def _put(p, text):
    """Write `text` to `p` (None = remove it, and a skill's folder when that leaves it empty)."""
    if text is None:
        if os.path.isfile(p):
            os.remove(p)
        d = os.path.dirname(p)
        if os.path.basename(p) == 'RULE.md' and os.path.isdir(d) and not os.listdir(d):
            shutil.rmtree(d, ignore_errors=True)
        return
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p, 'w', encoding='utf-8', newline='') as fh:
        fh.write(text)


def _repo(fdir, p):
    """The git repository that holds `p`: the knowledge repository for a file under it, else the plan folder."""
    from .. import knowledge as kn
    kr = kn.knowledge_repo(fdir)
    if kr and os.path.normcase(os.path.abspath(p)).startswith(os.path.normcase(os.path.abspath(kr)) + os.sep):
        return kr
    return fdir


def change(fdir, op, kind, name='', text=None, base='', reason='', record=None):
    """R13384: the one way the console adds, edits and deletes memory. `op` save (add when there is no such file,
    `base` then ''; else edit over `base`) or delete (`reason` required, `base` the text it was shown).
    `record(title, body, result)` -> item id: records the change as a done item from the user before the commit
    cites it. -> {kind, name, path, op, changed, id, commit, base, text}."""
    if op not in ('save', 'delete'):
        raise UsageError('op is save or delete')
    k = KINDS.get(kind)
    p = path_of(fdir, kind, name)
    old = _read(p)
    if (base or '') != _base(old):
        raise LookupError(f'{os.path.basename(p)} changed since the box was loaded (or already exists); reload '
                          'and edit again')
    if op == 'delete':
        if old is None:
            raise UsageError(f'{p} does not exist')
        if not k['many'] and not k['delete']:
            raise UsageError(f'{k["label"]} cannot be deleted here')
        if not (reason or '').strip():
            raise UsageError('say why it is deleted (the reason is kept with the change)')
        new = None
    else:
        if not isinstance(text, str):
            raise UsageError('text must be a string')
        new = text.replace('\r\n', '\n')
        if not new.strip():
            raise UsageError('the text is empty: delete it instead')
        if old is None and not k['many'] and not k['create']:
            raise UsageError(f'{p} does not exist and cannot be created here')
        if new == old:
            return {'kind': kind, 'name': name, 'path': p.replace('\\', '/'), 'op': op, 'changed': False,
                    'id': None, 'commit': None, 'base': _base(old), 'text': old}
    before = set(problems(fdir, kind, p))
    _put(p, new)
    added = [x for x in problems(fdir, kind, p) if x not in before]
    if added:
        _put(p, old)
        raise UsageError('not saved: ' + '; '.join(added[:5]))
    what = 'deleted' if new is None else 'added' if old is None else 'edited'
    rel_name = name or os.path.basename(p)
    title = f'Memory {what} in the console: {k["label"]}' + (f' {rel_name}' if k['many'] else '')
    body = f'{p}\n\n' + (f'Why: {reason.strip()}' if (reason or '').strip() else 'No reason given.')
    iid = record(title, body, f'{k["label"]}: {rel_name} {what}.') if record else None
    repo = _repo(fdir, p)
    try:
        sha = _commit(repo, p, f'{iid or "console"}: console: user {what} '
                               f'{os.path.relpath(p, repo).replace(os.sep, "/")}')
    except Exception as e:
        _put(p, old)
        raise ControlError(f'not saved: the commit was refused ({e}); the file is as it was') from None
    cur = _read(p)
    return {'kind': kind, 'name': name, 'path': p.replace('\\', '/'), 'op': op, 'changed': True, 'id': iid,
            'commit': sha, 'base': _base(cur), 'text': cur or ''}


def _commit(repo, p, msg):
    """Commit `p` alone in `repo` (its own lock for the knowledge repository) -> sha, or None when `repo` is not
    a git checkout (the file change stands, as the Goal box does)."""
    from .. import knowledge as kn
    from ..daemon.power import _git
    try:
        _git(repo, 'rev-parse', '--is-inside-work-tree')
    except Exception:
        return None
    rel = os.path.relpath(p, repo).replace(os.sep, '/')
    with kn.commit_lock(repo):
        _git(repo, 'add', '-A', '--', rel)
        if not _git(repo, 'status', '--porcelain', '--', rel).strip():
            return None
        try:
            _git(repo, 'commit', '-q', '-m', msg, '--', rel)
        except Exception:
            _git(repo, 'reset', '-q', '--', rel)
            raise
        return _git(repo, 'rev-parse', 'HEAD').strip()
