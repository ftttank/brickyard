"""What the daemon hands to instances: the start brief and the one-turn instructions.

R2049: the start brief has no text of its own here. It is the start skills (brickyard/actionrules/start-*/RULE.md,
`trigger: start`), put together by `actionrules.compose`; this module only works out, for one start, the facts
their `if:` lines ask about and the values their bodies name (`_start`). A change of wording is made in the
skill's RULE.md; a new way to cut the brief to the item is a fact here (actionrules.FACTS) plus an `if:` there.
tests/test_briefs.py (Baseline) holds every brief word for word. R2084: the one-turn instructions (wake, rotate,
its flush step) are skills too, the sent skills `daemon-*` (`_sent`).

Neutral: product-specific setup steps come from the runtime (`setup_steps`), command names from
`runtime.tool_cmds()`. Every text stands alone: a fresh instance has no memory of anything else.

R381: the brief is read by every instance at every start, so it stays short. A rule the tools already enforce
gets at most one clause; a rule needed only while doing one thing is a Just-in-time skill of that moment (R574),
named in one line (`start-skills`); a rule that fits only some items goes in by the item the daemon claimed
(R585: the facts `modify`, `answer`, `preclaim`). Why a rule exists is said in the comment next to its text.
"""
import os

from .. import actionrules
from .. import knowhints
from .. import knowledge as kn
from .. import userprefs
from . import worktrees
from .policy import AGENT_CLASSES, agent_rules


def _ab(cmds, board_root, workload):
    return f'{cmds["ab"]} --board "{board_root}" --as {workload}'


def _hb(cmds, board_root, workload):
    return f'{cmds["handoff"]} --board "{board_root}" --as {workload}'


def headless_rules(pol, cmds, board_root, workload, plan_dir, list_asks=True, ab=None, modify='none'):
    """The closing block of every brief (the start skill `start-headless`), as lines. The list of what needs the
    user appears here only when the brief has no sort step of its own (`list_asks`: successors). `modify`: as
    _start has it (R12670-3: a Plan card, 'discuss', asks in its result instead of with a question card)."""
    asks = agent_rules(pol) if list_asks else []
    return actionrules.render('start-headless', {'asks': bool(asks), 'modify': modify},
                              {'ab': ab or _ab(cmds, board_root, workload), 'asks': '; '.join(asks)})[0].split('\n')


# The brief is the only source of the rules a headless instance follows (R111): headless instances read no rules
# file. tests/test_briefs.py checks that every HEADLESS_MUST marker appears in start_brief and peer_brief.
ANSWER_RULE = actionrules.RULES['start-answer']['body']

# R574: plan edits, background processes, refused steps, commit/tests and waiting for an answer are Just-in-time
# skills of their moment; the brief names them in this one line (the start skill `start-skills`).
ACTION_POINTER = actionrules.pointer()

# R6228: no parallel-calls / no-re-Read line (R1422) for every runtime any more; R6750: the parallel half is back,
# for runtimes with `parallel_calls` only (measured fewer calls per message without it, R6694).
HEADLESS_MUST = ('code map',                   # R2802 code-first step
                 'R913',                        # split a big item (R585: R1987 --parent on follow-ups and R2642
                 #                                parallel siblings are printed by `ab post`: test_split_hint_*)
                 "Your item's `modify:` line",  # sort before acting (R843)
                 'R1446',                       # what needs the user
                 #                                R1025 knowledge line: `ab done`/`wait` refuse without it (R2425)
                 '`done` means live',           # R300
                 ANSWER_RULE, ACTION_POINTER)   # R574: R532 tests / R2222 precheck / commit / unblock / proc /
#                                                 ask-dep moved behind ACTION_POINTER (tests: test_action_rules)


