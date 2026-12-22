"""Just-in-time skills (R1853; the code calls them action rules): rules an instance needs only while it does
one particular thing (board R574). Named in the start brief only when a hook gives them (`load`, R1853).
R2049: the start brief itself is skills too, the ones with `trigger: start` (see "Start skills" below).

They used to sit in every start brief (daemon/briefs.py), read at every start by instances that never edit the
plan, start a background process, hit a refusal, change code or ask the user. Now the brief carries one line
(`pointer`) naming the topics, and the text of a topic reaches the instance at that moment.

R4844 (user answers R4848, R4856=A): three kinds, three folders, `<kind>/<topic>/RULE.md`:
  jit/        Just-in-time skills: given at a moment (a hook, `ab post` / `ab done`, a message the daemon or a hook
              sends, a value of other skills, a part of a Reflect card)
  principle/  the start brief (`trigger: start`, the `start-*` skills below)
  playbooks/  Playbooks (`trigger: button`; "manual skills" before R4979, folder manual/, still read): a row of
              the console's Playbooks menu (or `ab plan run <plan> <topic>`) posts one card to the family's
              workload whose body is the playbook (plan.post_manual). Not a runtime's own SKILL.md.
Where a skill sits must match its trigger (`start` only in principle/, `button` only in playbooks/), else load
refuses: so the folders can be read as the kinds. A family's own skills sit in the same three folders under
`<family dir>/skills/`; a topic directly in a family's skills/ (the layout before R4844) is still read, its kind
told from its trigger.

One folder per topic (R1250), `<kind>/<topic>/RULE.md`, holds everything about it:

  front matter  order    place in the brief line and in the page (and which topic comes first when two match a
                         call: both are given, R2183)
                brief    the words the start brief says about it (`pointer`)
                stale_if (every skill, R2342) one line: when the skill stops holding, judged by the skill itself:
                         the feature it describes is gone or changed (name it), the mistake it guards against no
                         longer happens or a tool now refuses it, or the items/knowledge it came from (name them)
                         are contradicted. Reflect checks each one against knowledge/ and the done items, the
                         reverse of turning knowledge into skills (plan.manual_body of `reflect`)
                watch    (every skill, R16904) the code it depends on, as a knowledge entry's `watch:`
                         (`[brickyard:<path>, brickyard:<path>#<symbol>]`; `brickyard` is this repository for every
                         family; a folder counts too), or `none (<why>)`. A commit there that touches a name the
                         skill or this line mentions lists the skill in the next review with its `stale_if`, though
                         its own text did not change (control/memreview.py). Without the line nothing is checked: the
                         tests refuse that for the package's skills, `ab plan lint` warns of it for a family's own
                class    (every skill, R17239) `interface`, `wish` or `habit`, or one `- <class>: <which part>` line per
                         class of a mixed text (promptclass.py): what the review asks of the skill when a model runs
                         that has not run before. Without the line all of it is reviewed then; the tests and
                         `ab plan lint` as for `watch`
                playbook (a product Just-in-time skill only, R18887) the Playbook it belongs to: given only in a
                         family that has that Playbook's button (`applies`; a default-off one its policy
                         `manual_skills` turns on), so a reminder that starts a playbook is off where the playbook is
                pointer  `no`: the brief says them elsewhere, not in the pointer line (knowledge: the step on
                         recording what an item taught, knowledge.write_pointer)
                elsewhere  (pointer no) where the brief or the item says it instead, for the page (`document`)
                when    the moment, in words for the user (console settings page, `document`)
                head     the sentence a runtime hook puts before the text (hook topics only)
                each     `trigger` (hook topics only, R6087): the body is one paragraph per `trigger:` line, in the
                         same order, and the hook gives only the paragraph of the line that matched, once per
                         instance and line (not once per topic): the family skill `denied` the daemon writes
                         (daemon/deniedskill.py), one refused kind of call per line
                trigger  one line per moment that gives it:
                           <PreToolUse|PostToolUse> <Tool,Tool> path <plan-file|knowledge-entry|worktree-knowledge|outside-plan|home-config>
                           <PreToolUse|PostToolUse> <Tool,Tool> command <regex searched in the command>
                           <PreToolUse|PostToolUse> <Tool,Tool> input <tool_input key that is set>
                           ab-post <question|task|part> printed by `ab post` itself (cli.ask_dep_hint / split_hint,
                                                        through `posted`): the body is written like a sent
                                                        skill's, one line per case, and the line that fits the
                                                        post is the one printed (R2187)
                           ab-done <what>               printed by `ab done` / `ab wait` itself, refusing that
                                                        call once (R3054, cli._done_gate): `delete` a user's
                                                        card asking to remove (delete-scope)
                           ab-reflect card              part of the body of a Reflect card, put in when the card
                                                        is posted (R3081: plan.manual_body of `reflect` through
                                                        `reflect_text`; the body as written, lines joined)
                           start                        a piece of the start brief (R2049, below)
                           daemon <wake|rotate>         (part of) a message the daemon sends mid-run (R2084, below)
                           hook <name>                  a message a runtime hook of that name puts together itself
                           value <name>                 not a message: the value `{<name>}` of other skills (R2187)
                           button                       a manual skill (R4844, below)
  body         the text the instance is given (`{plan}` = its plan dir; the values `text` fills in for the
                knowledge topic are listed at `_values`)

Start skills (R2049, the folders `start-*`): the start brief of an instance is these and nothing else. `compose`
puts together, in `order`, every one that is for the family (`applies`) and whose conditions hold; the daemon
(daemon/briefs.py) only works out the facts and the values. Their front matter:

                trigger  `start`, the only line
                brief    a title for the page (they are not named in the pointer line; `when`/`head` not used)
                part     how it is placed: `head` / `section` a paragraph of its own (blank line before),
                         `step` an entry of the list (numbered; `- ` lines in a successor's brief, after the
                         hand-off's own numbered steps), `line` a line right under the paragraph before
                if       conditions that must all hold, one per line: `<fact>`, `no <fact>`, `<fact> a|b`
                         (its value is one of these). The facts are FACTS; one not listed is an error.
  body          `{name}` is a value the daemon fills in (VALUES; filled in one pass, so an item's own text is
                never read as a value); `{if <condition>}…{end}` is kept only when the condition holds. A step
                whose body is one value that is a list (`{setup}`) gives one step per entry.
                R2086: a body line that starts with `#. ` is a numbered step of the body's own (`1. `, `2. `, …,
                start-successor): one per entry when the line is one value that is a list, none when its
                conditions leave it empty.

Sent skills (R2084, `SENT`): the messages an instance is sent while it runs, whole: `daemon-wake`, `daemon-rotate`,
(daemon/briefs.py wake_text / rotate_text), `daemon-flush` (step 1 of the rotate message, its `{flush}`; the pause
message and `daemon-pause` went in R7214), `hook-checkpoint` (the adapter's handoff_hook.py), `hook-plan-guard` (the
reason the adapter's plan_write_guard.py refuses a Write with) and, R2187, the long values other skills name:
`value-knowledge` (knowledge.write_pointer; R7219: one short text, the steps are only in `knowledge`). The sender
works out the facts and the values and calls `render`; the body is written like a start skill's (`{name}`,
`{if …}…{end}`, checked the same way at load). Front matter: `trigger` (`daemon …` / `hook …` / `value …` lines only), `brief` a title for the
page, `when` the moment in words. No `if:` / `part:` (the sender decides when), and none in a family's folder (a
rotation without its text would be a guard switched off). Not in `TOPICS`: `ab rules` and the action rules hook leave them.

Playbooks (R4844 "manual skills", renamed R4979; the folder `playbooks/`): `trigger: button` alone; `button:` the button's label; `brief:` the
title of the card; `default: off` (the package's only): the button shows only in a family that turns it on
(policy `manual_skills`, a list of topics), so a skill only some families need is written once (R8245: the
`page:` key and the Wiki playbook, its only users, were removed; R13016: `audit`, expert's one-command audit, is the package's off one); a family's own manual
skill is always on for it. The body is written like a start skill's (`{name}`, `{if …}…{end}`); plan.post_manual
works out the facts and values (MANUAL_FACTS / MANUAL_VALUES) when it posts the card.

Family skills (R3436/R3438): the skills in this package are for every plan family; a skill only one family needs
lives in that family's plan folder, `<family dir>/skills/<topic>/RULE.md` (maintainer material next to
knowledge/, committed with the plan repo), and is for that family only: where it sits is its scope. So the
package names no family (a `families:` key is refused) and a family changes its own skills without touching the
product. `rules_of(family)` is the product's skills plus the family's own; every caller passes the family as its
folder (an absolute path: `family_dir_of`), a bare name gets the product's skills only. A family skill cannot
share a name with a product skill nor be a sent skill (the sender, not the family, decides what is sent).
`applies(topic, family)` is the one place that decides whether a topic is for a family.

The hook lines are read by the runtime's hook (the adapter's action_rules_hook.py), which also knows what
the path classes mean on this machine. A new topic = a new folder (tests/test_action_rules.py checks each has
all of it). `ab rules <topic>` prints the same text: the way to it for a runtime without hooks, and for an
instance that wants it before the moment. Neutral: no product names here; the hooks live with the adapter.
"""
import os
import re
import sys

