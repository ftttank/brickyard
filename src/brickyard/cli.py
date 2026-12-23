"""`ab`: the agent-side protocol. Any agent that can run a command can use it.

`ab proc add|rm|list` registers background processes the calling instance started
(`<family>/_status/<workload>/<instance>.procs.json`, see brickyard/procs.py).

R14784: on the owner's machine every board read and write goes through the board service (boardclient.SvcBoard,
the owner token); `ab` opens no board file itself except `init` and `compact`. On a member's machine (AB_REMOTE)
remote.py answers instead.

Exit codes: 0 ok, 2 usage / identity missing, 3 conflict (CAS lost), 4 not found / not allowed, 5 the board service
(or a member's host) cannot be reached.
"""
import argparse
import hashlib
import json
import os
import re
import sys

from . import gittrack, identity, promptscope
from .boardclient import open_board
from .board_overlap import overlap_hint, parse_touches
from .board import (DEFAULT_LEASE_S, HUMAN, KINDS, OLD_KINDS, Board, BoardError, answer_left_in_note, delete_words, knowledge_missing, late_user_notes,
                    bundled_options, claim_questions, full_answer, parse_option,
                    conclusion_problem, family_board, records_in_answer, split_family_id,
                    fields_text,
                    is_discuss, waiting_on)
from .board_waits import _holds_card
from .plans import plan_id
from .prompttext import texts
from .thread_context import (acceptance_problem, checked_frame, checklist_missing, early_todos, files_missing,
                             plan_frame, too_many_todos)

TEXT = texts(__file__)


def _nearest_note(plan_dir, it, result):
    """R6636: the closest existing entries for the item and its result, after the knowledge refusal ('' on error)."""
    try:
        from .knowhints import nearest_text
        t = nearest_text(plan_dir, it, result)
        return '\n' + t if t else ''
    except Exception:
        return ''


def _dur(s):
    s = str(s).strip().lower()
    mult = {'s': 1, 'm': 60, 'h': 3600, 'd': 86400}
    if s and s[-1] in mult:
        return int(float(s[:-1]) * mult[s[-1]])
    return int(s)


def _duration(s):
    """A duration option (`compact --after`, `wait --deadline`, ...) -> seconds; a bad one is a BoardError
    (exit 4), not a traceback."""
    try:
        return _dur(s)
    except ValueError:
        raise BoardError(TEXT('bad-duration', given=f'{s!r}')) from None


def _subcommand_at(argv):
    """Index of the subcommand after the global options (--board/--as/--instance take a value), or None."""
    i = 0
    while i < len(argv):
        x = argv[i]
        if x in ('--board', '--as', '--instance'):
            i += 2
        elif x.startswith('-'):
            i += 1
        else:
            return i
    return None


def _field_args(s):
    """R9109-2: the result as one JSON file of fields (--fields-file, result_schema.json). R9299: the old form,
    one option per field (--result, --conclusion, --basis, ...), is gone: no done / wait event handed in that way
    came after the fields file went live (R9789 counted 75)."""
    s.add_argument('--fields-file', metavar='PATH', help=TEXT('help.fields-file'))


def _field_refusal(b, cmd, field, why):
    """R6802: one field of the result is refused: say why, then what the brief says about that field and no
    other (the start skill `start-fields`, actionrules.field_text). `field`: a key of result_schema.json."""
    from . import actionrules
    from .knowledge import write_pointer
    plan = os.path.dirname(os.path.abspath(b.root))
    values = {'ab': 'ab'}
    if field == 'knowledge':
        values['knowledge-pointer'] = write_pointer(plan, os.environ.get('AB_PLAN_LINT') or None)
    return BoardError(TEXT('refused.field', cmd=cmd, why=why, field=actionrules.field_text(field, values)))


def _read_fields_file(b, a):
    """R9109-2: --fields-file -> a.fields (in result_schema order), a.conclusion, a.has_checklist and the
    explain text, after result_schema.validate; a refusal names the first wrong JSON path and prints what the
    brief says of that field."""
    from . import causegate, result_schema
    from .board_text import norm_fields
    if not a.fields_file:      # checked here, not by argparse: an old --result is then named as unknown first
        raise BoardError(TEXT('fields.required', cmd=a.cmd))
    try:
        data = result_schema.read(a.fields_file)
    except ValueError as e:
        raise BoardError(TEXT('fields.unreadable', cmd=a.cmd, why=e)) from None
    bad = result_schema.validate(data)
    if bad:
        path, why = bad[0]
        top = re.match(r'[a-z]+', path)
        more = TEXT('fields.more', n=len(bad) - 1, paths=', '.join(p for p, _ in bad[1:6])) if len(bad) > 1 else ''
        msg = f'{path} {why}{more} (R9109-2).'
        if top and top.group(0) in result_schema.keys():
            raise _field_refusal(b, a.cmd, top.group(0), msg)
        raise BoardError(TEXT('refused', cmd=a.cmd, why=msg))
    f = norm_fields(data)
    for k in ('conclusion', 'explain', 'changes', 'recheck', 'knowledge'):
        f[k] = f[k].strip()
    f['recheck'], f['knowledge'] = ' '.join(f['recheck'].split()), ' '.join(f['knowledge'].split())
    f['basis'] = [dict({'fact': x['fact'].strip(), 'from': x['from'].strip()},
                       **({'overturns': x['overturns'].strip()} if x.get('overturns') else {})) for x in f['basis']]
    f['checklist'] = [dict({k: c[k].strip() for k in ('id', 'kind', 'what', 'under', 'open') if c.get(k)},
                           **({'decided': [x.strip() for x in c['decided']]} if c.get('decided') else {}),
                           **({'also': list(c['also'])} if c.get('also') else {}),
                           **({'after': list(c.get('after') or []),       # R12148-3 (validate checked the cause)
                               'cause': causegate.clean(c['cause'], names=False)} if c['kind'] == 'todo' else {}),
                           **({'files': [x.strip() for x in c['files']]} if 'files' in c else {}))     # R17100-6
                      for c in f['checklist']]
    f['dropped'] = [{'id': d['id'].strip(), 'why': d['why'].strip()} for d in f['dropped']]
    a.fields, a.conclusion, a.has_checklist = f, f['conclusion'], 'checklist' in data
    return f['explain']


