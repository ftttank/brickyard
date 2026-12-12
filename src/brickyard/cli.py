"""`ab`: the agent-side protocol. Any agent that can run a command can use it.

`ab proc add|rm|list` registers background processes the calling instance started
(`<family>/_status/<workload>/<instance>.procs.json`, see brickyard/procs.py).

Exit codes: 0 ok, 2 usage / identity missing, 3 conflict (CAS lost), 4 not found / not allowed.
"""
import argparse
import hashlib
import json
import os
import re
import sys

from . import gittrack, identity
from .board_overlap import overlap_hint, parse_touches
from .board import (DEFAULT_LEASE_S, HUMAN, KINDS, OLD_KINDS, Board, BoardError, answer_left_in_note, delete_words, knowledge_missing, late_user_notes,
                    bundled_options, claim_questions, full_answer, parse_option,
                    conclusion_problem, family_board, records_in_answer, split_family_id,
                    fields_text,
                    is_discuss, waiting_on)
from .inbox import compute
from .itemview import item_lines
from .thread_context import checklist_missing

REWRITE_HELP = ('R6617: a card that waited and came back shows its earlier results as `given` (the user has read them); '
                'the fields file then holds only what is new and the board puts the given text in front. Pass '
                '--rewrite when the conclusion itself changed: the file is then the whole result and replaces the '
                'given text')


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
        raise BoardError(f'bad duration {s!r} (use e.g. 5m, 40m, 2h)') from None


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
    s.add_argument('--fields-file', metavar='PATH', help='R9109-2 (required): the result as one JSON object '
                   'of fields (conclusion, explain, basis, checklist, dropped, changes, recheck, knowledge; the '
                   'brief\'s "Handing in the result" and result_schema.json say what goes in each)')


def _field_refusal(b, cmd, field, why):
    """R6802: one field of the result is refused: say why, then what the brief says about that field and no
    other (the start skill `start-fields`, actionrules.field_text). `field`: a key of result_schema.json."""
    from . import actionrules
    from .knowledge import write_pointer
    plan = os.path.dirname(os.path.abspath(b.root))
    values = {'ab': 'ab'}
    if field == 'knowledge':
        values['knowledge-pointer'] = write_pointer(plan, os.environ.get('AB_PLAN_LINT') or None)
    return BoardError(f'not {cmd}: {why}\nThis field: {actionrules.field_text(field, values)}')


def _read_fields_file(b, a):
    """R9109-2: --fields-file -> a.fields (in result_schema order), a.conclusion, a.has_checklist and the
    explain text, after result_schema.validate; a refusal names the first wrong JSON path and prints what the
    brief says of that field."""
    from . import causegate, result_schema
    from .board_text import norm_fields
    if not a.fields_file:      # checked here, not by argparse: an old --result is then named as unknown first
        raise BoardError(f'not {a.cmd}: --fields-file <path> is required (the result as one JSON file, R9109-2)')
    try:
        data = result_schema.read(a.fields_file)
    except ValueError as e:
        raise BoardError(f'not {a.cmd}: --fields-file: {e}') from None
    bad = result_schema.validate(data)
    if bad:
        path, why = bad[0]
        top = re.match(r'[a-z]+', path)
        more = f' ({len(bad) - 1} more: ' + ', '.join(p for p, _ in bad[1:6]) + ')' if len(bad) > 1 else ''
        msg = f'{path} {why}{more} (R9109-2).'
        if top and top.group(0) in result_schema.keys():
            raise _field_refusal(b, a.cmd, top.group(0), msg)
        raise BoardError(f'not {a.cmd}: {msg}')
    f = norm_fields(data)
    for k in ('conclusion', 'explain', 'changes', 'recheck', 'knowledge'):
        f[k] = f[k].strip()
    f['recheck'], f['knowledge'] = ' '.join(f['recheck'].split()), ' '.join(f['knowledge'].split())
    f['basis'] = [dict({'fact': x['fact'].strip(), 'from': x['from'].strip()},
                       **({'overturns': x['overturns'].strip()} if x.get('overturns') else {})) for x in f['basis']]
    f['checklist'] = [dict({k: c[k].strip() for k in ('id', 'what')}, after=list(c.get('after') or []),
                           **({'decided': [x.strip() for x in c['decided']]} if c.get('decided') else {}),
                           cause=causegate.clean(c['cause'], names=False))     # R12148-3 (validate checked it)
                      for c in f['checklist']]
    f['dropped'] = [{'id': d['id'].strip(), 'why': d['why'].strip()} for d in f['dropped']]
    a.fields, a.conclusion, a.has_checklist = f, f['conclusion'], 'checklist' in data
    return f['explain']