def _modify_of(preclaim):
    """R3556: the `modify:` line of the preclaimed item, as itemview.item_lines prints it: 'yes' / 'no' /
    'discuss' (R7652); 'none'
    when the item has no such line or cannot be told (the worker then sorts the item itself)."""
    for ln in (preclaim or {}).get('lines') or []:
        if ln.startswith('---'):          # the body: a `modify:` in the user's text is not the field
            break
        if ln.startswith('modify: '):
            word = ln.split()[1]
            return word if word in ('yes', 'no', 'discuss') else 'none'
    return 'none'


# R585: the user's list of what goes to them ([user] ask_user_for) and the family policy's (require_approval) name
# the same four things. Where both name one, the brief says it once, with the detail of both.
_BOTH = {
    'scope': ('direction', 'it changes the goal, scope or direction (the spec, cancelling a branch of work)'),
    'permissions': ('install', 'widens permissions, or installs or reconfigures tools, hooks or anything under '
                    'the user\'s home config'),
    'irreversible': ('irreversible', 'is irreversible (merging to a shared main branch, and what your system '
                     'prompt calls hard to reverse)'),        # R6228: the runtime's prompt lists the rest
    'money': ('spend_over_budget', 'spends money beyond what the task states (paid runs or purchases: '
              'API/GPU/cloud spend)'),
}


# R6192/R6228: the irreversible item keeps only what is brickyard's own in its bracket, for every runtime (vendor
# CLI prompts say the rest; the own tool loop's system prompt was given it). The item stays: the list means "only
# these go to the user", so dropping it would read as leave to do irreversible things alone.
def needs_user_text(pol):
    """What goes to the user, once: the user's list, each entry widened by the family policy's class for the same
    thing; policy classes the user's list does not name follow in a bracket."""
    classes = [c for c in pol.get('require_approval') or [] if c in AGENT_CLASSES]
    keys = userprefs.load()['ask_user_for']
    merged = {k: t for k, (c, t) in _BOTH.items() if k in keys and c in classes}
    rest = [AGENT_CLASSES[c] for c in classes if c not in {_BOTH[k][0] for k in merged}]
    return userprefs.ask_user_text(texts=merged) + (' (family policy: ' + '; '.join(rest) + ')' if rest else '')


# R2472: no principles step any more (neither [user] principles nor task_plan.md `## Principles`): a judgment a
# tool can see the moment of is a Just-in-time skill given then; the rest was read once at the start and forgotten.