def _parser():
    p = argparse.ArgumentParser(prog='ab', description=TEXT('help'))
    p.add_argument('--board', help=TEXT('help.board'))
    p.add_argument('--as', dest='workload', help=TEXT('help.as'))
    p.add_argument('--instance', help=TEXT('help.instance'))
    p.add_argument('--json', action='store_true', help=TEXT('help.json'))
    sub = p.add_subparsers(dest='cmd', required=True)

    s = sub.add_parser('init', help=TEXT('help.init'))
    s = sub.add_parser('whoami')
    s = sub.add_parser('post', help=TEXT('help.post'))
    s.add_argument('--to', required=True)
    # R3954: the old word `change` is accepted here only so Board.post can say what it was renamed to
    s.add_argument('--kind', default='request', choices=list(KINDS) + list(OLD_KINDS), metavar='{' + ','.join(KINDS) + '}',
                   help=TEXT('help.post.kind'))
    s.add_argument('--title', required=True)
    s.add_argument('--body', default='')
    s.add_argument('--body-file')
    s.add_argument('--after', default='', help=TEXT('help.post.after'))
    s.add_argument('--touches', metavar='PATHS', help=TEXT('help.post.touches'))
    s.add_argument('--ref', action='append', default=[])
    s.add_argument('--urgent', action='store_true', help=argparse.SUPPRESS)   # R885: accepted, ignored (old briefs)
    s.add_argument('--wait', action='store_true', help=TEXT('help.post.wait'))
    s.add_argument('--type', help=TEXT('help.post.type'))
    s.add_argument('--option', action='append', default=[], metavar='KEY|label|description',
                   help=TEXT('help.post.option'))
    s.add_argument('--recommend', metavar='KEY', help=TEXT('help.post.recommend'))
    s.add_argument('--needs-changes', action='store_true', help=TEXT('help.post.needs-changes'))
    s.add_argument('--ask-owner', action='store_true', help=TEXT('help.post.ask-owner'))
    s.add_argument('--parent', metavar='ID', help=TEXT('help.post.parent'))
    s.add_argument('--origin', metavar='ID', help=TEXT('help.post.origin'))
    s = sub.add_parser('list')
    s.add_argument('--mine', action='store_true', help=TEXT('help.list.mine'))
    s.add_argument('--state', default='live', choices=['live', 'open', 'claimed', 'done', 'cancelled', 'all'])
    s.add_argument('--kind', choices=list(KINDS) + list(OLD_KINDS), metavar='{' + ','.join(KINDS) + '}')
    s.add_argument('--type', help=TEXT('help.list.type'))
    s = sub.add_parser('show')
    s.add_argument('id')
    s = sub.add_parser('claim')
    s.add_argument('id')
    s.add_argument('--lease', default=str(DEFAULT_LEASE_S), help=TEXT('help.claim.lease'))
    s.add_argument('--steal', action='store_true', help=TEXT('help.claim.steal'))
    for name in ('renew', 'release'):
        s = sub.add_parser(name)
        s.add_argument('id')
    s = sub.add_parser('done')
    s.add_argument('id')
    _field_args(s)
    # R1876's sources check went with the old --sources (R9789: every basis item has its `from`); --qa is still
    # accepted, and ignored, since briefs name it for a question-and-answer card
    s.add_argument('--qa', action='store_true', help=argparse.SUPPRESS)
    s.add_argument('--force', action='store_true')
    s.add_argument('--no-autocommit', action='store_true', help=TEXT('help.done.no-autocommit'))
    s.add_argument('--rewrite', action='store_true', help=TEXT('help.rewrite'))
    s.add_argument('--after-merge', default='', metavar='STEP', help=TEXT('help.done.after-merge'))
    s = sub.add_parser('wait', help=TEXT('help.wait'))
    s.add_argument('id')
    s.add_argument('--on', action='append', required=True, metavar='WHAT', help=TEXT('help.wait.on'))
    s.add_argument('--count-pattern', metavar='REGEX', help=TEXT('help.wait.count-pattern'))
    _field_args(s)
    s.add_argument('--rewrite', action='store_true', help=TEXT('help.rewrite'))
    s.add_argument('--commit', help=TEXT('help.wait.commit'))
    s.add_argument('--deadline', help=TEXT('help.wait.deadline'))
    s.add_argument('--resume', action='store_true', help=TEXT('help.wait.resume'))
    s.add_argument('--settle', action='store_true', help=argparse.SUPPRESS)   # gone (R601), accepted, ignored
    s = sub.add_parser('wait-deadline', help=TEXT('help.wait-deadline'))
    s.add_argument('id')
    s.add_argument('duration')
    s = sub.add_parser('note', help=TEXT('help.note'))
    s.add_argument('id')
    s.add_argument('--text', required=True)
    s.add_argument('--child', metavar='FAMILY:ID', help=TEXT('help.note.child'))
    s = sub.add_parser('cause', help=TEXT('help.cause'))
    s.add_argument('id')
    s.add_argument('--wrong', help=TEXT('help.cause.wrong'))
    s.add_argument('--first', help=TEXT('help.cause.first'))
    s.add_argument('--lost', help=TEXT('help.cause.lost'))
    s.add_argument('--delete', help=TEXT('help.cause.delete'))
    s.add_argument('--repro', help=TEXT('help.cause.repro'))
    s.add_argument('--not-a-fix', dest='not_a_fix', metavar='WHY', help=TEXT('help.cause.not-a-fix'))
    s.add_argument('--confirm', metavar='OUTPUT', help=TEXT('help.cause.confirm'))
    s.add_argument('--not-reproduced', dest='not_reproduced', metavar='OUTPUT', help=TEXT('help.cause.not-reproduced'))
    s = sub.add_parser('recheck', help=TEXT('help.recheck'))
    s.add_argument('action', choices=['cancel'])
    s.add_argument('id')
    s.add_argument('--reason', required=True)
    s = sub.add_parser('merge', help=TEXT('help.merge'))
    s.add_argument('action', choices=['drop'])
    s.add_argument('id')
    s.add_argument('--reason', required=True)
    s.add_argument('--by', dest='superseded_by', metavar='ITEM', help=TEXT('help.merge.by'))
    s = sub.add_parser('cancel')
    s.add_argument('id')
    s.add_argument('--reason', default='')
    s = sub.add_parser('read', help=TEXT('help.read'))
    s.add_argument('id')
    s = sub.add_parser('inbox')
    s.add_argument('--peek', action='store_true', help=TEXT('help.inbox.peek'))
    s.add_argument('--all', action='store_true', help=TEXT('help.inbox.all'))
    s = sub.add_parser('compact', help=TEXT('help.compact'))
    s.add_argument('--after', help=TEXT('help.compact.after'))
    s.add_argument('--keep', type=int, help=TEXT('help.compact.keep'))
    s = sub.add_parser('proc', help=TEXT('help.proc'))
    ps = s.add_subparsers(dest='proc_cmd', required=True)
    x = ps.add_parser('add', help=TEXT('help.proc.add'))
    x.add_argument('--pid', type=int, required=True)
    x.add_argument('--label', required=True, help=TEXT('help.proc.label'))
    x.add_argument('--cmd', dest='cmdline', help=TEXT('help.proc.cmd'))
    x.add_argument('--keep', action='store_true', help=TEXT('help.proc.keep'))
    x.add_argument('--on-exit', dest='on_exit', help=TEXT('help.proc.on-exit'))
    x.add_argument('--log', help=TEXT('help.proc.log'))
    x = ps.add_parser('rm', help=TEXT('help.proc.rm'))
    x.add_argument('--pid', type=int, required=True)
    ps.add_parser('list', help=TEXT('help.proc.list'))
    s = sub.add_parser('adapter', help=TEXT('help.adapter'))
    asub = s.add_subparsers(dest='adapter_cmd', required=True)
    x = asub.add_parser('list', help=TEXT('help.adapter.list'))
    x.add_argument('--repo', help=TEXT('help.adapter.repo'))
    x = asub.add_parser('use', help=TEXT('help.adapter.use'))
    x.add_argument('name', help=TEXT('help.adapter.use.name'))
    x.add_argument('--option', action='append', default=[], metavar='KEY=VALUE', help=TEXT('help.adapter.use.option'))
    x.add_argument('--repo', help=TEXT('help.adapter.repo'))
    x = asub.add_parser('add', help=TEXT('help.adapter.add'))
    x.add_argument('folder', help=TEXT('help.adapter.add.folder'))
    x.add_argument('--name', help=TEXT('help.adapter.add.name'))
    x.add_argument('--repo', help=TEXT('help.adapter.add.repo'))
    x.add_argument('--force', action='store_true', help=TEXT('help.adapter.add.force'))
    s = sub.add_parser('plan', help=TEXT('help.plan'), add_help=False)
    s.add_argument('rest', nargs=argparse.REMAINDER)
    s = sub.add_parser('precheck', help=TEXT('help.precheck'), add_help=False)
    s.add_argument('rest', nargs=argparse.REMAINDER)
    s = sub.add_parser('rules', help=TEXT('help.rules'), add_help=False)
    s.add_argument('rest', nargs=argparse.REMAINDER)
    from .publish import add_parser as _publish_parser
    _publish_parser(sub)
    return p