def _parser():
    p = argparse.ArgumentParser(prog='ab', description='Work board addressed to workload names.')
    p.add_argument('--board', help='board directory (default: $AB_BOARD or derived from the plan dir)')
    p.add_argument('--as', dest='workload', help='my workload name (default: $AB_WORKLOAD or plan dir)')
    p.add_argument('--instance', help='my instance id (default: $AB_INSTANCE or config instance_env)')
    p.add_argument('--json', action='store_true', help='machine-readable output')
    sub = p.add_subparsers(dest='cmd', required=True)

    s = sub.add_parser('init', help='create the board directory')
    s = sub.add_parser('whoami')
    s = sub.add_parser('post', help='post an item to a workload (or * for all)')
    s.add_argument('--to', required=True)
    # R3954: the old word `change` is accepted here only so Board.post can say what it was renamed to
    s.add_argument('--kind', default='request', choices=list(KINDS) + list(OLD_KINDS), metavar='{' + ','.join(KINDS) + '}',
                   help='request / incident = work someone does (the daemon starts a worker); changed = FYI that '
                        'you already changed something; decision / report / notice = FYI; FYI kinds are never worked')
    s.add_argument('--title', required=True)
    s.add_argument('--body', default='')
    s.add_argument('--body-file')
    s.add_argument('--after', default='', help='comma-separated ids this depends on')
    s.add_argument('--touches', metavar='PATHS',
                   help='R13205: the repo files this card will change, comma-separated (`-`: no code); default: '
                        'the code paths its title and body name. A live card of the same workload that changes '
                        'one of them takes this one in (not started yet) or holds it until it lands (started)')
    s.add_argument('--ref', action='append', default=[])
    s.add_argument('--urgent', action='store_true', help=argparse.SUPPRESS)   # R885: accepted, ignored (old briefs)
    s.add_argument('--wait', action='store_true', help='you need the result to continue: the done wakes you (if the setup allows)')
    s.add_argument('--type', help='item type, used by the router to pick a handler script')
    s.add_argument('--option', action='append', default=[], metavar='KEY|label|description',
                   help='an answer choice for a question to the user (repeat; the console shows buttons)')
    s.add_argument('--recommend', metavar='KEY', help='the recommended option key')
    s.add_argument('--needs-changes', action='store_true',
                   help='R14079: a question to the user whose every answer means changing code: the console marks '
                        'its answer box "tick Allow changes" (an answer without the tick authorizes nothing)')
    s.add_argument('--parent', metavar='ID', help='the item this one is handed on or split from: the parent stays '
                   'in Active until this is done and shows its result')
    s.add_argument('--origin', metavar='ID', help='posting on another family\'s board: the card on your own '
                   'board that gets this one\'s result as a note when it closes (default: the one you hold)')
    s = sub.add_parser('list')
    s.add_argument('--mine', action='store_true', help='only items addressed to me')
    s.add_argument('--state', default='live', choices=['live', 'open', 'claimed', 'done', 'cancelled', 'all'])
    s.add_argument('--kind', choices=list(KINDS) + list(OLD_KINDS), metavar='{' + ','.join(KINDS) + '}')
    s.add_argument('--type', help='only items of this type (e.g. unblock)')
    s = sub.add_parser('show')
    s.add_argument('id')
    s = sub.add_parser('claim')
    s.add_argument('id')
    s.add_argument('--lease', default=str(DEFAULT_LEASE_S), help='e.g. 30m, 4h (default 4h)')
    s.add_argument('--steal', action='store_true', help='CAS against claimed instead of open (lease-expired takeover is automatic)')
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
    s.add_argument('--no-autocommit', action='store_true',
                   help="leave uncommitted changes alone (they aren't this task's); its commits are still recorded")
    s.add_argument('--rewrite', action='store_true', help=REWRITE_HELP)
    s.add_argument('--after-merge', default='', metavar='STEP',
                   help='R8198: a step that can run only once your branch is merged (rebuild and replace an exe, '
                   'publish): the card shows "delivered, awaiting merge" and, when the merge queue lands the '
                   'branch, the board posts STEP as a new card under it for a fresh instance')
    s = sub.add_parser('wait', help='keep a claimed item in Active: handed on, half done, or merged but waiting '
                       'for a restart; the board marks it done when nothing it waits on is pending')
    s.add_argument('id')
    s.add_argument('--on', action='append', required=True, metavar='WHAT',
                   help='restart:daemon | restart:console | child:<id> | after:<id> | merges:<n> | '
                        'count:board|actions:<n> | children | user (repeatable, or comma-separated). merges:<n> '
                        'is a recheck: it counts from your own branch\'s merge when it has one still to land '
                        '(R2577); a step after the merge is `ab done --after-merge` (R8198)')
    s.add_argument('--count-pattern', metavar='REGEX',
                   help='with --on count:<board|actions>:<n> (R2323): the regex a record must match to count. '
                   'board = title/body/result of board events after the wait; actions = each _runtime/actions.jsonl '
                   'line (as JSON) after the wait. Needs --deadline. The card closes (done) as soon as nothing else '
                   'is pending; once n match (or at the deadline) the daemon posts a new card for a fresh instance '
                   'to judge the data (R2388)')
    _field_args(s)
    s.add_argument('--rewrite', action='store_true', help=REWRITE_HELP)
    s.add_argument('--commit', help='the merged commit(s) that take effect at the restart')
    s.add_argument('--deadline', help='how long to wait at most, e.g. 24h, 30m, 90m: if the conditions are '
                   'still unmet by then the daemon releases the card back to open so a fresh instance '
                   'concludes from what it has. Required with merges:<n> and count: (R2353); other waits have '
                   'none by default')
    s.add_argument('--resume', action='store_true',
                   help='work is left to do once the conditions are met (e.g. re-measure after the restart): put '
                   'the item back to open with the result as the next step, instead of settling it done. With '
                   'restart:<proc> it needs --commit. A children / child: / after: wait always resumes (R601)')
    s.add_argument('--settle', action='store_true',
                   help='gone (R601), accepted and ignored: a children / child: / after: wait always comes back '
                   'to a fresh instance, which writes the user the final answer')
    s = sub.add_parser('wait-deadline', help='set the deadline of a card already waiting (R2353), counted from '
                       'when its wait began, e.g. 3d: past it, still unmet, the card goes back to open')
    s.add_argument('id')
    s.add_argument('duration')
    s = sub.add_parser('note',help='add a line to an item card without changing its state (e.g. a backfilled fact)')
    s.add_argument('id')
    s.add_argument('--text', required=True)
    s.add_argument('--child', metavar='FAMILY:ID', help='R3350: the note is that card\'s result (a hand-made '
                   'post-back of a cross-family card; the console shows "result of FAMILY:ID")')
    s = sub.add_parser('cause', help='R12158: before your card\'s first code edit, record why the code is wrong '
                       '(the five fields) or --not-a-fix and why; until then its code edits are refused. Shown on '
                       'the card word for word with its time')
    s.add_argument('id')
    s.add_argument('--wrong', help='which judgment gives the wrong answer, for what input')
    s.add_argument('--first', help='who first knows the right answer for sure, at which moment')
    s.add_argument('--lost', help='why that answer does not reach the judgment (never kept, deleted, guessed instead)')
    s.add_argument('--delete', help='what the change removes (the guess, special case or fallback it makes unneeded)')
    s.add_argument('--repro', help='a test or command that fails now, and its failing output')
    s.add_argument('--not-a-fix', dest='not_a_fix', metavar='WHY', help='this card fixes nothing wrong (a new '
                   'feature, a change the user asked for): why; instead of the five fields')
    s.add_argument('--confirm', metavar='OUTPUT', help='R12148-3: the plan item this card was posted for carries '
                   'a cause and its repro still fails: its failing output now; takes that cause over, alone')
    s.add_argument('--not-reproduced', dest='not_reproduced', metavar='OUTPUT', help='R12148-3: the plan item\'s '
                   'repro does not fail now: what it shows; with the five fields of the cause found again')
    s = sub.add_parser('recheck', help='R4612: `ab recheck cancel <id> --reason TEXT`: withdraw a closed card\'s '
                       'pending recheck (what it counts can no longer move); notes why and who on the card, '
                       'wakes no worker, posts no recheck card')
    s.add_argument('action', choices=['cancel'])
    s.add_argument('id')
    s.add_argument('--reason', required=True)
    s = sub.add_parser('merge', help='R8746: `ab merge drop <id> --reason TEXT [--by <item>]`: a done card whose '
                       'branch will never land as recorded (merge failed and another card redid the change) stops '
                       'awaiting the merge; notes why, who and the superseding card on it; posts no --after-merge card')
    s.add_argument('action', choices=['drop'])
    s.add_argument('id')
    s.add_argument('--reason', required=True)
    s.add_argument('--by', dest='superseded_by', metavar='ITEM', help='the card that redid or replaced this change')
    s = sub.add_parser('cancel')
    s.add_argument('id')
    s.add_argument('--reason', default='')
    s = sub.add_parser('read', help='mark a decision/notice as read by my workload')
    s.add_argument('id')
    s = sub.add_parser('inbox')
    s.add_argument('--peek', action='store_true', help="don't advance my cursor")
    s.add_argument('--all', action='store_true', help='no line cap')
    s = sub.add_parser('compact', help='R133: fold finished items into snapshot.json + archive/ now, the way the '
                       'daemon does every board_compact_every (useful while the family daemon is stopped); nothing '
                       'is deleted')
    s.add_argument('--after', help='fold only items finished longer ago than this (default: policy board_compact_after)')
    s.add_argument('--keep', type=int, help='most recently finished items kept in board.jsonl (default: policy '
                   'board_compact_keep; only the ones the console shows stay)')
    s = sub.add_parser('proc', help='register background processes you started (shown under you in the console)')
    ps = s.add_subparsers(dest='proc_cmd', required=True)
    x = ps.add_parser('add', help='register a process you started and left running')
    x.add_argument('--pid', type=int, required=True)
    x.add_argument('--label', required=True, help='what it is, e.g. "dev server on :5173"')
    x.add_argument('--cmd', dest='cmdline', help='the command line, for the record')
    x.add_argument('--keep', action='store_true',
                   help='R1688: long-running on purpose (a guard, a monitor): listed as long-running, never '
                        'orphaned. Without --on-exit, the one card you hold waits on it (proc:<pid>, R11199) and '
                        'goes back to open when it is gone; holding none, the daemon posts a card then')
    x.add_argument('--on-exit', dest='on_exit',
                   help='with --keep: who gets that card, a workload or "user" (default: your workload); '
                        '"restart" (R1709, needs --cmd): the daemon runs --cmd again in this directory, at most '
                        '3 times an hour, then posts the card to your workload')
    x.add_argument('--log', help='with --keep: a log/status file it writes; its last lines go on the card')
    x = ps.add_parser('rm', help='forget a registered process (it ended, or you stopped it)')
    x.add_argument('--pid', type=int, required=True)
    ps.add_parser('list', help='my registered processes and whether they still run')
    s = sub.add_parser('adapter', help='agent backend adapters (R2857): `ab adapter list | use <name> '
                       '[--option k=v] | add <folder>` (adapters/<vendor>/adapter.json)')
    asub = s.add_subparsers(dest='adapter_cmd', required=True)
    x = asub.add_parser('list', help='discovered adapters and the one policy.json selects')
    x.add_argument('--repo', help='the brickyard repo whose adapters/ to scan (default: this install)')
    x = asub.add_parser('use', help='point policy.json runtime at an adapter (keeps the rest of policy.json)')
    x.add_argument('name', help='adapter folder or manifest name')
    x.add_argument('--option', action='append', default=[], metavar='KEY=VALUE',
                   help='override a manifest default option (repeat; value is JSON when it parses)')
    x.add_argument('--repo', help='the brickyard repo whose adapters/ to scan (default: this install)')
    x = asub.add_parser('add', help='copy an external adapter folder into adapters/ so it is discoverable')
    x.add_argument('folder', help='path to an external adapter folder (with an adapter.json)')
    x.add_argument('--name', help='folder name to register it under (default: the manifest name)')
    x.add_argument('--repo', help='the brickyard repo whose adapters/ to copy into (default: this install)')
    x.add_argument('--force', action='store_true', help='overwrite an existing adapter of that name')
    s = sub.add_parser('plan', help='plan files (R1519, R1521, R1536): '
                       '`ab plan lint|archive|show|run|reflect|knowledge|init|adopt <plan_dir>` (docs/plan.md)', add_help=False)
    s.add_argument('rest', nargs=argparse.REMAINDER)
    s = sub.add_parser('precheck', help='R2222: a few-second check of your worktree before `ab done` / `ab wait`: '
                       'repo-wide guard tests, the tests for what changed, node --check on changed .js '
                       '(`ab precheck [--repo DIR] [--base BRANCH] [--list]`)', add_help=False)
    s.add_argument('rest', nargs=argparse.REMAINDER)
    s = sub.add_parser('rules', help='R574: the just-in-time skill (rules) for one moment of work: '
                       '`ab rules <topic>` (no topic: the list)', add_help=False)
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
        # R14079: an unauthorized asker's question that may mean code changes: say when to mark it --needs-changes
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
        raise BoardError(
            f'`{to}` is another plan family, not a workload of this one ({", ".join(names) or "none"}): an item '
            f'posted here is never claimed (no cross-family forwarding). Post it on that family\'s board: '
            f'`ab --board "{other}" --as {wl} post --to <a workload of {to}, usually {to}> ...` (same ab '
            'command, only --board changed; no --parent/--after there, that board has none of your ids). '
            'Then write "handed to <family> R<id>" in your item\'s explain and close it normally; when that '
            'card closes, its result is noted back on the item you hold here (R3350; --origin <id> picks another).')
    return (f'`{to}` is not a workload in this family\'s Workloads spec ({", ".join(names) or "none"}): nobody '
            'will claim it. Cancel it (`ab cancel <id> --reason ...`) unless that workload is being added.')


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
            raise BoardError(f'--origin {given}: no board of `{wl}` at {own}')
        return None
    items = Board(own).fold()
    if given:
        if given not in items:
            raise BoardError(f'--origin {given}: no such card on {own}')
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
    if not parent:
        held = [i for i, it in items.items() if inst and it.get('state') == 'claimed'
                and it.get('instance') == inst and i != new_id]
        return actionrules.posted('split', {'no-parent': bool(held)}, {'new-id': new_id, 'held': ', '.join(held)})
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
    if os.environ.get('AB_REMOTE') and not (pre is not None and argv[pre] in ('plan', 'code', 'rules', 'precheck')):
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
        print('ab: no board (pass --board, set AB_BOARD, or arm a plan)', file=sys.stderr)
        return 2
    b = Board(who['board'])
    wl, inst = who['workload'], who['instance']
    if a.cmd == 'proc':
        return _proc(a, who)
    if a.cmd == 'publish':                         # R1464: the one way an instance pushes (checks in publish.py)
        from .publish import main as publish_main
        return publish_main(a, who)
    needs_wl = a.cmd in ('post', 'claim', 'read', 'inbox') or (a.cmd == 'list' and a.mine)
    if needs_wl and not wl:
        print('ab: unknown workload (pass --as or set AB_WORKLOAD)', file=sys.stderr)
        return 2
    if a.cmd in ('claim', 'renew', 'release', 'done', 'wait') and not inst:
        print('ab: unknown instance id (pass --instance or set AB_INSTANCE)', file=sys.stderr)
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
                raise BoardError('compaction is off (policy board_compact_after is empty); pass --after, e.g. 1d')
            res = b.compact(keep_s, keep_n=keep_n)
            return _out(a, res, f'folded {res["items"]} item(s), moved {res["events"]} event(s) to archive/; '
                                f'{res["kept"]} event(s) left in board.jsonl')
        if a.cmd not in ('show', 'list', 'inbox') and b.exists():
            b.touch(inst)   # any write by an instance renews its leases; never creates a board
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
                        touches=parse_touches(a.touches), needs_changes=a.needs_changes)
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
            head = f'claimed {a.id}' + (f' (git: {ev["git_error"]})' if ev.get('git_error') else '')
            if not a.json:   # R240: the item itself, so no `ab show` is needed after a claim
                items = b.fold()
                if a.id in items:
                    head += '\n' + '\n'.join(item_lines(items[a.id], items))
            return _out(a, ev, head)
        if a.cmd == 'renew':
            return _out(a, b.renew(a.id, inst), f'renewed {a.id}')
        if a.cmd == 'release':
            return _out(a, b.release(a.id, inst), f'released {a.id}')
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
                    'is missing: a Plan card hands in what the user has settled, or `[]` when nothing is yet')
                if bad:
                    raise _field_refusal(b, a.cmd, 'checklist', f'checklist {bad} (R8584).')
                if folded.get(a.id):     # R8586: the nearest list it builds on: each item copied or dropped
                    bad = checklist_missing(folded[a.id], folded, a.fields)
                    if bad:
                        raise _field_refusal(b, a.cmd, 'checklist', f'checklist {bad} (R8586).')
                labels, names = records_in_answer(a.conclusion + '\n' + answer, b.fold().get(a.id) or {})
                if labels:
                    own = [k for k in labels if k != 'details']
                    raise _field_refusal(b, a.cmd, 'explain', (
                        'explain has a line labelled ' + ' / '.join(labels) + ': '
                        + ('pass that text in ' + ', '.join({'sources': 'basis[].from'}.get(k, k) for k in own)
                           + ' instead, without the label'
                           if own else 'the details block is written by the board from the other fields')
                        + ' (R6802).'))
                if names:
                    raise _field_refusal(b, a.cmd, 'explain', (
                        f'explain names {len(names)} thing(s) that only someone who has read the code '
                        'can place: ' + ', '.join(names[:8]) + (', …' if len(names) > 8 else '') + ' (R6802).'))
                from .board_text import body_repeats_problem     # R8590: no retelling of conclusion / checklist
                bad = body_repeats_problem(a.conclusion, answer, a.fields['checklist'])
                if bad:
                    raise _field_refusal(b, a.cmd, 'explain', f'explain {bad} (R8590).')
            late = late_user_notes(b.fold().get(a.id) or {}, a.result)
            if late:
                raise BoardError(
                    f'not done: the user added {len(late)} note(s) to {a.id} after it was claimed that your explain '
                    'does not answer (R532). Say how you handled each one in explain, one line per note starting '
                    '"note <n>: " (done / not done and why):\n'
                    + '\n'.join(f'  note {n["seq"]}: {" ".join(n["text"].split())[:300]}' for n in late))
            # R6617: a card with `given` text: the result is that text + this round's, and the answer checks judge
            # the whole (the knowledge line stays per round: what this round taught)
            whole = full_answer(b.fold().get(a.id) or {}, a.result, a.rewrite)
            left = answer_left_in_note(b.fold().get(a.id) or {}, whole)
            if left:
                raise BoardError(
                    f'not {a.cmd}: explain points to a note instead of holding the answer (R2630). The user reads '
                    'the result (the console, the parent\'s children list, a Quote); notes do not show there, so an '
                    'answer left only in a note is lost to them. Write the answer itself into explain (shorten it '
                    'if you like) and drop the pointer. The note(s) it points to:\n'
                    + '\n'.join(f'  note {n["seq"]}: {" ".join(n["text"].split())[:300]}…' for n in left))
            fp = knowledge_missing(b.root, a.fields['knowledge'])     # R9109-3: the field itself
            if fp and os.path.isdir(fp):
                e = _field_refusal(b, a.cmd, 'knowledge', (
                    f'knowledge names no entry under {fp} (R1025/R1351); "none" when the item taught nothing new. '
                    'An entry reconcile marked stale does not count until it is re-checked and stamped (R2155).'))
                raise BoardError(str(e) + _nearest_note(os.path.dirname(fp), b.fold().get(a.id), a.result))
            if fp:
                raise _field_refusal(b, a.cmd, 'knowledge', 'knowledge is empty (R1025).')
            from .turnaudit import current_turn, gate
            why = gate((current_turn(b.root, inst) or {}).get('pytest') or [], a.result)
            if why:
                raise BoardError(f'not done: {why} (R315/R532: the tests you ran this turn must end with 0 '
                                 'failures; the full suite is run by the merge queue, not by you)')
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
                raise BoardError(f'no item {a.id}')
            deadline_s = _duration(a.deadline) if a.deadline else None
            on = [x.strip() for v in a.on for x in v.split(',') if x.strip()]
            dep = dependency_waits(on)
            if dep and not a.commit and any(x.startswith('restart:') for x in on):
                raise BoardError(f'--on {",".join(dep)} brings the item back to a fresh instance once met (R601), '
                                 'so the restart:<proc> next to it needs --commit <sha> (the change the restart '
                                 'must load), else any unrelated restart would count (R212)')
            # R2708: record this claim's commits like `ab done` does: a task delivered by a wait (merges:,
            # restart:) is settled to done by the board, which has no commits of its own, so Rewind found none
            it0 = items[a.id]
            mine = it0['state'] == 'claimed' and it0['instance'] == inst
            if 'user' in on and mine and not claim_questions(items, it0):
                raise BoardError(_USER_WAIT_NO_CARD.format(id=a.id))
            extra = gittrack.at_done(it0, autocommit_left=not getattr(a, 'no_autocommit', False),
                                     shared=gittrack.shared_repos(items, it0)) if mine else {}
            merge = gittrack.merge_record(extra.get('commits'))      # R8198: shown once the card closes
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
                return _out(a, ev, f'{a.id} waits on {left}' + (
                    '; once met it goes back to open and a fresh instance reads the results and writes the user '
                    'the final answer (R601)' if (dep or a.count_pattern) else ''))
            if it['state'] == 'open':
                return _out(a, ev, f'{a.id} met already: back to open for the next step')
            if it.get('recheck'):     # R2388
                return _out(a, ev, f'{a.id} closed: done. Its recheck ({", ".join(it["recheck"]["on"])}) runs on '
                                   'as a daemon monitor (console: Monitors); once the count is reached, or at the '
                                   'deadline, the daemon posts a new card for a fresh worker to conclude')
            return _out(a, ev, f'{a.id} settled: done')
        if a.cmd == 'note':
            return _out(a, b.note(a.id, a.text, wl, inst, child=a.child), f'noted on {a.id}')
        if a.cmd == 'cause':
            c = {k: getattr(a, k) for k in ('wrong', 'first', 'lost', 'delete', 'repro', 'not_a_fix', 'confirm',
                                            'not_reproduced')}
            return _out(a, b.record_cause(a.id, c, wl, inst),
                        f'{a.id}: cause recorded (shown on the card with its time); its code edits are open now')
        if a.cmd == 'recheck':
            return _out(a, b.cancel_recheck(a.id, a.reason, wl, inst),
                        f'{a.id}: recheck cancelled; noted on the card (no recheck card will be posted)')
        if a.cmd == 'merge':
            return _out(a, b.drop_merge(a.id, a.reason, wl, inst, superseded_by=a.superseded_by),
                        f'{a.id}: merge dropped; no longer awaiting a merge (noted on the card)')
        if a.cmd == 'wait-deadline':
            return _out(a, b.wait_deadline(a.id, _duration(a.duration), wl),
                        f'{a.id}: wait deadline {a.duration} from when it began waiting')
        if a.cmd == 'done':
            items = b.fold()
            it = items.get(a.id)
            if it is None:
                raise BoardError(f'no item {a.id}')
            mine = it['state'] == 'claimed' and it['instance'] == inst
            extra = gittrack.at_done(it, autocommit_left=not a.no_autocommit,
                                     shared=gittrack.shared_repos(items, it)) if mine else {}
            merge = gittrack.merge_record(extra.get('commits'))      # R8198
            if merge:
                extra = dict(extra, merge=merge)
            step = (a.after_merge or '').strip()
            if step and not merge:
                raise BoardError('--after-merge: nothing of this item waits for the merge queue (no commit of it on '
                                 'your worktree branch), so the change is live already: do that step now, then '
                                 '`ab done` (R8198)')
            if step:
                extra = dict(extra, after_merge=step)
            if a.rewrite:          # R6617
                extra = dict(extra, rewrite=True)
            from .control.knowstale import unnamed_entries
            left = unnamed_entries(it, a.fields)
            if left and not a.force:    # R13311-1: a review names every entry it lists, like a plan checklist
                raise BoardError(f'{a.id} lists {len(left)} knowledge entr{"y" if len(left) == 1 else "ies"} the '
                                 f'result does not name: {", ".join(left)}. Write one line per listed entry, its '
                                 'file name first: `<file>: keep | rewrite | delete — <reason>` (R13311-1)')
            extra = dict(extra, fields=a.fields)     # R9109-1 (R6927, R7936, R8584: all in the fields)
            ev = b.done(a.id, inst, None, a.force, extra)
            n = sum(len(c) for c in (ev.get('commits') or {}).values())
            note = f' ({n} commit{"s" * (n != 1)} recorded)' if 'commits' in ev else ''
            if ev.get('merge'):     # R8198
                note += ('; delivered, awaiting merge: the board marks it merged when the merge queue lands your '
                         'branch' + ('; then it posts your --after-merge step as a new card under it'
                                     if ev.get('after_merge') else ''))
            return _out(a, ev, f'done {a.id}{note}' + (f' (git: {ev["git_error"]})' if ev.get('git_error') else ''))
        if a.cmd == 'cancel':
            ev = b.cancel(a.id, inst, a.reason)
            return _out(a, ev, f'cancelled {a.id}' + cancel_hint(b.fold(), a.id))
        if a.cmd == 'read':
            return _out(a, b.read(a.id, wl, inst), f'read {a.id}')
        if a.cmd == 'show':
            fam, cid = split_family_id(a.id)   # R13077: `<family>:R12` is a card on that family's board
            sb = b if fam is None else Board(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(b.root))),
                                                          fam, '_board'))
            if fam is not None and not sb.exists():
                raise BoardError(f'no board for family {fam} at {sb.root}')
            items = sb.fold()
            it = items.get(cid)
            if not it:
                raise BoardError(f'no item {a.id}')
            if a.json:
                print(json.dumps(it, ensure_ascii=False))
            else:
                print('\n'.join(item_lines(it, items)))
            return 0
        if a.cmd == 'list':
            items = sorted(b.fold().values(), key=lambda i: i['seq'])
            sel = []
            for it in items:
                if a.mine and it['to'] not in (wl, '*'):
                    continue
                if a.kind and it['kind'] != OLD_KINDS.get(a.kind, a.kind):
                    continue
                if a.type and it.get('type') != a.type:
                    continue
                if a.state == 'live' and it['state'] not in ('open', 'claimed'):
                    continue
                if a.state not in ('live', 'all') and it['state'] != a.state:
                    continue
                sel.append(it)
            if a.json:
                print(json.dumps(sel, ensure_ascii=False))
            else:
                for it in sel:
                    holder = f' [{it["by"]}]' if it['state'] == 'claimed' else ''
                    if it.get('waiting'):
                        holder += f' waiting on {", ".join(it["waiting"]["pending"]) or "nothing"}'
                    print(f'{it["id"]:>6} {it["kind"]:<8} {it["from"]}->{it["to"]} {it["state"]}{holder}: {it["title"]}')
            return 0
        if a.cmd == 'inbox':
            lines, stats = compute(b, wl, inst, advance=not a.peek, max_lines=10 ** 6 if a.all else 12,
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


def _proc_wait(who, inst, a):
    """R11199 (R11172): `ab proc add --keep` by an instance holding exactly one card that waits on nothing puts
    that card on `proc:<pid>` (a resume wait): the process ending gives the card back, not a new card next to it
    nobody can close (R630). -> the card id, or None (no such card: the old card on exit stays)."""
    b = Board(who['board'])
    mine = [it for it in b.fold().values()
            if it['state'] == 'claimed' and it.get('instance') == inst and not it.get('waiting')]
    if len(mine) != 1:
        return None
    try:
        b.wait(mine[0]['id'], inst, [f'proc:{a.pid}'],
               f'长进程 {a.label or a.pid}（pid {a.pid}）结束后接着做：读它的结果和日志，收尾。')
    except BoardError:
        return None
    return mine[0]['id']


def _proc(a, who):
    """`ab proc add|rm|list`: `<family>/_status/<workload>/<instance>.procs.json` of the calling instance."""
    from . import procs
    wl, inst = who['workload'], who['instance']
    if not wl or not inst:
        print('ab: proc needs your workload and instance id (--as / --instance, or AB_WORKLOAD / AB_INSTANCE)',
              file=sys.stderr)
        return 2
    fdir = os.path.dirname(os.path.abspath(who['board']))
    if a.proc_cmd == 'add':
        if a.pid <= 0 or procs.pid_alive(a.pid) is False:
            print(f'ab: no running process {a.pid}', file=sys.stderr)
            return 4
        if (a.on_exit or a.log) and not a.keep:
            print('ab: --on-exit / --log go with --keep', file=sys.stderr)
            return 2
        if a.on_exit == procs.RESTART and not a.cmdline:
            print('ab: --on-exit restart needs --cmd (the command the daemon runs again)', file=sys.stderr)
            return 2
        e = procs.add_proc(fdir, wl, inst, a.pid, a.label, a.cmdline, keep=a.keep, on_exit=a.on_exit, log=a.log)
        gone = (f'the daemon restarts it when it is gone (in {e.get("cwd")}, at most {procs.RESTART_MAX} times an '
                f'hour, then a card to {wl})' if a.on_exit == procs.RESTART
                else f'its exit is reported to {a.on_exit or wl}')
        held = _proc_wait(who, inst, a) if a.keep and not a.on_exit else None
        if held:
            gone = (f'{held} now waits on it (proc:{a.pid}): when it exits, {held} goes back to open with its run '
                    f'time and log tail, and whoever claims it next finishes the work (R11199)')
        return _out(a, e, f'registered pid {a.pid} ({a.label}) for {wl}/{inst}'
                    + (f'; long-running, {gone}' if a.keep else ''))
    if a.proc_cmd == 'rm':
        e = procs.remove_proc(fdir, wl, inst, a.pid)
        if e is None:
            print(f'ab: pid {a.pid} is not registered by {wl}/{inst}', file=sys.stderr)
            return 4
        return _out(a, e, f'forgot pid {a.pid} ({e.get("label")})')
    table = procs.ProcTable.read()
    rows = [dict(e, alive=table.alive(e['pid'], e.get('ctime'), e.get('exe'))) for e in procs.read_procs(fdir, wl, inst)]
    if a.json:
        print(json.dumps(rows, ensure_ascii=False))
    for e in [] if a.json else rows:
        print(f'{e["pid"]:>7} {"running" if e["alive"] else "exited ":<7} {"[keep] " if e.get("keep") else ""}'
              f'{e.get("label") or ""}'
              + (f'  [{e["cmd"]}]' if e.get('cmd') else ''))
    return 0


_USER_WAIT_NO_CARD = (
    'not waiting: {id} posted no card to the user in this claim, so a `user` wait has nothing the user can see, '
    'answer or end (R14066-1: such a card sat claimed for good, cse R1853). Post the card first, then wait on it: a '
    'question (`ab post --to user --kind request --ref {id} --title "<one question>" --option …`, then `ab wait {id} '
    '--on after:<its id>`), or a step only the user can run (`ab post --to user --type unblock --parent {id} …`, '
    'then `ab wait {id} --on children`); then end your turn.')


def dependency_waits(on):
    """The `children` / `child:` / `after:` conditions of a wait. R601: such a wait always resumes -- once met
    the item goes back to open for a fresh instance, never straight to done. It is used both for "blocked on a
    prerequisite, not started" (settling that to done dropped the work: cse R219 / R222, R251) and for "my part
    is finished, the rest is split off"; in the second case too somebody has to read what the parts returned
    and tell the user the outcome, and a result written before they ran cannot. (R251 made the instance pick
    --resume or --settle; --settle is now ignored.) restart: / merges: / user waits keep their defaults (done
    means live; a `user` wait is released back to open once answered)."""
    return [x for x in on if x == 'children' or x.startswith(('child:', 'after:'))]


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
        state = f'the user already answered it: "{" ".join((q.get("result") or "").split())[:200]}"'
        todo = ('act on that answer (if the user ticked Allow changes with it, the card is authorized and the '
                'daemon hands it to an instance with a worktree)')
    else:
        state = 'it is still open'
        todo = f'wait for that answer (`ab wait <your card> --on after:{q["id"]}`)'
    return (f'not posted: {q["id"]} ("{q["title"]}") asks nearly the same for the same card and {state} (R6513: '
            f'the user was asked the same thing twice). Do not ask again: {todo}. If yours is a different question, '
            'send the same command again.')


def _precheck_gate():
    """R240: `ab done` runs the precheck itself; never fails the command on an error of its own."""
    try:
        from .precheck import gate
        return gate()
    except Exception as e:
        print(f'(precheck could not run: {e!r})', file=sys.stderr)
        return None


def _restart_waits_now(b, a):
    """Board R331: a `restart:<proc>` wait whose commit the running daemon / console already loaded is met at
    once (the restart came before the wait). Needs --commit; never fails the wait."""
    if not a.commit or os.path.basename(b.root) != '_board':
        return
    try:
        from .daemon.loaded import check_now
        check_now(os.path.dirname(b.root), board=b)
    except Exception as e:
        print(f'(could not check running processes: {e!r})', file=sys.stderr)


def cancel_hint(items, item_id):
    """R7525 = A: after `ab cancel`, the open cards its --after still holds (a cancelled question to the user
    holds none: they start as if it were answered)."""
    held = waiting_on(items, item_id)
    if not held:
        return ''
    lines = '\n'.join(f'  {i["id"]} -> {i["to"]}: {i["title"]}' for i in held)
    return (f'\n{len(held)} open card(s) wait on {item_id} (--after) and will not start now that it is cancelled:\n'
            f'{lines}\nIf they are still wanted, post a card that does the work of {item_id} and repost them '
            'after it, or cancel them too.')


def _out(a, ev, text):
    print(json.dumps(ev, ensure_ascii=False) if a.json else text)
    return 0