from .. import promptclass, promptpack
from ..frontmatter import front_matter    # the repo's one front matter reader (flat keys, `- item` lists)
from ..promptscope import RULES_DIR
from ..prompttext import texts

TEXT = texts(__file__)
RULE_FILE = 'RULE.md'
HOOK_EVENTS = ('PreToolUse', 'PostToolUse')
POST_EVENT = 'ab-post'
DONE_EVENT = 'ab-done'     # R3054: printed by `ab done` / `ab wait` itself, refusing that call once (cli.py)
REFLECT_EVENT = 'ab-reflect'   # R3081: part of a Reflect card's body (plan.manual_body of `reflect`)
START_EVENT = 'start'
BUTTON_EVENT = 'button'    # R4844: a manual skill, posted as a card by a button
SENT_EVENTS = ('daemon', 'hook', 'value')   # R2084: a message put together by the daemon / by a hook of the
#                                             runtime; R2187: `value`, a text that is a value of other skills
TRIGGER_KINDS = ('path', 'command', 'input')
KEYS = ('order', 'brief', 'stale_if', 'watch', 'class', 'pointer', 'elsewhere', 'when', 'head', 'trigger', 'part', 'if',
        'button', 'default', 'input', 'each', 'playbook')
FAMILY_SKILLS = 'skills'    # R3438: <family dir>/skills/<kind>/<topic>/RULE.md, the skills of that family only
KIND_JIT, KIND_PRINCIPLE, KIND_MANUAL = 'jit', 'principle', 'playbooks'
KINDS = (KIND_JIT, KIND_PRINCIPLE, KIND_MANUAL)     # R4844: the three folders, in the settings page's order
# R4979 (user answer R5003=C): the button kind is called Playbook, its folder playbooks/; a folder still named
# manual/ (the name before) is read as playbooks/. "skill" made workers write a runtime's own SKILL.md instead.
OLD_KIND_DIRS = {'manual': KIND_MANUAL}
PARTS = ('head', 'step', 'section', 'line')