_RID = re.compile(r'\bR\d+\b')


def ask_dep_hint(items, new_id, to, wl, title, body, after):
    """R242: a reminder (never a refusal, never an automatic --after) printed after `ab post`.

    A question to the user: say that tasks depending on its answer go out with `--after <id>`, so the daemon does
    not start an instance that only finds out it has to wait. A task that names an unanswered question this
    workload asked the user, without `--after` on it: point at the missing dependency. A mention is not proof of
    dependency ("unlike R199 ..."), so the poster decides; hence a hint and not an automatic link.
    R2187: the words are the skill `ask` (actionrules/ask/RULE.md); this only works out which of its lines fits."""
    from . import actionrules
    from .board_base import _inherit_modify
    it = items.get(new_id) or {}
    if to in HUMAN:   # R574: what the start brief used to say about questions is printed here, when one is asked
        unblock = it.get('type') == 'unblock'
        asked = not unblock and it.get('kind', 'request') == 'request'
        # R12670-3 (R12704): a Plan card asks in its result, not with a question card: that one gets only the
        # `discuss` line (cancel it), none of the lines on waiting for or authorizing with the answer
        question = asked and not it.get('discuss')
        # R17955: an unauthorized asker proposes a change in its result's checklist, not with a question card: say so
        unmarked = (question and not it.get('needs_changes')
                    and _inherit_modify(items, it.get('poster'), it.get('parent')) is False)
        return actionrules.posted('ask', {'unblock': unblock, 'question': question,
                                          'no-option': question and not it.get('options'),
                                          'grant': question, 'grant-unmarked': unmarked,
                                          'discuss': asked and bool(it.get('discuss'))}, {'new-id': new_id})
    asks = [r for r in dict.fromkeys(_RID.findall(f'{title}\n{body or ""}'))
            if r not in after and r != new_id and (items.get(r) or {}).get('to') in HUMAN
            and items[r].get('from') == wl and items[r].get('state') not in ('done', 'cancelled')]
    return actionrules.posted('ask', {'unanswered': bool(asks)},
                              {'new-id': new_id, 'questions': ', '.join(asks), 'after-ids': ','.join(asks)})


def foreign_to_check(board_root, to, wl):
    """R1218: `ab post --to X` on a family's board where X is no workload of that family's spec. The daemon only
    hands out items addressed to its own Workloads rows and never forwards to another family, so such an item
    sits open forever (yhmud R209 -> `to: brickyard` on yhmud's board). X names another family (a sibling
    `<X>/_board`): raise BoardError naming the post on that family's board. Any other unknown name: return a
    warning (the spec may be about to gain it). No spec found (a bare board, tests): no check."""
    if to in HUMAN or to == '*' or to == wl:
        return ''
    from .control.spec import load_spec
    fam = os.path.dirname(os.path.abspath(board_root))
    try:
        spec = load_spec(fam)
    except Exception:
        return ''
    if not spec.get('found'):
        return ''
    names = [w['name'] for w in spec.get('workloads') or ()]
    if to in names:
        return ''
    other = os.path.join(os.path.dirname(fam), to, '_board')
    if os.path.isdir(other):
        raise BoardError(TEXT('post.other-family', to=to, names=", ".join(names) or TEXT('none'), other=other, wl=wl))
    return TEXT('post.unknown-workload', to=to, names=", ".join(names) or TEXT('none'))


def cross_family_origin(board_root, wl, inst, given=None):
    """R3350: `ab --board <other family>/_board --as <wl> post ...`: the card on wl's own board
    (`<plans>/<wl>/_board`) this post is made for -> {family, id}, so its result is noted back there when it
    closes (Board._deliver_result). `given` (--origin) names it; else the card `inst` holds there (claimed, latest
    claim). None: the board is wl's own, wl has no board beside it, or nothing is held and none was given.
    An --origin that is no card on that board raises BoardError."""
    from . import actionrules
    if not wl or wl in HUMAN or actionrules.family_of(board_root=board_root) == wl:
        return None
    own = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(board_root))), wl, '_board')
    if not os.path.isfile(os.path.join(own, 'board.jsonl')):
        if given:
            raise BoardError(TEXT('origin.no-board', given=given, wl=wl, own=own))
        return None
    items = open_board(own).fold()
    if given:
        if given not in items:
            raise BoardError(TEXT('origin.no-card', given=given, own=own))
        return {'family': wl, 'id': given}
    held = [it for it in items.values() if inst and it.get('state') == 'claimed' and it.get('instance') == inst]
    if not held:
        return None
    return {'family': wl, 'id': max(held, key=lambda it: it.get('claim_t') or 0)['id']}