def _start(pol, cmds, setup, family, workload, board_root, plan_dir, handoff=False, preclaim=None,
           answer=None, worktree=None, modify=None, hooks=False, parallel=False):
    """R2049: one start -> (facts, values) for the start skills: what actionrules.FACTS / VALUES list.
    `preclaim`: {'id', 'lines', 'hints'} of the item the daemon claimed (None: a successor or a dry run;
    R7216: a fresh instance is not started without one);
    `answer`: see peer_brief; `worktree`: the arguments of worktrees.brief_parts, when it has one;
    `modify` (R3556): 'yes' / 'no' / 'none' (None = 'none'), see start_brief; `hooks` (R6275): the runtime
    installs the action rules hook (its `action_rule_hooks`); `parallel` (R6750): its `parallel_calls`."""
    full = _ab(cmds, board_root, workload)
    modify = modify or 'none'
    pre = preclaim or {}
    hints = pre.get('hints') or []
    more = pre.get('more') or []        # R3403: titles over the lower bar (knowhints.related)
    line = lambda n, t: f'- {n}' + (f' — {t}' if t else '')
    hint_text = '\n'.join([line(n, t) for n, t in hints]
                          + (['Weaker matches, titles only:'] if more and hints else [])
                          + [line(n, t) for n, t in more])
    asks = agent_rules(pol) if handoff else []      # a fresh worker's sort step lists what needs the user
    know = bool(plan_dir and kn.knowledge_dir(plan_dir))
    facts = {'handoff': bool(handoff), 'preclaim': bool(preclaim),
             'modify': modify,
             # R585: a successor may be acting on an answer
             'answer': bool(handoff) or answer is not False,
             'plan': bool(plan_dir), 'knowledge': know, 'findings': bool(plan_dir) and not know,
             'asks': bool(asks),
             'field': 'brief-plan' if plan_dir else 'brief',    # R6802: start-fields lists every field
             'checklist': modify == 'discuss',                  # R8584: ...and a Plan card's --checklist
             'hints': bool(hints or more), 'hooks': bool(hooks), 'parallel': bool(parallel),
             'stale-hints': any((t or '').endswith(knowhints.STALE_TAG) for _n, t in hints + more)}
    # R3438: `family` may be the family's folder (the daemon passes it, so the family's own skills count)
    values = {'workload': workload, 'family': actionrules.family_name(family), 'ab-full': full,
              # R381: a fresh worker's brief spells the full command (~150 chars) out once; its steps say `ab`
              'ab': full if handoff else 'ab',
              'setup': list(setup),
              'item-id': pre.get('id'),
              # the blank line after the title is the value's own first '\n' (an item without lines ends there)
              'item': ''.join('\n' + ln for ln in pre.get('lines') or []),
              'hints': hint_text,
              'plan': plan_dir, 'needs-user': needs_user_text(pol), 'asks': '; '.join(asks),
              # R9083-2; R11131-1: the card's own knowledge worktree once the daemon made it
              'khome': kn.home(plan_dir, pre.get('id')) if plan_dir else plan_dir,
              # R531: the brief only points at the knowledge writing rules; they arrive when an entry is written
              'knowledge-pointer': (kn.write_pointer(plan_dir, 'ab plan lint' if cmds.get('lint') else None,
                                                     card=pre.get('id'))
                                    if plan_dir else ''),
              'skills': actionrules.skills_named(family)}
    if handoff:     # R2086: what `start-successor` names besides the above (as handoff.successor_brief gives it)
        values['handoff'] = _hb(cmds, board_root, workload)
    if worktree:
        f, v = worktrees.brief_parts(**worktree)
        facts.update(f)
        values.update(v)
    return facts, actionrules.fields_facts_values(facts, values)    # R9109-2: the field lines, from the schema


def start_brief(pol, cmds, setup, family, workload, board_root, plan_dir, has_handoff, preclaim=None,
                worktree=None, modify=None, hooks=False, parallel=False):
    """First turn of a workload instance (fresh start or rotation successor): every start skill that
    is for the family and whose conditions hold.

    Every instance is a peer (R345). A fresh instance does one item, `done`/`wait`, and ends; a rotation
    successor first picks up its predecessor's hand-off (and is given no item).
    `preclaim` (R240, fresh peers only): {'id', 'lines', 'hints'} of the item the daemon claimed for it.
    `worktree`: {'info', 'merge_queue', 'fix'} of the instance's own git worktree (worktrees.brief_parts).
    `modify` (R3556): 'no' when the daemon started it without a worktree for an item that is not authorized
    (a successor has no item lines to read it from); None = the preclaimed item's `modify:` line decides.
    """
    # a successor's steps are `- ` lines: the hand-off's own steps (`start-successor`) are the numbered ones
    rules, this = start_parts(pol, cmds, setup, family, workload, board_root, plan_dir, has_handoff,
                              preclaim=preclaim, worktree=worktree, modify=modify, hooks=hooks,
                              parallel=parallel)
    return rules + '\n\n' + this if rules and this else rules or this


# R4334: the start skills before this `order` are the rules (the same for every item of a kind); from it on come
# the parts of this one start: the item, its knowledge hints, the worktree. A runtime that can take a system
# prompt (`system_prompt_file`) gets the rules there, in the 1-hour cache prefix every instance shares, and
# only the rest as the first message; start_brief is both joined, as before.
ITEM_ORDER = 260