# R2049: what a start skill's `if:` (and `{if …}` in its body, or in a sent skill's) may ask about, in words for
# the page. The daemon works them out for each start (daemon/briefs.py, daemon/worktrees.py) and each message it
# sends; a fact it does not give counts as "no".
FACTS = {
    'handoff': 'the worker takes over from one that retired (rolling replace) and starts from its hand-off',
    'preclaim': 'the daemon already claimed the item for the worker',
    'modify': 'the item\'s `modify:` line (R3556, board.may_modify): `yes` (the user authorized changing what '
              'the family maintains), `no` (not authorized: the worker has no worktree), `discuss` (R7652: the '
              'user set the item to Plan (R8385, was Discuss only): settle its acceptance and limits, then the to-dos under them, no worktree, ask for no permission), `prompts` '
              '(R16901: a review reconcile posted, or a card it set off: prompts and their tests only) or `none` '
              '(no such line, or no item was given: the worker sorts the item itself)',
    'answer': 'the item leans on an answer of the user, or that cannot be told',
    'plan': 'the workload has a plan folder',
    'knowledge': 'the plan folder has a knowledge/ folder',
    'asks': 'the family policy names things that need the user, and the brief has no sort step that lists them',
    'hints': 'knowledge entries were found that may bear on the item',
    'stale-hints': 'one of those entries carries a stale mark that still holds (R13998-1: check on use)',
    'hooks': 'the runtime installs the action rules hook, so it gives each Just-in-time skill at its moment '
             '(R6275; a runtime with `action_rule_hooks`)',
    'parallel': 'the runtime can send several tool calls in one message and its brief is to say so (R6750; a '
                'runtime with `parallel_calls`)',
    'field': '(start-fields, R6802) which of the result\'s fields the text is for: `brief` (the start brief: every '
             'field), `brief-plan` (the same, for a workload with a plan folder: the knowledge field too), or one '
             'field\'s key of result_schema.json (`explain`, `basis`, `checklist`, …) when `ab done` / `ab wait` '
             'refuse that field and print its line (`field_text`)',
    'checklist': '(start-fields, R8584) the text lists the `checklist` and `dropped` fields: the item is a Plan card '
                 '(`modify` `discuss`), or `ab done` / `ab wait` refuse that field',
    'worktree': 'the worker has its own git worktree',
    'merge-queue': 'the daemon\'s merge queue lands the branch (policy `merge_queue`)',
    'merge-fix': 'the worktree is that of a branch whose merge failed',
    'findings': '(sent skills, start-successor) the plan folder has no knowledge/ folder: findings go in its '
                'findings.md',
    'pending': '(start-successor) the user asked the retired worker something it did not get to',
    'rules': '(start-successor) coordination rules were given (`handoff brief --rules`)',
    # R2187: what `ab post` works out about the post it just made (ask, split), and the plan guard about the file
    'gate': '(ask) the post is a question to the user with an option that names another option of the card as '
            'something to do on top of its own ("A plus …"): `ab post` refuses it, once for the same options '
            '(R5556, R7094)',
    'unblock': '(ask) the post hands a refused step to the user (`--type unblock`)',
    'question': '(ask) the post is a question to the user',
    'no-option': '(ask) that question has no `--option`',
    'grant': '(ask) that question can authorize changes (the user ticks Allow changes with the answer): the card '
             'it is asked for is not a Plan (R7652)',
    'grant-unmarked': '(ask) that question was posted without `--needs-changes` by a worker whose cards may not '
                      'change code yet: a change is proposed as a checklist (R17955)',
    'discuss': '(ask) the post is a question card asked for a Plan card (R7652): a Plan card asks in its result '
               'instead (R12670-3), so `question` is not set for it',
    'unanswered': '(ask) the post is a task that names questions of this workload the user has not answered, '
                  'without `--after` on them',
    'first-part': '(split) the post is the first item with this `--parent`',
    'later-part': '(split) the post is a later item with this `--parent`',
    'no-parent': '(split) the post has no `--parent` and the worker that posted it holds an item (not `own-plan`)',
    'own-plan': '(split) the post is one of several plan cards the authorized card its worker holds is split into: '
                'no `--parent`, its first `--ref` the round that card Quotes (R16623)',
    'plan-rules': '(hook-plan-guard) the refused file is task_plan.md or progress.md, and the skill `plan` is for '
                  'the family',
}
# ... and the values a start skill's body (or a sent skill's) may name
VALUES = {
    'workload': 'the workload\'s name', 'family': 'the plan family\'s name',
    'ab-full': 'the `ab` command in full, with the board and the workload',
    'ab': '`ab` where the brief spelled the full command out once, else the full command',
    'setup': 'the runtime\'s setup steps, one step each (how to call tools without approval, the user\'s '
             'preferences)',
    'item-id': 'the item\'s id',
    'item': 'a blank line, then the item as `ab show` prints it (with the results of its parent / after / refs)',
    'hints': 'the knowledge entries found for the item, one per line',
    'plan': 'the plan folder',
    'khome': 'the folder that holds knowledge/ and skills/: the knowledge repository `<plan folder>/.brickyard` (R11095-1), '
             'else the plan folder; knowledge git runs here',
    'needs-user': 'what goes to the user first: the user\'s `ask_user_for` list joined with the family policy\'s '
                  '`require_approval`',
    'asks': 'the family policy\'s `require_approval`, in words',
    'knowledge-pointer': 'what to record of what the item taught and where (the plan\'s knowledge/, else '
                         'findings.md): the skill `value-knowledge`',
    'skills': 'the Just-in-time skills a hook gives (a worker without the hook could miss them), by name',
    'result-fields': '(start-fields, R9109-2) one line per field of a result, from result_schema.json '
                     '(result_schema.brief_lines)',
    'pending': 'what the user asked the retired worker', 'rules': 'the coordination rules given',
    'repo': 'the repo', 'worktree': 'the worker\'s worktree', 'branch': 'its branch', 'base': 'the base branch',
    'fix-id': 'the board item of the failed merge',
    # R2084: the values of the sent skills
    'handoff': 'the hand-off command in full, with the board and the workload',
    'flush': 'the flush step: the skill `daemon-flush`',
    # R2187: the values of `value-knowledge`, of what `ab post` prints (ask,
    # split) and of the plan guard's refusal
    'knowledge-cmd': 'the `… plan knowledge` command of the runtime',
    'lint-then': 'the lint step (`<lint command> "<plan>"` until clean, then ), empty when the runtime has no '
                 'lint command',
    'knowledge-brief': 'what the brief says of the skill `knowledge` (its `brief:`)',
    'new-id': 'the id of the item just posted',
    'bundled': 'the options that name another option of the card, each with the words found',
    'questions': 'the unanswered questions the post names, by id', 'after-ids': 'the same ids as `--after` takes them',
    'parent-id': 'the id the post has as `--parent`', 'part-n': 'how many items have that parent now',
    'held': 'the items the worker holds, by id',
    'file': 'the plan file the Write would overwrite',
    'plan-rules': 'the text of the skill `plan`',
    'wake-lines': 'what the worker is woken for, one `- ` line each, each on a new line',
    'pct': 'how full the context is, as a share of the window (`90%`; `high` when it is not known)',
    'threshold': 'the share of the window at which the daemon rotates a worker, a number',
    'why': 'the reason the daemon gives for the rotation',
    'context-k': 'the size of the context in thousands of tokens',
    'limit-k': 'the limit for one task in thousands of tokens',
    'elapsed': 'how long the turn has run (`12m`)', 'expect': 'the time one task is expected to take (`10m`)',
    # R3054: what `ab done` / `ab wait` print (delete-scope)
    'user-words': 'the sentences of the user\'s own words on the card that ask to remove something, quoted',
    # R4844: the values of a manual skill's card (plan.post_manual; also `plan`, `family`, `workload`)
    'skills-src': 'the folder of the brickyard package\'s skills (its jit/, principle/, manual/)',
    'family-skills': 'the folder of the family\'s own skills (<family dir>/skills)',
    'stale-list': 'every skill for the family with its `stale_if:` line, one `- ` line each',
    'reflect-extra': 'the bodies of the family\'s skills with `trigger: ab-reflect card`, one paragraph each',
}
_IF = re.compile(r'\{if ([^{}]+)\}(.*?)\{end\}', re.S)
_VALUE = re.compile(r'\{([a-z][a-z-]*)\}')