def split_hint(items, new_id, to, wl, parent, inst=None):
    """R585: what the start brief used to say about splitting a task, printed after `ab post` when a workload
    posts a task (never for a question to the user or a post by the user). The first part of a parent gets the
    rules in full, later parts one line; a task without --parent posted by an instance that holds an item is
    reminded of it. A reminder, never a refusal.
    R2187: the words are the skill `split` (actionrules/split/RULE.md); this only works out which line fits."""
    if to in HUMAN or wl in HUMAN:
        return ''
    from . import actionrules
    from .thread_context import split_from
    if not parent:
        held = [i for i, it in items.items() if inst and it.get('state') == 'claimed'
                and it.get('instance') == inst and i != new_id]
        src = split_from(items.get(new_id), held, items)     # R16673: one of several plans: no parent is right
        return actionrules.posted('split', {'own-plan': bool(src), 'no-parent': bool(held) and not src},
                                  {'new-id': new_id, 'held': src or ', '.join(held)})
    n = len([i for i, it in items.items() if it.get('parent') == parent])
    return actionrules.posted('split', {'first-part': n <= 1, 'later-part': n > 1},
                              {'new-id': new_id, 'parent-id': parent, 'part-n': n})


def main(argv=None):
    for stream in (sys.stdout, sys.stderr):   # stderr too: refusals quote user notes (cp936 on a Windows pipe)
        try:
            stream.reconfigure(encoding='utf-8')
        except Exception:
            pass
    argv = sys.argv[1:] if argv is None else list(argv)
    pre = _subcommand_at(argv)
    if os.environ.get('AB_REMOTE') and not (pre is not None and argv[pre] in ('plan', 'code', 'rules', 'precheck',
                                                                              'proc')):
        from .remote import main as remote_main   # R9045-4: a member's machine: the board is the host's API
        return remote_main(argv)
    if argv and argv[0] == 'ui':                  # `ab ui ...` = the web console (python -m brickyard.ui)
        from .ui.__main__ import main as ui_main
        return ui_main(argv[1:])
    if argv and argv[0] == 'plan':                # `ab plan ...` (R1519): no board, options are its own
        from .plan import main as plan_main
        return plan_main(argv[1:])
    pre = _subcommand_at(argv)
    if pre is not None and argv[pre] == 'precheck':   # `ab [--board ..] precheck ...` (R2222): no board needed
        from .precheck import main as precheck_main
        return precheck_main(argv[pre + 1:])
    if pre is not None and argv[pre] == 'code':        # `ab [--board ..] code map ...` (R2802): no board needed
        from .codemap import main as code_main
        return code_main(argv[pre + 1:])
    if pre is not None and argv[pre] == 'rules':       # `ab [--board ..] rules <topic>` (R574): no board needed
        from .actionrules import main as rules_main
        return rules_main(argv[pre + 1:])
    a = _parser().parse_args(argv)
    if a.cmd == 'plan':                           # global options (--board/--as) given before `plan`
        from .plan import main as plan_main
        return plan_main(a.rest)
    who = identity.resolve(a.board, a.workload, a.instance)
    if a.cmd == 'whoami':
        print(json.dumps(who, ensure_ascii=False))
        return 0
    if a.cmd == 'adapter':                         # `ab adapter list` needs no board; use/add derive the family from it
        from .adapters import cli_adapter
        return cli_adapter(a, who)
    if not who['board']:
        print(TEXT('needs-board'), file=sys.stderr)
        return 2
    # R14784: every board read and write of `ab` goes through the board service (boardclient); only `init` (makes a
    # board no service serves yet) opens the files (R14986: `compact` goes through the service too)
    b = Board(who['board']) if a.cmd == 'init' else open_board(who['board'])
    wl, inst = who['workload'], who['instance']
    if a.cmd == 'proc':
        return _proc(a, who)
    if a.cmd == 'publish':                         # R1464: the one way an instance pushes (checks in publish.py)
        from .publish import main as publish_main
        return publish_main(a, who)
    needs_wl = a.cmd in ('post', 'claim', 'read', 'inbox') or (a.cmd == 'list' and a.mine)
    if needs_wl and not wl:
        print(TEXT('needs-workload'), file=sys.stderr)
        return 2
    if a.cmd in ('claim', 'renew', 'release', 'done', 'wait') and not inst:
        print(TEXT('needs-instance'), file=sys.stderr)
        return 2
    try:
        if a.cmd == 'init':
            b.ensure()
            print(b.root)
            return 0
        if a.cmd == 'compact':
            from .daemon.policy import load_policy
            pol = load_policy(os.path.dirname(os.path.abspath(b.root)))
            keep_s = _duration(a.after) if a.after else (pol.get('board_compact_after') or 0)
            keep_n = a.keep if a.keep is not None else (pol.get('board_compact_keep') or 0)
            if not keep_s:
                raise BoardError(TEXT('compact.off'))
            res = b.compact(keep_s, keep_n=keep_n)
            return _out(a, res, TEXT('compact.said', items=res["items"], events=res["events"], kept=res["kept"]))
        if a.cmd not in ('show', 'list', 'inbox'):
            b.touch(inst)   # any write by an instance renews its leases; never creates a board (SvcBoard.touch)
        if a.cmd == 'post':
            body = a.body
            if a.body_file:
                with open(a.body_file, encoding='utf-8') as fh:
                    body = fh.read()
            after = [x for x in a.after.split(',') if x]
            refs = list(a.ref)
            foreign = foreign_to_check(b.root, a.to, wl)   # R1218: raises for another family's name
            if a.kind == 'request' and a.to in HUMAN and not refs and not a.parent and inst:
                # R1130: a question to the user from an instance holding an item refs that item, so the console
                # hangs it on that task only, not on every task id its body cites as evidence
                refs = sorted(i for i, it in b.fold().items()
                              if it.get('state') == 'claimed' and it.get('instance') == inst)
            origin = cross_family_origin(b.root, wl, inst, a.origin)   # R3350: result goes back to this card
            from . import actionrules
            options = [parse_option(o) for o in a.option]
            why = _bundle_gate(b, a, inst, options) or _repeat_question_gate(b, a, inst, refs, after)
            if why:
                raise BoardError(why)
            here = actionrules.family_of(board_root=b.root)
            ev = b.post(a.kind, a.to, wl, a.title, body, after, refs, inst, False, a.type,
                        a.wait, options, a.recommend, a.parent, origin=origin,
                        cross_family=bool(wl and wl not in HUMAN and here and here != wl),   # R4168: modify:yes
                        touches=parse_touches(a.touches), needs_changes=a.needs_changes,
                        **({'asks': '@owner'} if a.ask_owner and a.to in HUMAN else {}))
            items = b.fold()
            fam = actionrules.family_dir_of(board_root=b.root)   # R2047/R3438: the family's folder decides
            for hint in (overlap_hint(ev), foreign and f'{ev["id"]}: {foreign}',
                         actionrules.applies('ask', fam)
                         and ask_dep_hint(items, ev['id'], a.to, wl, a.title, body, after),
                         actionrules.applies('split', fam)
                         and split_hint(items, ev['id'], a.to, wl, a.parent, inst)):
                if hint:
                    print(f'ab: {hint}', file=sys.stderr)
            return _out(a, ev, ev['id'])
        if a.cmd == 'claim':
            ev = b.claim(a.id, wl, inst, _dur(a.lease), 'claimed' if a.steal else 'open', gittrack.at_claim())
            head = TEXT('claim.said', id=a.id) + (TEXT('git-error', error=ev["git_error"]) if ev.get('git_error') else '')
            if not a.json:   # R240: the item itself, so no `ab show` is needed after a claim
                got = b.view(a.id)
                if got:
                    head += '\n' + got['text']
            return _out(a, ev, head)
        if a.cmd == 'renew':
            return _out(a, b.renew(a.id, inst), TEXT('renew.said', id=a.id))
        if a.cmd == 'release':
            return _out(a, b.release(a.id, inst), TEXT('release.said', id=a.id))
        if a.cmd in ('done', 'wait'):
            # R6802: the result arrives in fields; the board stores the answer with the record fields in a
            # details block under it. From here on a.result is that whole text, `answer` what the user reads.
            # R6927: the one-line conclusion heads it (and travels apart on the event, see board_text.conclusions)
            # R9109-1: the board stores the round as its fields; a.result is the text they show as, which the
            # checks below read. R9109-2: one JSON file of fields, checked against result_schema.json
            answer = _read_fields_file(b, a)
            a.result = fields_text(a.fields)
        if a.cmd in ('done', 'wait') and not (a.cmd == 'done' and a.force):
            if family_board(b.root):
                bad = conclusion_problem(a.conclusion)
                if bad:
                    raise _field_refusal(b, a.cmd, 'conclusion', f'conclusion {bad} (R6927).')
                folded = b.fold()
                bad = not a.has_checklist and is_discuss(folded.get(a.id)) and (
                    TEXT('checklist.missing'))
                if bad:
                    raise _field_refusal(b, a.cmd, 'checklist', f'checklist {bad} (R8584).')
                if folded.get(a.id):     # R8586: the nearest list it builds on: each item copied or dropped
                    bad = checklist_missing(folded[a.id], folded, a.fields)
                    if bad:
                        raise _field_refusal(b, a.cmd, 'checklist', f'checklist {bad} (R8586).')
                    bad = early_todos(folded[a.id], folded, a.fields)
                    if bad:
                        raise _field_refusal(b, a.cmd, 'checklist', f'checklist {bad} (R16513).')
                    bad = files_missing(folded[a.id], folded, a.fields)
                    if bad:
                        raise _field_refusal(b, a.cmd, 'checklist', f'checklist {bad} (R17100).')
                    bad = too_many_todos(folded[a.id], a.fields)
                    if bad:
                        raise _field_refusal(b, a.cmd, 'checklist', f'checklist {bad} (R18975).')
                    # R16517: a wait on cards, the user or a process, or one with --resume, comes back: not the end
                    closes = a.cmd == 'done' or not (a.resume or any(
                        _holds_card(x.strip()) for v in a.on for x in v.split(',')))
                    bad = acceptance_problem(folded[a.id], folded, a.fields, closes)
                    if bad:
                        raise _field_refusal(b, a.cmd, 'acceptance', f'acceptance {bad} (R16517).')
                    if a.fields['acceptance']:
                        a.fields['acceptance'] = checked_frame(plan_frame(folded[a.id], folded, a.fields),
                                                               a.fields['acceptance'])
                        a.result = fields_text(a.fields)
                labels, names = records_in_answer(a.conclusion + '\n' + answer, b.fold().get(a.id) or {})
                if labels:
                    own = [k for k in labels if k != 'details']
                    raise _field_refusal(b, a.cmd, 'explain', TEXT(
                        'explain.labelled', labels=' / '.join(labels), own=own,
                        fields=', '.join({'sources': 'basis[].from'}.get(k, k) for k in own)))
                if names:
                    raise _field_refusal(b, a.cmd, 'explain', TEXT(
                        'explain.names', n=len(names), names=', '.join(names[:8]), more=len(names) > 8))
                from .board_text import body_repeats_problem     # R8590: no retelling of conclusion / checklist
                bad = body_repeats_problem(a.conclusion, answer, a.fields['checklist'])
                if bad:
                    raise _field_refusal(b, a.cmd, 'explain', f'explain {bad} (R8590).')
            late = late_user_notes(b.fold().get(a.id) or {}, a.result)
            if late:
                raise BoardError(TEXT('done.late-notes', n=len(late), id=a.id, notes='\n'.join(
                    f'  note {n["seq"]}: {" ".join(n["text"].split())[:300]}' for n in late)))
            # R6617: a card with `given` text: the result is that text + this round's, and the answer checks judge
            # the whole (the knowledge line stays per round: what this round taught)
            whole = full_answer(b.fold().get(a.id) or {}, a.result, a.rewrite)
            left = answer_left_in_note(b.fold().get(a.id) or {}, whole)
            if left:
                raise BoardError(TEXT('done.answer-in-note', cmd=a.cmd, notes='\n'.join(
                    f'  note {n["seq"]}: {" ".join(n["text"].split())[:300]}…' for n in left)))
            fp = knowledge_missing(b.root, a.fields['knowledge'])     # R9109-3: the field itself
            if fp and os.path.isdir(fp):
                e = _field_refusal(b, a.cmd, 'knowledge', TEXT('knowledge.no-entry', fp=fp))
                raise BoardError(str(e) + _nearest_note(os.path.dirname(fp), b.fold().get(a.id), a.result))
            if fp:
                raise _field_refusal(b, a.cmd, 'knowledge', TEXT('knowledge.empty'))
            from .turnaudit import current_turn, gate
            why = gate((current_turn(b.root, inst) or {}).get('pytest') or [], a.result)
            if why:
                raise BoardError(TEXT('done.tests-failed', why=why))
            delivers = a.cmd == 'done' or any(x.startswith(('restart:', 'merges:', 'count:'))
                                              for v in a.on for x in v.split(','))
            why = _done_gate(b, a, inst, delivers)
            if why:
                raise BoardError(why)
            if delivers and not getattr(a, 'force', False):
                why = _goal_gate(b, a, inst)
                if why:
                    raise BoardError(why)
            if delivers:
                why = _precheck_gate()
                if why:
                    raise BoardError(why)
        if a.cmd == 'wait':
            items = b.fold()
            if a.id not in items:
                raise BoardError(TEXT('no-item', id=a.id))
            deadline_s = _duration(a.deadline) if a.deadline else None
            on = [x.strip() for v in a.on for x in v.split(',') if x.strip()]
            dep = dependency_waits(on)
            if dep and not a.commit and any(x.startswith('restart:') for x in on):
                raise BoardError(TEXT('wait.needs-commit', on=",".join(dep)))
            # R2708: record this claim's commits like `ab done` does: a task delivered by a wait (merges:,
            # restart:) is settled to done by the board, which has no commits of its own, so Rewind found none
            it0 = items[a.id]
            mine = it0['state'] == 'claimed' and it0['instance'] == inst
            if 'user' in on and mine and not claim_questions(items, it0):
                raise BoardError(TEXT('wait.user-no-card').format(id=a.id))
            extra = gittrack.at_done(it0, autocommit_left=not getattr(a, 'no_autocommit', False),
                                     shared=gittrack.shared_repos(items, it0)) if mine else {}
            # R16438: a repair card waiting on a question or a sub-card has not handed its branch in yet
            handed = not it0.get('repairs') or any(x.startswith(('restart:', 'merges:', 'count:')) for x in on)
            merge = gittrack.merge_record(extra.get('commits'),      # R8198: shown once the card closes
                                          repair=bool(mine and it0.get('repairs'))) if handed else None
            if not (mine and _hands_over(it0, merge, on)):
                merge = None
            _prompts_only(it0, merge)
            if merge:
                extra = dict(extra, merge=merge)
            if a.rewrite:          # R6617
                extra = dict(extra, rewrite=True)
            extra = dict(extra, fields=a.fields)     # R9109-1 (R6927, R7936, R8584: all in the fields)
            ev = b.wait(a.id, inst, on, None, a.commit, deadline_s=deadline_s, resume=a.resume or bool(dep),
                        count_pattern=a.count_pattern, extra=extra)
            _restart_waits_now(b, a)
            it = b.fold()[a.id]
            left = ', '.join((it.get('waiting') or {}).get('pending') or []) if it['state'] == 'claimed' else ''
            if left:
                return _out(a, ev, TEXT('wait.said', id=a.id, left=left, resumes=dep,
                                        recheck=", ".join((it['waiting'].get('recheck') or {}).get('on') or [])))
            if it['state'] == 'open':
                return _out(a, ev, TEXT('wait.met', id=a.id))
            if it.get('recheck'):     # R2388
                return _out(a, ev, TEXT('wait.recheck', id=a.id, on=", ".join(it["recheck"]["on"])))
            return _out(a, ev, TEXT('wait.settled', id=a.id))
        if a.cmd == 'note':
            return _out(a, b.note(a.id, a.text, wl, inst, child=a.child), TEXT('note.said', id=a.id))
        if a.cmd == 'cause':
            c = {k: getattr(a, k) for k in ('wrong', 'first', 'lost', 'delete', 'repro', 'not_a_fix', 'confirm',
                                            'not_reproduced')}
            return _out(a, b.record_cause(a.id, c, wl, inst),
                        TEXT('cause.said', id=a.id))
        if a.cmd == 'recheck':
            return _out(a, b.cancel_recheck(a.id, a.reason, wl, inst),
                        TEXT('recheck.cancelled', id=a.id))
        if a.cmd == 'merge':
            return _out(a, b.drop_merge(a.id, a.reason, wl, inst, superseded_by=a.superseded_by),
                        TEXT('merge.dropped', id=a.id))
        if a.cmd == 'wait-deadline':
            return _out(a, b.wait_deadline(a.id, _duration(a.duration), wl),
                        TEXT('wait-deadline.said', id=a.id, duration=a.duration))
        if a.cmd == 'done':
            items = b.fold()
            it = items.get(a.id)
            if it is None:
                raise BoardError(TEXT('no-item', id=a.id))
            mine = it['state'] == 'claimed' and it['instance'] == inst
            extra = gittrack.at_done(it, autocommit_left=not a.no_autocommit,
                                     shared=gittrack.shared_repos(items, it)) if mine else {}
            merge = gittrack.merge_record(extra.get('commits'), repair=bool(mine and it.get('repairs')))     # R8198
            step = (a.after_merge or '').strip()
            if not (mine and (step or _hands_over(it, merge))):
                merge = None
            _prompts_only(it, merge)
            if merge:
                extra = dict(extra, merge=merge)
            if step and not merge:
                raise BoardError(TEXT('after-merge.live-already'))
            if step:
                extra = dict(extra, after_merge=step)
            if a.rewrite:          # R6617
                extra = dict(extra, rewrite=True)
            from .control.knowstale import unnamed_entries
            left = unnamed_entries(it, a.fields)
            if left and not a.force:    # R13311-1: a review names every entry it lists, like a plan checklist
                raise BoardError(TEXT('done.unnamed-entries', id=a.id, n=len(left), one=len(left) == 1,
                                      names=", ".join(left)))
            extra = dict(extra, fields=a.fields)     # R9109-1 (R6927, R7936, R8584: all in the fields)
            ev = b.done(a.id, inst, None, a.force, extra)
            n = sum(len(c) for c in (ev.get('commits') or {}).values())
            note = TEXT('done.commits', n=n, s="s" * (n != 1)) if 'commits' in ev else ''
            if ev.get('merge'):     # R8198
                note += TEXT('done.awaiting-merge', step=ev.get('after_merge'))
            return _out(a, ev, TEXT('done.said', id=a.id, note=note)
                        + (TEXT('git-error', error=ev["git_error"]) if ev.get('git_error') else ''))
        if a.cmd == 'cancel':
            ev = b.cancel(a.id, inst, a.reason)
            return _out(a, ev, TEXT('cancel.said', id=a.id) + cancel_hint(b.fold(), a.id))
        if a.cmd == 'read':
            return _out(a, b.read(a.id, wl, inst), TEXT('read.said', id=a.id))
        if a.cmd == 'show':
            fam, cid = split_family_id(a.id)   # R13077: `<family>:R12` is a card on that family's board
            other = None if fam is None else os.path.join(
                os.path.dirname(os.path.dirname(os.path.abspath(b.root))), fam, '_board')
            if other is not None and not os.path.isdir(other):
                raise BoardError(TEXT('show.no-family', fam=fam, other=other))
            got = (b if other is None else open_board(other)).view(cid)
            if not got:
                raise BoardError(TEXT('no-item', id=a.id))
            print(json.dumps(got['item'], ensure_ascii=False) if a.json else got['text'])
            return 0
        if a.cmd == 'list':
            sel = b.select(to=wl if a.mine else None, kind=a.kind, type=a.type, state=a.state)
            if a.json:
                print(json.dumps(sel, ensure_ascii=False))
            else:
                for it in sel:
                    holder = f' [{it["by"]}]' if it['state'] == 'claimed' else ''
                    if it.get('waiting'):
                        holder += TEXT('list.waiting',
                                       pending=", ".join(it["waiting"]["pending"]) or TEXT('list.nothing'))
                    print(f'{it["id"]:>6} {it["kind"]:<8} {it["from"]}->{it["to"]} {it["state"]}{holder}: {it["title"]}')
            return 0
        if a.cmd == 'inbox':
            lines, stats = b.inbox(wl, inst, advance=not a.peek, max_lines=10 ** 6 if a.all else 12,
                                   max_chars=10 ** 9 if a.all else 1500)
            if a.json:
                print(json.dumps({'lines': lines, 'stats': stats}, ensure_ascii=False))
            elif lines:
                print('\n'.join(lines))
            return 0
    except BoardError as e:
        print(f'ab: {e}', file=sys.stderr)
        return e.code
    return 2