def start_parts(pol, cmds, setup, family, workload, board_root, plan_dir, has_handoff, preclaim=None,
                worktree=None, modify=None, hooks=False, parallel=False):
    """start_brief cut in two -> (rules, this start): `rules` names no item, worktree or hint, so instances
    of one family, workload and item kind get it word for word; start_brief == rules + '\\n\\n' + this start
    (this start may be '')."""
    if has_handoff:
        preclaim = None
    told = bool(preclaim) and not preclaim.get('full')
    facts, values = _start(pol, cmds, setup, family, workload, board_root, plan_dir, handoff=has_handoff,
                           preclaim=preclaim,
                           answer=preclaim.get('answers') if told else None, worktree=worktree,
                           modify=modify or _modify_of(preclaim), hooks=hooks, parallel=parallel)
    rs = actionrules.rules_of(family)
    head = [k for k, r in rs.items() if r['start'] and r['order'] < ITEM_ORDER]
    tail = [k for k, r in rs.items() if r['start'] and r['order'] >= ITEM_ORDER]
    return (actionrules.compose(facts, values, family, skills=head, numbered=not has_handoff),
            actionrules.compose(facts, values, family, skills=tail, numbered=not has_handoff))


def peer_brief(pol, cmds, setup, family, workload, board_root, plan_dir, preclaimed=None,
               answer=None, modify=None):
    """The head and the steps of a fresh instance's brief (R345: every instance is a peer, no resident
    role), without the sections start_brief puts after them.
    `preclaimed`: the id of the item the daemon already claimed for it (R240).
    `answer` (R585): whether the item leans on a user's answer (None = unknown, the rule on citing it goes in).
    `modify` (R3556): the item's `modify:` line, 'yes' / 'no' (None = it has none)."""
    facts, values = _start(pol, cmds, setup, family, workload, board_root, plan_dir,
                           preclaim={'id': preclaimed} if preclaimed else None, answer=answer,
                           modify=modify)
    return actionrules.compose(facts, values, family, skills=[k for k, r in actionrules.rules_of(family).items()
                                                              if r['start'] and r['part'] in ('head', 'step')])


def flush_step(plan_dir, lint=None):
    """What "flush the plan" means for a daemon instance (R725): the board holds the state, not task_plan.md.
    The sent skill `daemon-flush`: step 1 of the rotate message, by the plan's layout."""
    know = bool(plan_dir and kn.knowledge_dir(plan_dir))
    return actionrules.render('daemon-flush',
                              {'plan': bool(plan_dir), 'knowledge': know, 'findings': bool(plan_dir) and not know},
                              {'knowledge-pointer': kn.write_pointer(plan_dir, lint) if know else ''})[0]


def _sent(topic, cmds, board_root, workload, plan_dir, facts=None, **values):
    """R2084: one message to a running instance = the sent skill `topic` (actionrules/<topic>/RULE.md). This
    only works out its values: the ones every message may name (the commands in full, the plan folder, the flush
    step) and the message's own (`values`)."""
    values = dict({'workload': workload, 'plan': plan_dir, 'ab-full': _ab(cmds, board_root, workload),
                   'handoff': _hb(cmds, board_root, workload),
                   'flush': flush_step(plan_dir, cmds.get('lint'))}, **values)
    return actionrules.render(topic, dict({'plan': bool(plan_dir)}, **facts or {}), values)[0]


def wake_text(cmds, board_root, workload, lines, held=()):
    """The daemon's wake message (the sent skill `daemon-wake`); `lines`: what the instance is woken for;
    `held`: the ids of the cards it holds (R11630: the wake is about that card, already claimed for it)."""
    held = list(held)
    return _sent('daemon-wake', cmds, board_root, workload, None,
                 **{'wake-lines': ''.join(f'\n- {x}' for x in lines),
                    'held': (', '.join(held) + (', the cards' if len(held) > 1 else ', the card')
                             if held else 'the card') + ' you hold'})


def rotate_text(cmds, board_root, workload, plan_dir, why):
    """The daemon's rotation message (the sent skill `daemon-rotate`). `why`: the reason it names (the context's
    tokens past rotate_at_tokens, core.over_threshold)."""
    return _sent('daemon-rotate', cmds, board_root, workload, plan_dir, why=why)