def parse_cond(word):
    """One condition (`<fact>` / `no <fact>` / `<fact> a|b`) -> (fact, True | False | (values...))."""
    f = word.split()
    if len(f) == 1 and f[0] in FACTS:
        return f[0], True
    if len(f) == 2 and f[0] == 'no' and f[1] in FACTS:
        return f[1], False
    if len(f) == 2 and f[0] in FACTS and all(f[1].split('|')):
        return f[0], tuple(f[1].split('|'))
    raise ValueError(TEXT('cond.unknown', word=f'{word!r}', facts=", ".join(FACTS)))


def holds(conds, facts):
    """Do all the conditions (as parse_cond gives them) hold for these facts? A fact not given counts as no."""
    return all((str(facts.get(k)) in want) if isinstance(want, tuple) else (bool(facts.get(k)) is want)
               for k, want in conds)


def parse_trigger(line):
    """One `trigger:` line -> (event, tools, kind, arg). `ab-post <what>` -> ('ab-post', (), <what>, '')."""
    f = line.split(None, 3)
    if f in ([START_EVENT], [BUTTON_EVENT]):
        return f[0], (), '', ''
    if f and f[0] in (POST_EVENT, DONE_EVENT, *SENT_EVENTS) and len(f) == 2:
        return f[0], (), f[1], ''
    if f == [REFLECT_EVENT, 'card']:
        return REFLECT_EVENT, (), 'card', ''
    if len(f) == 4 and f[0] in HOOK_EVENTS and f[2] in TRIGGER_KINDS:
        return f[0], tuple(t for t in f[1].split(',') if t), f[2], f[3].strip()
    raise ValueError(TEXT('trigger.unknown', line=f'{line!r}'))


def _rule_files(root):
    """R4844: [(kind folder or None, topic, path)] of every RULE.md under `root`: `<kind>/<topic>/RULE.md`, and
    (kind None) a `<topic>/RULE.md` straight under it, the layout before the three folders. A topic in two places
    is an error (which one a caller is given would depend on the order)."""
    out, seen = [], {}
    for name in sorted(os.listdir(root)):
        d = os.path.join(root, name)
        if (name in KINDS or name in OLD_KIND_DIRS) and not os.path.isfile(os.path.join(d, RULE_FILE)):
            for topic in sorted(os.listdir(d)):
                p = os.path.join(d, topic, RULE_FILE)
                if os.path.isfile(p):
                    out.append((OLD_KIND_DIRS.get(name, name), topic, p))
        elif os.path.isfile(os.path.join(d, RULE_FILE)):
            out.append((None, name, os.path.join(d, RULE_FILE)))
    for _k, topic, p in out:
        if topic in seen:
            raise ValueError(TEXT('files.twice', path=p, topic=topic, other=seen[topic]))
        seen[topic] = p
    return out