def proc_wait_note(pid, label):
    """The line a proc: wait of `ab proc add --keep` finishes with (here and remote.proc_wait)."""
    return TEXT('proc.wait-note', what=label or pid, pid=pid)


def _proc_wait(who, inst, a):
    """R11199 (R11172): `ab proc add --keep` by an instance holding exactly one card that waits on nothing puts
    that card on `proc:<pid>` (a resume wait): the process ending gives the card back, not a new card next to it
    nobody can close (R630). -> the card id, or None (no such card: the old card on exit stays)."""
    b = open_board(who['board'])
    mine = [it for it in b.fold().values()
            if it['state'] == 'claimed' and it.get('instance') == inst and not it.get('waiting')]
    if len(mine) != 1:
        return None
    try:
        b.wait(mine[0]['id'], inst, [f'proc:{a.pid}'], proc_wait_note(a.pid, a.label))
    except BoardError:
        return None
    return mine[0]['id']


def _proc(a, who):
    """`ab proc add|rm|list`: `<family>/_status/<workload>/<instance>.procs.json` of the calling instance."""
    from . import procs
    wl, inst = who['workload'], who['instance']
    if not wl or not inst:
        print(TEXT('proc.needs-identity'), file=sys.stderr)
        return 2
    fdir = os.path.dirname(os.path.abspath(who['board']))
    if a.proc_cmd == 'add':
        if a.pid <= 0 or procs.pid_alive(a.pid) is False:
            print(TEXT('proc.not-running', pid=a.pid), file=sys.stderr)
            return 4
        if (a.on_exit or a.log) and not a.keep:
            print(TEXT('proc.needs-keep'), file=sys.stderr)
            return 2
        if a.on_exit == procs.RESTART and not a.cmdline:
            print(TEXT('proc.restart-needs-cmd'), file=sys.stderr)
            return 2
        e = procs.add_proc(fdir, wl, inst, a.pid, a.label, a.cmdline, keep=a.keep, on_exit=a.on_exit, log=a.log)
        gone = (TEXT('proc.restarts', cwd=e.get("cwd"), most=procs.RESTART_MAX, wl=wl) if a.on_exit == procs.RESTART
                else TEXT('proc.reported', who=a.on_exit or wl))
        # R14595: on a member's machine (AB_REMOTE) the card is on the host: the wait goes there
        # (remote.proc_wait); the process is registered here and the executor's kept_procs meets it
        held = None
        if a.keep and not a.on_exit:
            if os.environ.get('AB_REMOTE'):
                from . import remote
                try:
                    held = remote.proc_wait(remote.config(), a.pid, a.label)
                except remote.RemoteError as err:
                    print(TEXT('proc.no-host-wait', err=err), file=sys.stderr)
            else:
                held = _proc_wait(who, inst, a)
        if held:
            gone = TEXT('proc.card-waits', held=held, pid=a.pid)
        return _out(a, e, TEXT('proc.registered', pid=a.pid, label=a.label, wl=wl, inst=inst, keep=a.keep, gone=gone))
    if a.proc_cmd == 'rm':
        e = procs.remove_proc(fdir, wl, inst, a.pid)
        if e is None:
            print(TEXT('proc.not-registered', pid=a.pid, wl=wl, inst=inst), file=sys.stderr)
            return 4
        return _out(a, e, TEXT('proc.forgot', pid=a.pid, label=e.get("label")))
    table = procs.ProcTable.read()
    rows = [dict(e, alive=table.alive(e['pid'], e.get('ctime'), e.get('exe'))) for e in procs.read_procs(fdir, wl, inst)]
    if a.json:
        print(json.dumps(rows, ensure_ascii=False))
    for e in [] if a.json else rows:
        print(f'{e["pid"]:>7} {TEXT("proc.running") if e["alive"] else TEXT("proc.exited"):<7} {TEXT("proc.keep") if e.get("keep") else ""}'
              f'{e.get("label") or ""}'
              + (f'  [{e["cmd"]}]' if e.get('cmd') else ''))
    return 0


def dependency_waits(on):
    """The `children` / `child:` / `after:` conditions of a wait. R601: such a wait always resumes -- once met
    the item goes back to open for a fresh instance, never straight to done. It is used both for "blocked on a
    prerequisite, not started" (settling that to done dropped the work: cse R219 / R222, R251) and for "my part
    is finished, the rest is split off"; in the second case too somebody has to read what the parts returned
    and tell the user the outcome, and a result written before they ran cannot. (R251 made the instance pick
    --resume or --settle; --settle is now ignored.) restart: / merges: / user waits keep their defaults (done
    means live; a `user` wait is released back to open once answered)."""
    return [x for x in on if x == 'children' or x.startswith(('child:', 'after:'))]


def _hands_over(it, merge, on=()):
    """R17142: whether card `it`, handed in (waiting on `on`, or done), goes by its `merge` record. Always with
    commits, and a repair. Without any, on a plan's branch: a card waiting on a restart (it needs the commit the plan
    lands as), and the plan card once it delivers. Another card without a change (a question answered, a wait for its
    children) has nothing that goes live with the plan, so nobody waits for the landing because of it."""
    if not merge or merge['shas'] or it.get('repairs'):
        return True
    if any(x.startswith('restart:') for x in on):
        return True
    return it['id'] == plan_id(merge['base']) and (not on or any(x.startswith(('merges:', 'count:')) for x in on))