def _packed(files):
    """`_rule_files` of the skills in a prompt pack: every one sits in its kind's folder."""
    out = []
    for path in sorted(files):
        kind, _, rest = path.partition('/')
        if kind not in KINDS or rest.count('/') != 1:
            raise ValueError(TEXT('load.no-kind', path=path, kinds=", ".join(KINDS)))
        out.append((kind, rest.split('/')[0], path))
    return out


def load(root=None, family=None, files=None):
    """Every `<kind>/<topic>/RULE.md` under `root` -> {topic: {brief, when, head, triggers, body, order, start,
    part, if, families, kind, button, default, …}}, in `order`. `family` (R3438): `root` is that family's own
    skills folder, so each topic is for it only (`families` = (family,)); else they are the product's, for every
    family (`families` None). R4844: there every skill sits in its kind's folder. R18242: the product's come as
    `files` {`<kind>/<topic>/RULE.md`: text} from the prompt pack, and no folder is read."""
    out = {}
    for kind, name, path in _rule_files(root) if files is None else _packed(files):
        if files is None:
            with open(path, encoding='utf-8') as fh:
                raw = fh.read()
        else:
            raw = files[path]
        fm = front_matter(raw)
        if fm is None:
            raise ValueError(TEXT('load.no-front-matter', path=path))
        if 'families' in fm:    # R3438: the scope is where the file sits, not a key
            raise ValueError(TEXT('load.families', path=path, skills=FAMILY_SKILLS))
        unknown = [k for k in fm if k not in KEYS]
        if unknown:     # a misspelt key would otherwise be dropped
            raise ValueError(TEXT('load.unknown-key', path=path, unknown=", ".join(unknown), keys=", ".join(KEYS)))
        try:
            classes = promptclass.parse(fm.get('class'))
        except ValueError as e:
            raise ValueError(f'{path}: {e}')
        lines = raw.splitlines()
        end = next(i for i in range(1, len(lines)) if lines[i].strip() == '---')
        trig = fm.get('trigger') or []
        triggers = [parse_trigger(t) for t in ([trig] if isinstance(trig, str) else trig)]
        # R1853: only a topic a runtime hook gives can be missed (a runtime without the hook), so only those are
        # named in the start brief; `ab post` prints the ab-post topics on every runtime at that moment.
        hooked = any(t[0] in HOOK_EVENTS for t in triggers)
        body = '\n'.join(lines[end + 1:]).strip()
        start = any(t[0] == START_EVENT for t in triggers)
        conds = fm.get('if') or []
        conds = tuple(parse_cond(c) for c in ([conds] if isinstance(conds, str) else conds))
        sent = any(t[0] in SENT_EVENTS for t in triggers)
        if start and (len(triggers) != 1 or fm.get('part') not in PARTS):
            raise ValueError(TEXT('load.start', path=path, parts=", ".join(PARTS)))
        if not start and (conds or 'part' in fm):
            raise ValueError(TEXT('load.not-start', path=path))
        if sent and (not all(t[0] in SENT_EVENTS for t in triggers) or not fm.get('when')):
            raise ValueError(TEXT('load.sent', path=path))
        if sent and family:
            raise ValueError(TEXT('load.sent-family', path=path))
        # R4844: a manual skill: `trigger: button` alone, a label; the folder says the kind and must match
        manual = any(t[0] == BUTTON_EVENT for t in triggers)
        if manual and (len(triggers) != 1 or not fm.get('button') or not fm.get('brief')):
            raise ValueError(TEXT('load.manual', path=path))
        if not manual and ('button' in fm or 'default' in fm or 'input' in fm):
            raise ValueError(TEXT('load.not-manual', path=path))
        playbook = str(fm.get('playbook') or '').strip()
        if 'playbook' in fm and (not playbook or start or sent or manual or family):
            raise ValueError(TEXT('load.playbook', path=path))
        dflt = str(fm.get('default') or 'on').lower()
        if dflt not in ('on', 'off') or (dflt == 'off' and family):
            raise ValueError(TEXT('load.default', path=path))
        each = str(fm.get('each') or '').strip().lower()
        blocks = [b.strip() for b in re.split(r'\n[ \t]*\n', body) if b.strip()]
        if each and (each != 'trigger' or not triggers or not all(t[0] in HOOK_EVENTS for t in triggers)
                     or len(blocks) != len(triggers)):
            raise ValueError(TEXT('load.each', path=path, lines=len(triggers), paragraphs=len(blocks)))
        want = KIND_PRINCIPLE if start else KIND_MANUAL if manual else KIND_JIT
        if kind is not None and kind != want:
            raise ValueError(TEXT('load.kind', path=path, want=want, kind=kind))
        # R2187: what `ab post` prints is written the same way (R3054: and what `ab done` / `ab wait` print)
        posted = any(t[0] in (POST_EVENT, DONE_EVENT) for t in triggers)
        if start or sent or posted or manual:   # R2049 / R2084: a body with conditions and values; what it asks and names
            #                           is checked
            for cond in _IF.findall(body):
                parse_cond(cond[0])
            rest = _IF.sub(lambda m: m.group(2), body)
            bad = [v for v in _VALUE.findall(rest) if v not in VALUES] + ['{if'] * ('{if ' in rest or '{end}' in rest)
            if bad:
                raise ValueError(TEXT('load.value', path=path, bad=", ".join(bad), values=", ".join(VALUES)))
        out[name] = {'brief': fm.get('brief') or '', 'stale_if': fm.get('stale_if') or '', 'watch': fm.get('watch') or '',
                     'class': classes,
                     'when': fm.get('when') or '', 'head': fm.get('head') or '',
                     'order': int(fm.get('order') or 0),
                     'start': start, 'sent': sent, 'part': fm.get('part') or '', 'if': conds,
                     'kind': want, 'manual': manual, 'button': fm.get('button') or '', 'default': dflt == 'on',
                     # R5103 (user answer R5115): `input:` = the label of an optional text box on the skill's page
                     # (`ab plan run … --text`); what the user types goes at the end of the card (plan.post_manual)
                     'input': str(fm.get('input') or '').strip(),
                     'each': bool(each), 'blocks': blocks if each else [], 'playbook': playbook,
                     'families': (family,) if family else None, 'src': os.path.dirname(path),
                     'pointer': hooked and str(fm.get('pointer') or '').lower() != 'no',
                     'elsewhere': fm.get('elsewhere') or ('' if hooked else
                                                         # for `document`, no instance is given them
                                                         'not in the start brief: the card its button posts'  # not-prompt: the settings page
                                                         if manual else
                                                         'not in the start brief: `ab post` prints it then'),  # not-prompt: the settings page
                     'triggers': triggers, 'body': body}
    return dict(sorted(out.items(), key=lambda kv: (kv[1]['order'], kv[0])))


_HAVE = {'at': None, 'rules': None}


def product():
    """The skills every family shares, as the prompt pack has them now (R18242: a new pack counts from the next call).
    Ones this program cannot read never take the place of the ones it has."""
    pack = promptpack.current()
    at = pack.stamp()
    if _HAVE['rules'] is None or _HAVE['at'] != at:
        try:
            _HAVE['rules'] = load(files=pack.rules())
        except ValueError:
            if _HAVE['rules'] is None:
                raise
        _HAVE['at'] = at
    return _HAVE['rules']


def folder():
    """The folder the product's skills are written in (its jit/, principle/, playbooks/)."""
    return os.path.join(promptpack.ROOT or '', *RULES_DIR.split('/'))


# `actionrules.<NAME>`, worked out when it is asked for (the module's `__getattr__`): the product's skills; the ones for
# one moment of work (`ab rules <topic>`, the hook, `ab post`); the pieces of the start brief; R2084: the messages sent
# to a running instance; the hooks' opening sentences; and texts by name, for the callers that check one (tests)
_LIVE = {
    'RULES': lambda rs: rs,
    'TOPICS': lambda rs: {k: r['brief'] for k, r in rs.items() if not (r['start'] or r['sent'] or r['manual'])},
    'START': lambda rs: tuple(k for k, r in rs.items() if r['start']),
    'SENT': lambda rs: tuple(k for k, r in rs.items() if r['sent']),
    'HEADS': lambda rs: {k: r['head'] for k, r in rs.items() if r['head']},
    'PROC_RULE': lambda rs: rs['proc']['body'],
    'UNBLOCK_RULE': lambda rs: rs['refused']['body'],
    'COMMIT_RULE': lambda rs: rs['commit']['body'].split('\n')[1],      # lines 1/4 (design, merge): nobody checks them
    'TEST_RULE': lambda rs: rs['commit']['body'].split('\n')[2],
}


def __getattr__(name):
    if name in _LIVE:
        return _LIVE[name](product())
    raise AttributeError(f'module {__name__!r} has no attribute {name!r}')


def family_dir(family):
    """R3438: the family's folder when `family` is given as one (an absolute path), else None (a bare name or
    None: only the product's skills are known for it)."""
    return os.path.normpath(str(family)) if family and os.path.isabs(str(family)) else None


def family_name(family):
    """The family's name = its folder name (as daemon.policy.family_name), for a folder or a name; None stays."""
    d = family_dir(family)
    return os.path.basename(d) if d else family


def family_skills_dir(family):
    """`<family dir>/skills`, the family's own skills (R3438), or None for a bare name. R9083-2: under the knowledge
    home (the knowledge repository's `skills`, R11095-1; knowledge.home)."""
    d = family_dir(family)
    if not d:
        return None
    from .. import knowledge as kn
    return os.path.join(kn.home(d), FAMILY_SKILLS)


def rules_of(family=None):
    """R3438: the skills there are for this family: the product's (product) and, when `family` is its folder, the
    ones in `<family dir>/skills/` (each for that family only), in `order`. Read on every call (a hook is one
    process per call; the daemon reads it once per start), so an edit there counts from the next call. A family
    skill named like a product one is an error: which one an instance is given would depend on who asks."""
    src = family_skills_dir(family)
    if not (src and os.path.isdir(src)):
        return product()
    own = load(src, family=family_name(family))
    clash = sorted(set(own) & set(product()))
    if clash:
        raise ValueError(TEXT('rules-of.clash', src=src, clash=", ".join(clash)))
    return dict(sorted({**product(), **own}.items(), key=lambda kv: (kv[1]['order'], kv[0])))


def marker_name(key):
    """The name of the runtime hook's once-per-instance marker file for `key` (`<instance>.<topic>`)."""
    return re.sub(r'[^A-Za-z0-9_.-]', '_', key)[:120] or 'x'


def topics_of(family=None):
    """`TOPICS` for this family: the product's and its own skills for one moment (not start, sent or manual)."""
    return {k: r['brief'] for k, r in rules_of(family).items() if not (r['start'] or r['sent'] or r['manual'])}


def manual_of(family=None, enabled=()):
    """R4844 -> {topic: rule} of the manual skills this family has a button for, in `order`: its own, and the
    package's that are on by default or that `enabled` (policy `manual_skills`) names."""
    on = set(enabled or ())
    rs = rules_of(family)
    return {k: r for k, r in rs.items() if r['manual'] and applies(k, family, rs)
            and (r['families'] is not None or r['default'] or k in on)}