def _prompts_only(it, merge):
    """R16901 (R16888-7): a card with `modify: prompts` hands in a branch that changes prompts and tests only. The
    file-write hook refuses the rest as it is written; this sees what a shell command wrote."""
    if it.get('modify') != promptscope.PROMPTS or not merge:
        return
    bad = promptscope.outside(merge['path'], gittrack.merge_files(merge))
    if bad:
        raise BoardError(TEXT('prompts-only', id=it["id"], files=", ".join(bad), base=merge["base"]))


def _done_gate(b, a, inst, delivers):
    """The skills with `trigger: ab-done <what>` -> the text of the first one whose case holds, the first time
    this instance hands in that item; '' after that and otherwise. Once per item, topic and instance (a marker
    under `<family>/_runtime/gates/`), so the same call sent again goes through and nothing stays refused.
      delete     (R3054) closing (done, or a wait that delivers) a card the user posted whose own words ask to
                 remove something: the brickyard family's own `delete-scope` (R3438: a family without one has
                 no such gate)
    (R12148: the `checklist` gate of R11635 went with the skill plan-patches; the cause is asked before the
    first code change, the skill `root-cause`)"""
    from . import actionrules
    fam = actionrules.family_dir_of(board_root=b.root)
    rs = actionrules.rules_of(fam)
    it = b.fold().get(a.id) or {}
    for topic, r in rs.items():
        what = next((t[2] for t in r['triggers'] if t[0] == actionrules.DONE_EVENT), None)
        if not what or not actionrules.applies(topic, fam, rs):
            continue
        values = {'item-id': a.id}
        if what == 'delete':
            words = delivers and delete_words(it)
            if not words:
                continue
            values['user-words'] = '\n'.join(f'  > {w}' for w in words)
        else:
            continue
        if _gate_first_time(b, f'{topic}.{a.id}.{inst or "-"}'):
            return actionrules.render(topic, {}, values, fam)[0]
    return ''