def applies(topic, family, rules=None):
    """R2047: is the topic for this plan family? The one place that decides it. A product topic is for every
    family; a family's own (R3438) only for that family (so not when the family is unknown, None). R18887: a
    skill with `playbook: <topic>` only where that Playbook has a button (manual_of: its policy `manual_skills`
    turned a default-off one on), so a product skill that belongs to a playbook is off with it; a playbook that
    does not exist (yet) counts as off."""
    rs = rules_of(family) if rules is None else rules
    r = rs.get(topic)
    if not (bool(r) and (r['families'] is None or family_name(family) in r['families'])):
        return False
    pb = r.get('playbook')
    if not pb:
        return True
    d = family_dir(family)
    if not d:
        return False
    from ..plan import manual_enabled     # the family's policy (daemon.policy); only for a skill that names one
    return pb in manual_of(d, manual_enabled(d))


def family_dir_of(env=None, board_root=None):
    """R3438: the plan family's folder (absolute), or None when it cannot be told. From `board_root`
    (`<family dir>/_board`) when given, else the instance's $AB_FAMILY_DIR, else $AB_BOARD."""
    env = os.environ if env is None else env
    board = board_root or (None if env.get('AB_FAMILY_DIR') else env.get('AB_BOARD'))
    d = os.path.dirname(os.path.abspath(board)) if board else env.get('AB_FAMILY_DIR')
    return os.path.normpath(os.path.abspath(d)) if d else None


def family_of(env=None, board_root=None):
    """The plan family's name = its folder name (as daemon.policy.family_name), or None when it cannot be told
    (see family_dir_of, which the callers that read skills use)."""
    d = family_dir_of(env, board_root)
    return os.path.basename(d) if d else None


def scope(topic, family=None):
    """The topic's scope in words, for `ab rules`."""
    fams = rules_of(family)[topic]['families']
    return TEXT('scope.all') if fams is None else TEXT('scope.family', names=', '.join(fams))


def by_hook(topic, family=None):
    """Is the topic given by a runtime hook (else `ab post` prints it, on any runtime)?"""
    return any(t[0] in HOOK_EVENTS for t in rules_of(family)[topic]['triggers'])


def hook_triggers(family=None, scoped=False):
    """[(topic, event, tools, kind, arg)] of the hook moments, topics in `order`: every topic that fits a call is
    given the first time, in this order.
    `scoped`: only the topics that apply to `family` (R2047), so a topic of another family never shadows one.
    R3438: `family` as its folder brings its own skills in."""
    rs = rules_of(family)
    return [(k, *t) for k, r in rs.items() for t in r['triggers']
            if t[0] in HOOK_EVENTS and (not scoped or applies(k, family, rs))]



def fill(body, values):
    """`{name}` -> values[name], in one pass (a value's own text is never read as a name); a name that is not
    in `values` stays as written. The one way a body gets its values: `text` for a topic, `render` at start."""
    return _VALUE.sub(lambda m: str(values[m.group(1)]) if m.group(1) in values else m.group(0), body)


def _values(body, plan_dir, lint_cmd):
    """The values a topic's body may name: `{plan}`, and (the knowledge topic does, R1252) `{knowledge-cmd}` the
    `… plan knowledge` command, `{lint-then}` the lint step (empty without a lint command). brickyard.knowledge
    is imported only for a body that names one. (R13568: `{entries-max}` / `{entry-kb}` went with the limits.)"""
    out = {'plan': plan_dir, 'lint-then': ''}
    if '{khome}' in body:
        from .. import knowledge as kn
        out['khome'] = kn.home(plan_dir) if os.path.isabs(plan_dir) else plan_dir
    if '{knowledge-cmd}' in body:
        from .. import knowledge as kn
        out.update({'knowledge-cmd': kn.find_cmd(lint_cmd), 'lint-then': kn.lint_then(plan_dir, lint_cmd)})
    return out


def text(topic, plan_dir=None, lint_cmd=None, family=None, part=None):
    """The rule text of one topic. `lint_cmd`: the runtime's plan lint command ($AB_PLAN_LINT), if it has one.
    `family` (its folder, R3438): where a family's own topic is found. `part` (R6087, an `each: trigger` topic):
    only the paragraph of that trigger line (its index)."""
    plan_dir = plan_dir or '<plan dir>'
    r = rules_of(family)[topic]
    body = r['blocks'][part] if part is not None and r.get('each') else r['body']
    return fill(body, _values(body, plan_dir, lint_cmd))


def render(topic, facts, values, family=None):
    """R2049: one start skill (R2084: or sent skill) for these facts and values -> its texts: one, or one per
    entry when the body is a single value that is a list. `{if …}…{end}` is settled on the body as written,
    before any value goes in. R2086: `#. ` lines are the body's own numbered steps (see "Start skills").
    `family` (its folder, R3438): where a family's own skill is found."""
    body = _IF.sub(lambda m: m.group(2) if holds([parse_cond(m.group(1))], facts) else '',
                   rules_of(family)[topic]['body'])
    one = _VALUE.fullmatch(body)
    if one and isinstance(values.get(one.group(1)), (list, tuple)):
        return [str(v) for v in values[one.group(1)]]
    if not re.search(r'(?m)^#\. ', body):
        return [fill(body, values)]
    out, n = [], 0
    for ln in body.split('\n'):         # split as written: a value's own line breaks never make a step
        if not ln.startswith('#. '):
            out.append(fill(ln, values))
            continue
        one = _VALUE.fullmatch(ln[3:])
        v = values.get(one.group(1)) if one else None
        for s in ([str(x) for x in v] if isinstance(v, (list, tuple)) else [fill(ln[3:], values)] if ln[3:] else []):
            n += 1
            out.append(f'{n}. {s}')
    return ['\n'.join(out)]