def _goal_gate(b, a, inst):
    """R13580 (R13319): handing in a card whose code commits may overturn a line of the plan's Goal / Direction
    (control/goalcheck.at_done) is refused once per card and instance with those lines: the instance reads them
    against its change and asks the user when one no longer holds (the Goal is theirs, R13315). The same call
    sent again goes through. '' = go on."""
    from . import actionrules
    from .control import goalcheck
    it = b.fold().get(a.id) or {}
    if it.get('state') != 'claimed' or it.get('instance') != inst or not it.get('git_base'):
        return ''
    hits = goalcheck.at_done(actionrules.family_dir_of(board_root=b.root), it, a.fields)
    if not hits or not _gate_first_time(b, f'goal.{a.id}.{inst or "-"}'):
        return ''
    return goalcheck.done_message(a.id, hits)


def _gate_first_time(b, key):
    """True the first time `key` is seen for this board (a marker file under `<family>/_runtime/gates/`, made
    with O_EXCL so two calls at once cannot both pass as first); False after that, and when no marker can be
    written (no state to remember it by: never refuse for good)."""
    root = os.path.abspath(b.root)
    gates = os.path.join(os.path.dirname(root), '_runtime', 'gates') if os.path.basename(root) == '_board' \
        else os.path.join(root, 'gates')
    try:
        os.makedirs(gates, exist_ok=True)
        os.close(os.open(os.path.join(gates, re.sub(r'[^A-Za-z0-9_.-]', '_', key)[:120]),
                         os.O_CREAT | os.O_EXCL | os.O_WRONLY))
    except OSError:     # FileExistsError: seen before
        return False
    return True


def _bundle_gate(b, a, inst, options):
    """R5556 (the user, R5567 A): a question to the user is refused only when one of its options names another
    option of the same card as something to do on top of its own ("A plus …": board_options.bundled_options),
    with the `{if gate}` line of the skill `ask` as the reason; a card written as the rule asks is posted at the
    first call. Before it (R5442) every instance's first question was refused once whatever it said, which cost
    each asking instance a second call with the whole card typed again. The rule itself is read while the call
    is written: it is in the placeholders of the brief's `ab post --to user` example (start-headless). The same
    options sent again are posted (a marker per options and instance, see _gate_first_time), so a card that
    only reads like a bundle is never refused for good. Not for a card with a `--type` (unblock,
    restart-daemon: each has a fixed shape of its own), a notice, or a family the skill `ask` is not for.
    '' = post it."""
    from . import actionrules
    if a.kind != 'request' or a.to not in HUMAN or a.type:
        return ''
    found = bundled_options(options)
    if not found or not actionrules.applies('ask', actionrules.family_dir_of(board_root=b.root)):
        return ''
    mark = hashlib.sha1(json.dumps(options, sort_keys=True, ensure_ascii=False).encode('utf-8')).hexdigest()[:12]
    if not _gate_first_time(b, f'ask.bundle.{mark}.{inst or "-"}'):
        return ''
    return actionrules.posted('ask', {'gate': True}, {'bundled': ', '.join(f'{k} ("{s}")' for k, s in found)})


def _repeat_question_gate(b, a, inst, refs, after):
    """R6513 (yhmud R988 / R997: two instances asked the same thing for R978 22 s apart, the user was asked again
    after picking): a question to the user is refused once when board_text.similar_question finds one asked in the
    last 30 min for the same card that still stands (open, or answered by a pick). Sent again it is posted (a
    marker per earlier question and instance): the two may only read alike. Not for a card with a --type. '' = post it."""
    if a.kind != 'request' or a.to not in HUMAN or a.type:
        return ''
    from .board_text import similar_question
    items = b.fold()
    q = similar_question(items, {'title': a.title, 'refs': refs, 'parent': a.parent, 'after': after}, b.clock())
    if not q or not _gate_first_time(b, f'ask.repeat.{q["id"]}.{inst or "-"}'):
        return ''
    if q['state'] == 'done':
        state = TEXT('repeat-question.answered', answer=" ".join((q.get("result") or "").split())[:200])
        todo = TEXT('repeat-question.act')
    else:
        state = TEXT('repeat-question.open')
        todo = TEXT('repeat-question.wait', id=q["id"])
    return TEXT('repeat-question', id=q["id"], title=q["title"], state=state, todo=todo)


def _precheck_gate():
    """R240: `ab done` runs the precheck itself; never fails the command on an error of its own."""
    try:
        from .precheck import gate
        return gate()
    except Exception as e:
        print(TEXT('precheck.broken', err=f'{e!r}'), file=sys.stderr)
        return None


def _restart_waits_now(b, a):
    """Board R331: a `restart:<proc>` wait whose commit the running daemon / console already loaded is met at
    once (the restart came before the wait). Needs --commit; never fails the wait."""
    if not a.commit or os.path.basename(b.root) != '_board':
        return
    try:
        b.check_restarts()      # R14784: loaded.check_now on the board service
    except Exception as e:
        print(TEXT('restart-check.broken', err=f'{e!r}'), file=sys.stderr)


def cancel_hint(items, item_id):
    """R7525 = A: after `ab cancel`, the open cards its --after still holds (a cancelled question to the user
    holds none: they start as if it were answered)."""
    held = waiting_on(items, item_id)
    if not held:
        return ''
    lines = '\n'.join(f'  {i["id"]} -> {i["to"]}: {i["title"]}' for i in held)
    return TEXT('cancel.held', n=len(held), id=item_id, rows=lines)


def _out(a, ev, text):
    print(json.dumps(ev, ensure_ascii=False) if a.json else text)
    return 0