def fields_facts_values(facts, values):
    """R9109-2: `values` with `result-fields`, the brief's field lines (result_schema.brief_lines) for these
    facts: the knowledge field for a workload with a plan folder (`field` brief-plan), checklist and dropped for a
    Plan card (`checklist`); a single field's name as `field`: that field's line alone, with its refusal words."""
    from .. import result_schema
    f = facts.get('field')
    only = f if f in result_schema.keys() else None
    return dict(values, **{'result-fields': result_schema.brief_lines(
        {'plan': f == 'brief-plan', 'checklist': bool(facts.get('checklist'))}, values, only)})


def field_text(field, values):
    """R6802: what the start skill `start-fields` says about one field of a result (a key of result_schema.json:
    `explain`, `basis`, `checklist`, …): the line `ab done` / `ab wait` print when they refuse that field, so the
    words at the refusal are the words of the brief. `values`: `ab`, and `knowledge-pointer` for that field."""
    facts = {'field': field, 'checklist': field in ('checklist', 'dropped')}
    return render('start-fields', facts, fields_facts_values(facts, values))[0].strip()


def posted(topic, facts, values):
    """R2187: what `ab post` prints of an `ab-post` topic (ask, split) for the post it just made: the body's one
    line whose condition holds, '' when none does. So the text on the page is the text the instance is given."""
    return ' '.join(ln for ln in render(topic, facts, values)[0].split('\n') if ln.strip())


def reflect_text(family, rules=None):
    """R3081: what the skills with an `ab-reflect card` trigger add to the body of a Reflect card of this plan
    family: the body of each one that is for the family (`applies`), in `order`, as one paragraph each ending in
    a space; '' when there is none. So a family's own direction of reflection is a skill scoped to it, not code
    (R3438: in its own folder, `family` given as that folder)."""
    rules = rules_of(family) if rules is None else rules
    return ''.join(' '.join(ln.strip() for ln in r['body'].split('\n') if ln.strip()) + ' '
                   for k, r in rules.items()
                   if any(t[0] == REFLECT_EVENT for t in r['triggers']) and applies(k, family, rules))


def compose(facts, values, family=None, skills=None, numbered=True):
    """R2049: the start brief: every start skill (of `skills`, default all) that is for the family and whose
    `if:` holds, in `order`, each placed as its `part:` says. `numbered`: steps are `1. …` after a blank line;
    else `- …` lines right under the text before (a successor's brief: the hand-off's own steps are numbered)."""
    out, n = '', 0
    rs = rules_of(family)       # R3438: a family's own start skills too, when `family` is its folder
    start = [k for k, r in rs.items() if r['start']]
    for k in (start if skills is None else [s for s in start if s in skills]):
        r = rs[k]
        if not (applies(k, family, rs) and holds(r['if'], facts)):
            continue
        for t in render(k, facts, values, family):
            sep = '\n\n'
            if r['part'] == 'step':
                n += 1
                t, sep = (f'{n}. {t}', '\n\n' if n == 1 else '\n') if numbered else (f'- {t}', '\n')
            elif r['part'] == 'line':
                sep = '\n'
            out = out + sep + t if out else t
    return out


def skills_named(family=None):
    """The topics the start brief names (`{skills}`): the ones a hook gives that apply to `family` (R2047)."""
    rs = rules_of(family)
    return ', '.join(f'`{k}` ({v})' for k, v in topics_of(family).items()
                     if rs[k]['pointer'] and applies(k, family, rs))


def pointer(family=None):
    """The one brief line that replaces the moved rules (HEADLESS_MUST in briefs.py): the start skill
    `start-skills`. It names only the topics that apply to `family` (R2047; None = the ones for every family)."""
    return render('start-skills', {}, {'skills': skills_named(family)})[0]


def main(argv=None):
    """`ab rules [<topic> ...] [--plan-dir DIR]`: print the rules of the topics (no topic: the list). R17955:
    `checklist` is no topic but prints the form of that result field (and `dropped`), for a card whose brief does not
    list it: only a Plan card's does, the form is long and most cards propose nothing."""
    import argparse
    p = argparse.ArgumentParser(prog='ab rules', description=TEXT('main.what'))
    family = family_dir_of()     # R3438: the family's own skills (<family dir>/skills/) are topics here too
    topics = topics_of(family)
    p.add_argument('topic', nargs='*', help=' | '.join(topics))
    p.add_argument('--plan-dir', dest='plan_dir', help=TEXT('main.plan-dir'))
    a = p.parse_args(argv)
    bad = [t for t in a.topic if t not in topics and t != 'checklist']
    if bad:
        print(TEXT('main.no-topic', bad=", ".join(bad), topics=", ".join(topics)), file=sys.stderr)
        return 2
    rs = rules_of(family)
    if not a.topic:
        print('\n'.join(f'{k}: {v}' + ('' if rs[k]['families'] is None else f' [{scope(k, family)}]')
                        for k, v in topics.items()))
        return 0
    plan = a.plan_dir or os.environ.get('AB_PLAN_DIR') or os.environ.get('AB_FAMILY_DIR')
    plan = plan.replace('\\', '/').rstrip('/') if plan else None

    def one(t):     # R2047/R3438: a family's own topic prints with its scope said first
        if t not in topics:
            return '\n'.join(field_text(f, {'ab': 'ab'}) for f in ('checklist', 'dropped'))
        note = '' if rs[t]['families'] is None else \
            TEXT('main.scope-note', topic=t, scope=scope(t, family), src=rs[t]["src"]).replace('\\', '/')
        return note + text(t, plan, os.environ.get('AB_PLAN_LINT') or None, family)
    print('\n\n'.join(one(t) for t in a.topic))
    return 0
