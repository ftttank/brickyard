"""Daemon policy: what the daemon may do without asking (spec §7d, "policy pre-authorization").

The policy lives in one file, ~/.config/brickyard/policy.json ($AB_GLOBAL_POLICY): its top level holds for every
family, its `families.<family folder name>` section holds what only that family needs (its worktrees, a
repo-specific grant), merged on top (see merge_layers: budget and turn ceilings and deny lists hold for every
family; the rest is a default the section overrides). R4805 (user answer R4822=A): there is no per-family
`<family>/policy.json` any more; a file of that name in a family folder is neither read nor written. Missing keys
take the defaults below; unknown
keys are ignored. Inside the policy the daemon acts by itself and records its approvals in
`_board/decisions.jsonl` with `by: "policy"`; anything outside it is left for the user.

Always enforced (they are the policy; only the user's own approval of that one action overrides them):
  max_total, the plan's Max column (per workload), usd_per_day. (R926: no plan-usage ceiling; plan usage is only shown.)
`require_approval` names further action classes that always wait for the user. R12959: the family's own classes
are project state and live in its .brickyard repository (`approval.json`, family_approval), added to the file's
list; every other key here is this machine's run setting.
"""
import json
import os

from .. import confdir
from ..control.common import UsageError, dur, read_json
from ..prompttext import texts

TEXT = texts(__file__)

# Action classes. A proposal or daemon action maps to one class; violations add more.
CLASS_OF_KIND = {
    'start': 'scale', 'scale': 'scale',     # more instances: spends money
    'pause': 'pause',                        # fewer instances: reversible, saves money
    # R13913: one card per instance, so no idle instance is free to point at another card. `unblock` (a ready card
    # nobody claimed) is a backlog card a fresh instance takes: nothing to actuate. `stale` (its holder looks gone)
    # puts the card back in the queue once the user approves taking it over.
    'stale': 'takeover',
    'unblock': 'notify',
    'unread': 'notify',                      # nothing to actuate: stays with the user
    'unowned': 'notify',                     # nobody can or does claim it: the user decides
}
# Classes the daemon never performs itself; listed in every brief so agents ask the user first.
AGENT_CLASSES = ('irreversible', 'direction', 'install', 'spend_over_budget')


def class_texts():
    """-> {class: its words in the brief}, for AGENT_CLASSES."""
    return {
        'irreversible': TEXT('agent.irreversible'),
        'direction': TEXT('agent.direction'),
        'install': TEXT('agent.install'),
        'spend_over_budget': TEXT('agent.spend'),
    }


DEFAULT_POLICY = {
    'max_total': 6,                  # live agent instances in the family (the user's own sessions count too)
    'max_concurrent_turns': 6,       # turns in flight at once (what spends); more wait their turn, in policy
    'usd_per_day': None,             # daily budget: sum of per-turn cost the runtime reports, local calendar day; unset = none (R264)
    'plan_usage_max_age': '5h',      # an older plan-usage report is not shown (no ceiling gates starts: R926)
    'approval_ttl': '1h',            # a user-approved start/scale that was cleared before it ran carries over to the
                                     # same proposal key for this long (not asked twice); null = never carries
    'require_approval': ['spend_over_budget', 'over_cap', 'irreversible', 'direction', 'install'],
    'autostart_handoff': True,       # rotation starts the successor by itself (false: each rotation asks)
    'rotate_at_tokens': 150000,      # context tokens at which an instance is rotated, whatever its window
                                     # (R299); also the in-turn guard (AB_ROTATE_TOKENS). The old % threshold
                                     # (rotate_at_pct) is gone (R4530): an old policy file naming it is read, the key ignored
    # R13880: cold_wake_idle_s / cold_wake_tokens are gone: a wake always goes to the same conversation, however long
    # it sat idle; a key left in a policy file is ignored (REMOVED_DOC).
    # R5253 (user answer R5218=Y): worker_one_task is gone. An instance always ends after a turn that leaves it no
    # claim (one task, one fresh context, R299/R345); a key left in a policy file is ignored.
    # R7216 (user answer R7182=A): preclaim is gone as a switch. A fresh instance always starts with an item the
    # daemon claimed for it, and is not started when there is none; a key left in a policy file is ignored.
    'rules_in_system': True,         # R4334: the start brief's rules go into the system prompt (shared 1-hour cache
                                     # prefix) when the runtime can take one; the item etc. stay the first message.
                                     # false: the whole brief is the first message, as before
    'merge_queue': True,             # the daemon lands worktree branches (rebase on base, full suite 0 failures,
                                     # ff-only; a conflict or failure becomes an item); instances only commit (R373)
    'plan_branches': True,           # R16244 (R16179-1): a plan's cards start from and land in its own branch
                                     # plan/<plan card>, which goes into base as a whole once the plan is done
                                     # (plans.py, core_plans.py; R16253). false: every card lands in base by itself
    'scale_by_backlog': True,        # long-lived ai workloads follow their queue, 0..Max: one instance per ready item
                                     # not taken by an idle one, none when the queue is empty; Desired only says
                                     # running (>0) or paused (0) (R345). false: Desired is a warm instance count
    'rotate_attempts': 2,            # rotation turns without a hand-off before the successor starts from the plan alone
    # R7214 (user answer R7181): stop_handoff is gone. A paused / stopped instance gets no hand-off turn: the cards
    # it holds go back to the queue; a key left in a policy file is ignored.
    'turn_usd_cap': 'remaining',     # per-turn spend cap passed to the runtime: "remaining" (of today's budget; none without one), a number, or null
    'interval': '1h',                # `run`: the safety-net tick where every step runs (R10651; R2424; R14207: at
                                     # least 1h). Between them a tick runs only on an event or a due moment, and
                                     # only its steps
    'poke_poll': '0.5s',             # R2424/R14207: on = the run loop is woken between ticks (a local socket the
                                     # board, turn ends, the console and instance exits ring) and ticks at once for
                                     # a new item; this period is used only if that socket can not be opened (then
                                     # it re-reads the tokens this often). 0/null = off (plain sleep(interval))
    'auto_restart': True,            # the daemon restarts the console / itself when code they loaded changed, without
                                     # asking (a notice says which process and which commits); false: it asks (R397)
    'owner_executor': True,          # R14811: the working half runs in its own process (`daemon executor --owner`,
                                     # started beside the board service); false: the daemon runs it itself
    'merge_cadence': '3m',           # R837: one merge-queue round (train: full suite -> merge) at most this often; the
                                     # gap after a train is the restart window (stale processes restart at once, the
                                     # next train waits for them). 0/null: trains start whenever branches are ready
    'restart_quiet': '3m',           # (merge_cadence off only) auto restart once no brickyard .py changed for this long
    'restart_max_defer': '30m',      # ... and no instance turn runs, unless the change is older than this
    'watchdog_stale': '30m',         # `daemon watchdog` (scheduled every 5m) restarts a daemon whose current run-loop step
                                     # has run this long (stuck); a gone one at once (R464, R10370-1)
    'wait_deadline_default': None,   # R2885: default deadline for a `merges:` wait gate when `ab wait --deadline`
                                     # is not given (e.g. '24h'); null = no default (waits never lapse unless an
                                     # explicit --deadline is set). Only `merges:` gates take this fallback.
    'eta_default': '10m',            # R652/R2787/R4440: expected time of every claimed item (AI pace); graded
                                     # ok/over/slow/stuck (R6530: no longer a checkpoint time)
    'eta_overrun': 2.0,              # past this many times its estimate a claimed item is slow or stuck ...
    'eta_quiet': '10m',              # ... stuck when its instance did nothing for this long (red + Waiting on you)
    'plan_archive_cmd': None,        # R727: argv reconcile runs on the family dir when progress.md / task_plan.md is
                                     # over budget; null = the runtime adapter's default (Runtime.plan_archive_cmd),
                                     # false or "" = never archive
    'board_compact_keep': 600,       # R1060: the board keeps this many most recently finished items in board.jsonl;
                                     # older ones fold into _board/snapshot.json and their events move to
                                     # _board/archive/YYYY-MM.jsonl (nothing deleted; seqs kept); null / 0 = age only.
                                     # R83: of the kept ones, those the console shows no card for fold anyway
    'board_compact_after': '1d',     # R1024/R1060: ... and an item folds only once finished longer ago than this
                                     # (the floor); null / 0 = never compact. R1038: also the age at which ended
                                     # instance records and action-log days move to the _runtime cold files
    'board_compact_every': '6h',     # ... checked at most this often
    'memory_snapshot_root': None,    # R1172: folder whose <project>/memory/** the daemon commits to a local git repo
                                     # there (brickyard.memsnap); null = the runtime adapter's default
                                     # (Runtime.memory_snapshot_root), false or "" = off
    'memory_snapshot_every': '1h',   # ... at most this often; a run with no change commits nothing
    'manual_skills': [],             # R4844: the brickyard package's manual skills that are off by default
                                     # (`default: off`; none since Wiki went, R8245; Audit on for all, R13232) this family turns on: each
                                     # gets a row in the console's Playbooks menu (actionrules.manual_of)
    'workdir': None,                 # default working dir for instances (default: the project root)
    'workdirs': {},                  # per-workload working dirs
    'worktrees': {},                 # per-workload {repo, base, dir, name, branch}: one git worktree per instance (R261)
    'code_repos': {},                # {name: checkout}: read-only repo registration for code map / knowledge anchors (R1109)
    'repos': {},                   # per-workload git repos that `ab claim`/`ab done` track (AB_REPOS), besides the workdir's
    'runtime': {'adapter': None, 'options': {}},   # "path/to/file.py:Class" or "module:Class"; options -> Class(**options)
}


def _p(group, type_, what, **kw):
    """`doc` (optional): more detail that only the settings table in docs/daemon.md shows, after `what`."""
    return dict({'group': group, 'type': type_, 'what': what, 'nullable': False, 'applies': 'tick',
                 'editable': True}, **kw)


# R1311: the console's policy panel (GET /api/settings `policy`, POST /api/policy). One row per key the panel
# shows (top-level keys only). type: int | number | bool | duration | enum | text | list.
# applies: 'tick' = the daemon re-reads it every tick (core.Tick.__init__ load_policy), 'restart' = read once
# when `daemon run` starts (cli.cmd_run). min/max bound a number; a nullable key takes null as a value.
# Every DEFAULT_POLICY key is here or in PANEL_HIDDEN (tests/test_ui.py guards it), so a new key cannot be
# missed by the panel. `what` is English (the console is English only).
#
# NOT editable on purpose (this is the guard; widening it needs the user): `require_approval` is shown read-only
# and `runtime` (runtime.options = allowed tools / add_dirs / permission mode) is not in the panel at all. The
# console's POST is guarded only by the X-AB-UI header and a loopback Host, so any local process, a worker
# instance included, can send it: an editable permission key would let an instance widen its own permissions.
POLICY_PANEL = {
    'max_total': _p('Capacity', 'int', 'Live agent instances in this family, your own sessions included.', min=1),
    'max_concurrent_turns': _p('Capacity', 'int', 'Turns in flight at once (what spends); more wait their turn.',
                               min=1),
    'scale_by_backlog': _p('Capacity', 'bool', 'One instance per ready item, none when the queue is empty; off: '
                           'up to Desired, each still only with a ready item.',
                           doc='R345/R368: N ready items not taken by an idle live instance start min(N, Max) '
                               'instances (within `max_total`, turn slots, budget); the rest end after their one '
                               'task, and the spec\'s Desired only says running (>0) or paused (0). R7216: off, each '
                               'instance is still started only with a ready item the daemon claims for it.'),
    'rules_in_system': _p('Budget', 'bool', 'The start rules go in the system prompt (cached once an hour for all '
                          'instances); off: all in the first message.'),
    'usd_per_day': _p('Budget', 'number', 'Daily budget in USD (sum of per-turn cost, local calendar day); empty = '
                      'none.', nullable=True, min=0, doc='Empty: nothing about it in the console either.'),
    'turn_usd_cap': _p('Budget', 'text', 'Per-turn spend cap: "remaining" (of today\'s budget), a number, or empty '
                       'for none.', nullable=True, doc='Passed to the runtime; "remaining" is no cap without '
                                                       '`usd_per_day`.'),
    'plan_usage_max_age': _p('Budget', 'duration', 'A plan-usage report older than this is not shown.'),
    'require_approval': _p('Approval', 'list', 'Action classes that always wait for you. Read-only here: edit the '
                           'family\'s .brickyard/approval.json (shared with members) or the policy file (this '
                           'machine).', editable=False,
                           doc='Caps and budget always apply anyway; add `scale`, `pause`, `wake` or `rotate` to '
                               'require approval for those too. The agent-side classes are also written into every '
                               'brief. R12959: the family\'s own classes go in `<plan folder>/.brickyard/'
                               'approval.json` ({"require_approval": [...]}), which members pull with the knowledge; '
                               'the list is the union of both.'),
    'approval_ttl': _p('Approval', 'duration', 'An approved start that was cleared before it ran carries over this '
                       'long; empty = never.', nullable=True),
    'autostart_handoff': _p('Approval', 'bool', 'Rotation starts the successor by itself; off: each rotation asks.'),
    'auto_restart': _p('Approval', 'bool', 'The daemon restarts the console / itself when their code changed; off: '
                       'it asks.', doc='A notice says which process and which commits (R397).'),
    'rotate_at_tokens': _p('Rotation', 'int', 'Context tokens at which an instance is rotated, whatever '
                           'its window.', min=1, doc='Rotation happens between turns; also the in-turn hand-off '
                                                     'reminder (`AB_ROTATE_TOKENS`).'),
    'rotate_attempts': _p('Rotation', 'int', 'Rotation turns without a hand-off before the successor starts from '
                          'the plan alone.', min=1),
    'interval': _p('Timing', 'duration', 'Safety-net tick of the daemon (at least 1h): every step runs this often; '
                   'between them a tick runs only when something happened (a board change, a turn end, an instance '
                   'process ending, a commit, a due moment).', applies='restart'),
    'poke_poll': _p('Timing', 'duration', 'On: the daemon is woken between ticks the moment something happens (a '
                    'local socket); this period is used only if that socket can not be opened. 0 or empty = off '
                    '(it then just ticks every interval).', nullable=True, applies='restart'),
    'watchdog_stale': _p('Timing', 'duration', 'The watchdog restarts a daemon stuck in one step for this long.',
                         doc='At least 3 intervals. A daemon whose process is gone is restarted at once; a long step '
                             'under this only shows in the console (R10370-1).'),
    'wait_deadline_default': _p('Timing', 'duration', 'Default deadline of a `merges:` wait; empty = none.',
                                nullable=True),
    'eta_default': _p('Timing', 'duration', 'Expected time of an item claimed without an estimate.'),
    'eta_overrun': _p('Timing', 'number', 'Past this many times its estimate a claimed item is slow or stuck.',
                      min=1),
    'eta_quiet': _p('Timing', 'duration', 'Stuck = slow and its instance did nothing for this long.'),
    'owner_executor': _p('Merge and restart', 'bool', 'Instances are started and looked after by their own process '
                         '(the owner executor, beside the board service); off: by the daemon itself.',
                         doc='R14811: it restarts by itself on new code; `restart:daemon` is met once the daemon '
                             'and it both run the commit.'),
    'merge_queue': _p('Merge and restart', 'bool','The daemon lands worktree branches (rebase, full suite, '
                      'fast-forward); instances only commit.'),
    'plan_branches': _p('Merge and restart', 'bool', 'The cards of a plan start from and land in the plan\'s own '
                        'branch, which goes live as a whole once the plan is done.',
                        doc='R16179-1: plan/<plan card id>; cards in no plan land in base as before.'),
    'merge_cadence': _p('Merge and restart', 'duration', 'One merge round at most this often; 0 or empty = whenever '
                        'branches are ready.', nullable=True,
                        doc='R837: restarts happen in the gap after a round, without `restart_quiet`.'),
    'restart_quiet': _p('Merge and restart', 'duration', '(merge_cadence off) restart once no code changed for '
                        'this long.', nullable=True),
    'restart_max_defer': _p('Merge and restart', 'duration', 'A restart waits for running turns at most this long; '
                            'empty = no limit.', nullable=True),
    'board_compact_keep': _p('Housekeeping', 'int', 'Finished items kept in board.jsonl; older ones fold into the '
                             'snapshot. 0 or empty = by age only.', nullable=True, min=0,
                             doc='R1060: older ones fold into `_board/snapshot.json`, their events into '
                                 '`_board/archive/YYYY-MM.jsonl` (nothing deleted). R83: a kept item that hangs on no '
                                 'user task still on the board (nor on live work) folds anyway, so board.jsonl holds '
                                 'what the console shows.'),
    'board_compact_after': _p('Housekeeping', 'duration', 'An item folds only once finished longer ago than this; '
                              '0 or empty = never compact.', nullable=True,
                              doc='R1024/R1038: the daemon also uses it once a day: ended instance records older '
                                  'than this (holding no claim, worktree done, nothing live pointing at them) move '
                                  'from `instances.json` to `_runtime/instances_history.jsonl`, and action-log days '
                                  'from `actions.jsonl` to `_runtime/actions/YYYY-MM-DD.jsonl`; the console still '
                                  'finds both. Nothing is deleted.'),
    'board_compact_every': _p('Housekeeping', 'duration', 'Compaction is checked at most this often.'),
    'memory_snapshot_every': _p('Housekeeping', 'duration', 'Memory snapshot commits at most this often.'),
    'manual_skills': _p('Playbooks', 'list', 'Playbooks that are off unless a plan turns them on, '
                        'comma-separated: each gets a row in the Playbooks menu.'),
}
# DEFAULT_POLICY keys the panel does not show: `runtime` is the permission surface (see above; the Worker picker
# selects the adapter); worktrees / code_repos have their own editors in the drawer; the rest are paths / argv.
PANEL_HIDDEN = ('runtime', 'worktrees', 'code_repos', 'workdir', 'workdirs', 'repos', 'plan_archive_cmd',
                'memory_snapshot_root')

# R7222 (user answer R7185=A): the settings table in docs/daemon.md is generated from POLICY_PANEL (what + doc),
# FILE_ONLY_DOC and REMOVED_DOC by `python -m brickyard.daemon.policydoc`; tests/test_policydoc.py fails when
# they differ. A setting's text is written here only. FILE_ONLY_DOC: PANEL_HIDDEN key -> (default as shown,
# meaning). REMOVED_DOC: a key that is gone -> why (a key left in a policy file is ignored).
FILE_ONLY_DOC = {
    'workdir': ('project root', 'Working dir of every instance.'),
    'workdirs': ('`{}`', 'Per workload: its working dir, over `workdir`.'),
    'worktrees': ('`{}`', 'Per workload `{repo, base, dir, name, branch}`: one git worktree per instance (R261, see '
                  '"One git worktree per instance"). Console: settings drawer, "Code (needs Allow changes)".'),
    'code_repos': ('`{}`', '`{name: checkout}`: repos instances only read (no worktree). `ab code map` and '
                   'knowledge anchors `<name>:<path>` (checks, staleness) resolve through them, besides each '
                   '`worktrees.*.repo`. Never `AB_REPOS`: `ab done` does not auto-commit here. Console: settings '
                   'drawer, "Reference (read only)" (R1109, R1124, R3676).'),
    'repos': ('`{}`', 'Per workload: git repos (a path or a list) passed as `AB_REPOS`; `ab claim` records their '
              'HEADs, `ab done` auto-commits leftovers and records the task\'s commits for Rewind '
              '(`src/brickyard/gittrack.py`).'),
    'plan_archive_cmd': ('adapter default', 'R727: argv reconcile runs on the family dir when progress.md / '
                         'task_plan.md is over budget; empty = the runtime adapter\'s default, false or "" = never '
                         'archive.'),
    'memory_snapshot_root': ('adapter default', 'R1172: the daemon commits `<root>/*/memory/**` to a local git repo '
                             'at `<root>` (the adapter names it), at most every '
                             '`memory_snapshot_every`. First run: `git init` + a `.gitignore` that keeps only '
                             '`<project>/memory/` (transcripts are never scanned). Each run: `git add -A`, then every '
                             'staged path must be `.gitignore` or `<dir>/memory/…`, else the index is reset and the '
                             'action log gets `memory_snapshot` `status: refused`; otherwise one commit `memory '
                             'snapshot <date>`. No remote, no push, files never changed; no change = no commit. '
                             '`false` / `""` = off; `$AB_MEMORY_SNAPSHOT=0` turns off only the adapter default (the '
                             'test suite sets it).'),
    'runtime': ('—', '`{adapter, options}`: the adapter `path.py:Class` (or `module:Class`) and its options, passed '
                'to it unchanged. Not in the console panel on purpose: the options hold the allowed tools, add_dirs '
                'and the permission mode, and an editable permission key would let an instance widen its own.'),
}
REMOVED_DOC = {
    'max_per_workload': 'R3732: with one workload per family it repeated the spec\'s Max column and `max_total`; '
                        'the spec\'s Max column is the per-workload cap.',
    'wake': 'R5216: the `reply` / `work` / `reconcile` / `note` switches are gone: the `work` wake (new ready work '
            'to an idle instance) no longer exists and the other wakes are always on.',
    'worker_one_task': 'R5253 (user answer R5218): one task per instance is fixed: every instance stops after a '
                       'turn that leaves it no claim.',
    'quote_resume_hot': 'R12617 (user answer R12613): a Quote no longer goes on in the session of the worker that '
                        'just finished the quoted card; it always gets a fresh instance with the Thread so far, and a '
                        'worker that is done stops at once instead of waiting up to 5 minutes for a Quote.',
    'stop_handoff': 'R7214 (user answer R7181): no hand-off turn on pause; the stopped instance\'s cards go back '
                    'to the queue.',
    'preclaim': 'R7216 (user answer R7182): a fresh instance always starts with an item the daemon claimed for it '
                'and is not started when none can be claimed; the `false` mode (the instance looks in the inbox and '
                'claims by itself) is gone, and so are the start skills that told it to.',
    'eta_check': 'R11095-6: no check card and no "stop it?" question for a stuck item any more (they were mostly '
                 'false alarms under load and loaded the machine further); a stuck item is only red in the console, '
                 'with Attach / Stop.',
    'cold_wake_idle_s': 'R13880: no cold wake any more. A wake (an answer, a note, the resume '
                        'after a usage limit) for an idle instance that holds its card goes to the same conversation '
                        'however long it sat idle; a large context is still rotated at `rotate_at_tokens`.',
    'cold_wake_tokens': 'R13880: gone with `cold_wake_idle_s`.',
}


def _on(v):
    """A policy switch / duration as written ('0', '', null, false, 0 = off) -> bool."""
    if v is None or v is False or v == '':
        return False
    try:
        return bool(dur(v))
    except UsageError:
        return bool(v)


# R2785: rows that have no effect in this family right now are left out of the panel (the user: "nobody reads
# them"), with the reason in `idle`. The value still applies once the condition changes, and the file and
# POST /api/policy still take it. (get: key -> value in effect as written) -> why the row does nothing here, or
# None. (R2837: the router_classifier rows that were hidden here are gone with the classifier; a
# `router_classifier` left in a policy file is ignored. R3732: max_per_workload and pr_watch_to are gone too —
# one workload per family made them repeat the plan's Max column / name the only workload; left in a file,
# they are ignored. R5168: pr_watch_every went with the whole PR review feature; left in a file, it is ignored.)
PANEL_WHEN = {
    'restart_quiet': lambda get: (None if not _on(get('merge_cadence')) else
                                  'merge_cadence is on: restarts happen in the gap after a merge round'),
}

TEMPLATE = {
    '_about': 'brickyard daemon policy. Inside it the daemon starts, rotates, wakes, scales and pauses instances by '
              'itself; anything outside it waits for you (python -m brickyard.daemon status). See docs/daemon.md.',
    'max_total': 6,
    'max_concurrent_turns': 6,
    'require_approval': ['spend_over_budget', 'over_cap', 'irreversible', 'direction', 'install'],
    'autostart_handoff': True,
    'rotate_at_tokens': 150000,
    'interval': '5m',
    'workdirs': {},
    'runtime': {
        'adapter': None,
        '_adapter_example': 'adapters/<vendor>/runtime_<vendor>.py:<Class>  (path relative to the brickyard repo)',
        'options': {
            '_about': 'passed to the adapter unchanged; see the adapter for its keys and defaults. The defaults '
                      'are the most restrictive mode that still lets an agent edit files in its working dir: '
                      'edits there are accepted, anything else that would ask is denied (no one is there to ask).',
        },
    },
}


REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
DEFAULT_RUNTIME_FILE = os.path.join(REPO, 'adapters', 'default_runtime.json')


def default_runtime(path=None):
    """The repo's default adapter for new policies (`adapters/default_runtime.json`: adapter + options), or
    None. The core names no agent product; the repo's adapters folder says which one is the default."""
    d = read_json(path or DEFAULT_RUNTIME_FILE, None)
    if not isinstance(d, dict) or not isinstance(d.get('adapter'), str):
        return None
    opts = d.get('options') if isinstance(d.get('options'), dict) else {}
    return {'adapter': d['adapter'], 'options': {k: v for k, v in opts.items() if not k.startswith('_')}}


# R3122/R3124=A, R730, R4805=A: one policy file. Merge order: built-in defaults < its top level < its
# `families.<name>` section. Keys whose per-family value would multiply with the number of families are ceilings
# at the top level: a section can only lower them. Deny lists and approval classes are unions: a section can add,
# never drop. Everything else at the top level is a default a section overrides.
GLOBAL_CEILINGS = ('usd_per_day', 'max_concurrent_turns')
GLOBAL_UNIONS = ('require_approval',)
OPTION_UNIONS = ('disallowed_tools', 'extra_allowed_tools', 'add_dirs')
GLOBAL_OFF = ('', '0', 'off', 'none')


def global_policy_path():
    """$AB_GLOBAL_POLICY (0/off/none = no global layer), else ~/.config/brickyard/policy.json; None when off."""
    p = os.environ.get('AB_GLOBAL_POLICY')
    if p is not None:
        return None if p.strip().lower() in GLOBAL_OFF else p
    return confdir.config_path('policy.json')


def _read_layer(path):
    if not path:
        return {}
    raw = read_json(path, {})
    if raw is None or not isinstance(raw, dict):
        raise UsageError(f'{path} is not a JSON object')
    return raw


def _tighter(g, f):
    """The lower of two ceilings; None = no ceiling. A non-number from the family is kept so validation names it."""
    if g is None:
        return f
    if f is None:
        return g
    try:
        return f if float(f) < float(g) else g
    except (TypeError, ValueError):
        return f


def _union(a, b):
    a = list(a) if isinstance(a, list) else []
    return a + [x for x in (b if isinstance(b, list) else []) if x not in a]


def _merge_runtime(g, f):
    if not isinstance(g, dict) or not isinstance(f, dict):
        return f
    out = dict(g)
    out.update({k: v for k, v in f.items() if k != 'options'})
    ga, fa = g.get('adapter'), f.get('adapter')
    go = g.get('options') if isinstance(g.get('options'), dict) else {}
    fo = f.get('options') if isinstance(f.get('options'), dict) else {}
    if fa and ga and fa != ga:   # another agent product: the global options are written for a different adapter
        out['options'] = dict(fo)
        return out
    opts = dict(go)
    for k, v in fo.items():
        opts[k] = _union(go.get(k), v) if k in OPTION_UNIONS and isinstance(go.get(k), list) else v
    out['options'] = opts
    return out


def merge_layers(glob, fam):
    """One raw policy from the global layer and the family file (both raw JSON objects)."""
    out = {k: v for k, v in glob.items() if not k.startswith('_') and k != 'families'}
    for k, v in fam.items():
        if k.startswith('_') or k not in out:
            out[k] = v
        elif k in GLOBAL_CEILINGS:
            out[k] = _tighter(out[k], v)
        elif k in GLOBAL_UNIONS and isinstance(out[k], list):
            out[k] = _union(out[k], v)
        elif k == 'runtime':
            out[k] = _merge_runtime(out[k], v)
        elif isinstance(out[k], dict) and isinstance(v, dict):
            out[k] = {**out[k], **v}
        else:
            out[k] = v
    return out


def family_name(family_dir):
    return os.path.basename(os.path.normpath(os.path.abspath(family_dir)))


def family_section(glob, family_dir):
    """R730: the global file's `families.<family folder name>` object (what only this family needs), or {}."""
    fams = glob.get('families') if isinstance(glob, dict) else None
    sec = fams.get(family_name(family_dir)) if isinstance(fams, dict) else None
    return sec if isinstance(sec, dict) else {}


APPROVAL_FILE = 'approval.json'


def family_approval(home):
    """R12959 (R12876-1, user answers R12940 Q1A/Q2A): the family's own approval classes, project state, from
    `<home>/approval.json` = {"require_approval": [class, ...]} in the family's .brickyard repository (`home`:
    `<plan folder>/.brickyard` on the host, the knowledge clone or a card's worktree of it on a member's machine),
    so every machine that works the family's cards reads the same list. -> [] without the file; UsageError on a
    bad one. Only the approval classes live there: run settings (max_total, usd_per_day, ...) stay in each
    machine's own policy file."""
    p = os.path.join(home, APPROVAL_FILE) if home else ''
    if not p or not os.path.isfile(p):
        return []
    raw = read_json(p, None)
    v = raw.get('require_approval') if isinstance(raw, dict) else None
    if not isinstance(v, list):
        raise UsageError(f'{p}: needs {{"require_approval": [class names]}}')
    return [str(x) for x in v]


def with_family_approval(raw, home):
    """`raw` (a raw policy) with the family file's classes added to its require_approval (a union: the family
    can add a class, never drop one the machine's policy or the defaults name)."""
    fam = family_approval(home)
    if not fam:
        return raw
    base = raw.get('require_approval', DEFAULT_POLICY['require_approval'])
    return dict(raw, require_approval=_union(base, fam))


def member_policy(home):
    """R12959: the family policy a member's machine builds a card's brief with: the defaults' approval classes
    and the family's own (family_approval) -- the same classes the host's brief names, unless the host widened
    its machine-wide list. A bad family file asks for every agent-side class (a guard fails closed)."""
    try:
        raw = with_family_approval({}, home)
    except UsageError:
        raw = {'require_approval': _union(DEFAULT_POLICY['require_approval'], list(AGENT_CLASSES))}
    return {'require_approval': list(raw.get('require_approval', DEFAULT_POLICY['require_approval']))}


def read_policy_raw(family_dir):
    """The family's raw policy: the policy file's top level < its `families.<name>` section, plus the family's
    own approval classes from its .brickyard repository (family_approval, R12959). No defaults, no
    validation. R4805 (user answer R4822=A): `<family>/policy.json` is not read; with the file off
    (AB_GLOBAL_POLICY=off) every family runs on the built-in defaults."""
    from ..knowledge import HOME_DIR
    glob = _read_layer(global_policy_path())
    return with_family_approval(merge_layers(glob, family_section(glob, family_dir)),
                                os.path.join(family_dir, HOME_DIR) if family_dir else '')


def configured(family_dir):
    """The daemon has a policy to run by: the policy file exists (it serves every family)."""
    g = global_policy_path()
    return bool(g and os.path.isfile(g))


def set_family_worktrees(family_dir, worktrees, path=None):
    """R730: write `families.<name>.worktrees` in the global file (the console's settings entry), keeping every
    other key. `worktrees` = {workload: {repo, base, ...}}; an empty dict drops the entry. -> the file path."""
    p = path or global_policy_path()
    if not p:
        raise UsageError('the global policy layer is off (AB_GLOBAL_POLICY): nowhere to keep worktrees')
    if not isinstance(worktrees, dict):
        raise UsageError('worktrees must be an object {workload: {repo, base}}')
    for wl, c in worktrees.items():
        if not isinstance(c, dict) or not isinstance(c.get('repo'), str) or not c['repo'].strip():
            raise UsageError(f'worktrees.{wl} needs a repo path')
    return set_family_key(family_dir, 'worktrees', worktrees, p)


def set_family_code_repos(family_dir, code_repos, path=None):
    """R1109: write `families.<name>.code_repos` ({name: checkout}) in the global file (the console's Repos
    entry); an empty dict drops it. -> the file path."""
    p = path or global_policy_path()
    if not p:
        raise UsageError('the global policy layer is off (AB_GLOBAL_POLICY): nowhere to keep code_repos')
    if not isinstance(code_repos, dict) or not all(isinstance(v, str) and v.strip() for v in code_repos.values()):
        raise UsageError('code_repos must be an object {name: repo path}')
    return set_family_key(family_dir, 'code_repos', code_repos, p)


def set_family_key(family_dir, key, value, path=None):
    """R730/R752: write `families.<name>.<key>` in the global file, keeping every other key; a falsy `value`
    drops it (and an emptied section). -> the file path."""
    p = path or global_policy_path()
    if not p:
        raise UsageError(f'the global policy layer is off (AB_GLOBAL_POLICY): nowhere to keep {key}')
    glob = _read_layer(p) if os.path.exists(p) else {}
    fams = glob.get('families') if isinstance(glob.get('families'), dict) else {}
    sec = dict(fams.get(family_name(family_dir)) or {})
    if value:
        sec[key] = value
    else:
        sec.pop(key, None)
    fams = dict(fams)
    if sec:
        fams[family_name(family_dir)] = sec
    else:
        fams.pop(family_name(family_dir), None)
    glob['families'] = fams
    _write_layer(p, glob)
    return p


def pop_family_section(name, path=None):
    """R7685: drop `families.<name>` from the policy file (a deleted family). -> the section it held ({} when none
    or the file is off / missing); the file is rewritten only when there was one."""
    p = path or global_policy_path()
    if not p or not os.path.exists(p):
        return {}
    glob = _read_layer(p)
    fams = glob.get('families')
    if not isinstance(fams, dict) or name not in fams:
        return {}
    fams = dict(fams)
    sec = fams.pop(name)
    glob['families'] = fams
    _write_layer(p, glob)
    return sec if isinstance(sec, dict) else {}


def rename_family_section(old, new, path=None):
    """R7685: `families.<old>` -> `families.<new>` (a renamed family: the daemon finds its section by folder name,
    so the old key would leave the renamed family without its worktrees / repos and keep a dead entry).
    -> True when a section moved; one already under `new` is kept, the old one is merged under it."""
    p = path or global_policy_path()
    if not p or not os.path.exists(p):
        return False
    glob = _read_layer(p)
    fams = glob.get('families')
    if not isinstance(fams, dict) or old not in fams:
        return False
    fams = dict(fams)
    sec = fams.pop(old)
    have = fams.get(new)
    fams[new] = {**sec, **have} if isinstance(sec, dict) and isinstance(have, dict) else (have or sec)
    glob['families'] = fams
    _write_layer(p, glob)
    return True


def _write_layer(p, obj):
    """One policy file, written whole and atomically (a reader sees the old or the new file, never half)."""
    os.makedirs(os.path.dirname(os.path.abspath(p)), exist_ok=True)
    tmp = p + '.tmp'
    with open(tmp, 'w', encoding='utf-8', newline='\n') as fh:
        fh.write(json.dumps(obj, ensure_ascii=False, indent=2) + '\n')
    os.replace(tmp, p)


_MISSING = object()


def _layer_get(layer, key):
    """`key` in one raw layer, or _MISSING. (R5216: the panel has no nested `a.b` keys since the wake.* rows
    went.)"""
    return layer[key] if isinstance(layer, dict) and key in layer else _MISSING


def _layer_set(layer, key, value):
    layer[key] = value


def _layer_del(layer, key):
    layer.pop(key, None)


def _panel_layers(family_dir):
    """-> (policy file path or None, its raw content, this family's `families.<name>` section)."""
    gp = global_policy_path()
    glob = _read_layer(gp)
    return gp, glob, family_section(glob, family_dir)


def panel(family_dir):
    """R1311: what the console's policy panel shows for this family: {path, family_file, rows, idle}. One row per
    POLICY_PANEL key: its value in effect here as written in the files ('3m', not 180.0), the built-in default,
    which layer the value comes from (default | global | family), the global layer's own value, the global
    ceiling for a GLOBAL_CEILINGS key, when a change applies (tick | restart) and whether the panel may edit it.
    R2785: a key PANEL_WHEN finds without effect here goes to `idle` [{key, group, what, why}] instead of rows.
    A layer that cannot be read gives `error` and the defaults."""
    gp = global_policy_path()
    err = None
    try:
        _, glob, sec = _panel_layers(family_dir)
    except UsageError as e:
        glob, sec, err = {}, {}, str(e)
    top = {k: v for k, v in glob.items() if k != 'families'}
    merged = merge_layers(top, sec)

    def get(k):
        v = _layer_get(merged, k)
        return _layer_get(DEFAULT_POLICY, k) if v is _MISSING else v
    rows, idle = [], []
    for key, meta in POLICY_PANEL.items():
        why = PANEL_WHEN[key](get) if key in PANEL_WHEN else None
        if why:
            idle.append({'key': key, 'group': meta['group'], 'what': meta['what'], 'why': why})
            continue
        default = _layer_get(DEFAULT_POLICY, key)
        g, own = _layer_get(top, key), _layer_get(sec, key)
        value = _layer_get(merged, key)
        source = 'family' if own is not _MISSING else 'global' if g is not _MISSING else 'default'
        if source == 'family' and key in GLOBAL_CEILINGS and g is not _MISSING and value == g and own != g:
            source = 'global'    # the family asked for more than the global ceiling: the ceiling is in effect
        row = {'key': key, 'group': meta['group'], 'type': meta['type'], 'nullable': meta['nullable'],
               'value': default if value is _MISSING else value, 'default': default, 'source': source,
               'global_set': g is not _MISSING, 'global_value': None if g is _MISSING else g,
               'family_set': own is not _MISSING, 'family_value': None if own is _MISSING else own,
               'ceiling': (None if g is _MISSING else g) if key in GLOBAL_CEILINGS else None,
               'applies': meta['applies'], 'what': meta['what'], 'editable': meta['editable']}
        for k in ('choices', 'min', 'max'):
            if k in meta:
                row[k] = meta[k]
        rows.append(row)
    out = {'path': gp.replace('\\', '/') if gp else None, 'rows': rows, 'idle': idle}
    if err:
        out['error'] = err
    return out


def _finite(v):
    return v == v and v not in (float('inf'), float('-inf'))


def _panel_value(key, v):
    """One value sent by the panel -> the value to store, or UsageError naming the key. These are the checks
    load_policy does not make (bounds, a duration that parses); the merged result still goes through it."""
    meta = POLICY_PANEL[key]
    t = meta['type']
    if isinstance(v, str):
        v = v.strip()
        if v == '' and meta['nullable']:
            v = None
    if t == 'list':     # R4844: a list of names, sent as a list or as comma-separated text ('' = none)
        if v is None:
            return []
        items = v.split(',') if isinstance(v, str) else v if isinstance(v, list) else None
        if items is None or not all(isinstance(x, str) for x in items):
            raise UsageError(f'{key} must be a list of names (comma-separated)')
        return [x.strip() for x in items if x.strip()]
    if v is None:
        if not meta['nullable']:
            raise UsageError(f'{key} cannot be empty (send {{"reset": true}} to inherit it again)')
        return None
    if t == 'bool':
        if not isinstance(v, bool):
            raise UsageError(f'{key} must be true or false')
        return v
    if t == 'enum':
        if v not in meta['choices']:
            raise UsageError(f'{key} must be one of {" | ".join(meta["choices"])}')
        return v
    if t == 'duration':
        if isinstance(v, bool):
            raise UsageError(f'{key} must be a duration (e.g. 90, 30m, 4h, 2d)')
        try:
            sec = dur(v)
        except UsageError:
            raise UsageError(f'{key}: bad duration {v!r} (use e.g. 90, 30m, 4h, 2d)') from None
        if not _finite(sec) or sec < 0 or (sec == 0 and not meta['nullable']):
            raise UsageError(f'{key} must be a duration above 0' if not meta['nullable']
                             else f'{key} must be a duration of 0 or more')
        return v
    if key == 'turn_usd_cap' and v == 'remaining':
        return v
    if t in ('int', 'number') or key == 'turn_usd_cap':
        lo, hi = meta.get('min', 0), meta.get('max')
        try:
            if isinstance(v, bool):
                raise ValueError
            n = float(v)
            if not _finite(n) or (t == 'int' and n != int(n)):
                raise ValueError
        except (TypeError, ValueError):
            raise UsageError(f'{key} must be "remaining", a number or empty' if key == 'turn_usd_cap' else
                             f'{key} must be a whole number' if t == 'int' else f'{key} must be a number') from None
        if n < lo or (hi is not None and n > hi):
            raise UsageError(f'{key} must be {lo} or more' if hi is None else f'{key} must be between {lo} and {hi}')
        return int(n) if t == 'int' or n == int(n) and not isinstance(v, float) else n
    if not isinstance(v, str):
        raise UsageError(f'{key} must be text')
    return v


def set_policy_keys(family_dir, scope, changes):
    """R1311: the policy panel's Save. `scope`: 'family' writes the policy file's `families.<name>` section (this
    family only), 'global' its top level (every family). `changes` = {key: value}; {"reset": true} as the value drops the key from that
    layer (it inherits again), null sets a nullable key to null. Only POLICY_PANEL keys marked editable are
    accepted: `require_approval`, `runtime` and every other key are refused by name (see POLICY_PANEL for why).

    A family value above a global ceiling (GLOBAL_CEILINGS) is refused: merge_layers would silently keep the
    ceiling. The changed layers are merged and normalized like load_policy does before anything is written, so an
    invalid policy never reaches the file. Other keys and `_` notes in the file are kept.
    -> {changed: [key], path, paths: [files written], restart}."""
    if scope not in ('family', 'global'):
        raise UsageError('scope is family | global')
    if not isinstance(changes, dict) or not changes:
        raise UsageError('changes must be an object {key: value} with at least one key')
    gp = global_policy_path()
    if not gp:
        raise UsageError('the policy file is off (AB_GLOBAL_POLICY): the policy panel has nowhere to save')
    todo = {}
    for key, v in changes.items():
        meta = POLICY_PANEL.get(key)
        if meta is None:
            raise UsageError(f'{key} is not a policy key this panel can change')
        if not meta['editable']:
            raise UsageError(f'{key} is read-only in the panel (edit the policy file yourself)')
        if isinstance(v, dict):
            if v != {'reset': True}:
                raise UsageError(f'{key}: an object value must be {{"reset": true}}')
            todo[key] = _MISSING
        else:
            todo[key] = _panel_value(key, v)
    _, glob, _sec = _panel_layers(family_dir)
    glob = json.loads(json.dumps(glob))
    glob0 = json.loads(json.dumps(glob))
    name = family_name(family_dir)
    fams = glob.get('families') if isinstance(glob.get('families'), dict) else {}
    sec = fams.get(name) if isinstance(fams.get(name), dict) else {}
    for key, v in todo.items():
        if scope == 'global':
            _layer_del(glob, key) if v is _MISSING else _layer_set(glob, key, v)
            continue
        if v is _MISSING:
            _layer_del(sec, key)
            continue
        ceil = _layer_get(glob, key) if key in GLOBAL_CEILINGS else _MISSING
        if isinstance(ceil, (int, float)) and not isinstance(ceil, bool) and (v is None or v > ceil):
            raise UsageError(f'{key}: the global ceiling is {ceil} (set in {gp}) and a family can only go lower; '
                             f'{"empty (no limit)" if v is None else v} would be saved but never take effect. '
                             f'Raise the global value first')
        _layer_set(sec, key, v)
    if scope == 'family':
        fams = dict(fams)
        if sec:
            fams[name] = sec
        else:
            fams.pop(name, None)
        if fams or 'families' in glob:
            glob['families'] = fams
    top = {k: v for k, v in glob.items() if k != 'families'}
    _normalize(merge_layers(top, family_section(glob, family_dir)))
    paths = []
    if glob != glob0:
        _write_layer(gp, glob)
        paths.append(gp.replace('\\', '/'))

    def own(g):   # the layer this scope writes
        return g if scope == 'global' else family_section(g, family_dir)
    changed = [k for k in todo if _layer_get(own(glob0), k) != _layer_get(own(glob), k)]
    return {'changed': changed, 'path': gp.replace('\\', '/'), 'paths': paths,
            'restart': any(POLICY_PANEL[k]['applies'] == 'restart' for k in changed)}


def load_policy(family_dir, overrides=None):
    return _normalize(read_policy_raw(family_dir), overrides)


def _normalize(raw, overrides=None):
    """A raw merged policy (read_policy_raw) -> the policy the daemon runs by: defaults filled in, numbers and
    durations parsed; UsageError on a value it cannot take. Also the validation of the console's policy panel."""
    pol = json.loads(json.dumps(DEFAULT_POLICY))
    for src in (raw, overrides or {}):
        for k, v in src.items():
            if k.startswith('_') or k not in DEFAULT_POLICY:
                continue
            if isinstance(DEFAULT_POLICY[k], dict) and isinstance(v, dict):
                merged = dict(pol[k])
                merged.update({kk: vv for kk, vv in v.items() if not kk.startswith('_')})
                pol[k] = merged
            else:
                pol[k] = v
    for k in ('max_total', 'max_concurrent_turns', 'rotate_attempts',
              'rotate_at_tokens'):
        if pol[k] is not None:
            try:
                pol[k] = int(pol[k])
            except (TypeError, ValueError):
                raise UsageError(f'policy {k} must be an integer or null, got {pol[k]!r}') from None
    for k in ('usd_per_day',):
        if pol[k] is not None:
            try:
                pol[k] = float(pol[k])
            except (TypeError, ValueError):
                raise UsageError(f'policy {k} must be a number or null, got {pol[k]!r}') from None
    pol['plan_usage_max_age'] = dur(pol['plan_usage_max_age'])
    pol['interval'] = dur(pol['interval'])
    pol['poke_poll'] = dur(pol['poke_poll']) if pol.get('poke_poll') else 0.0
    pol['merge_cadence'] = dur(pol['merge_cadence']) if pol['merge_cadence'] else 0.0
    pol['restart_quiet'] = dur(pol['restart_quiet']) if pol['restart_quiet'] else 0.0
    pol['restart_max_defer'] = dur(pol['restart_max_defer']) if pol['restart_max_defer'] else None
    pol['watchdog_stale'] = dur(pol['watchdog_stale']) if pol['watchdog_stale'] else 1800.0
    pol['approval_ttl'] = dur(pol['approval_ttl']) if pol['approval_ttl'] else None
    pol['wait_deadline_default'] = dur(pol['wait_deadline_default']) if pol['wait_deadline_default'] else None
    pol['eta_default'] = dur(pol['eta_default']) if pol['eta_default'] else 600.0
    pol['eta_quiet'] = dur(pol['eta_quiet']) if pol['eta_quiet'] else 600.0
    pol['board_compact_after'] = dur(pol['board_compact_after']) if pol['board_compact_after'] else 0.0
    try:
        pol['board_compact_keep'] = max(0, int(pol['board_compact_keep'] or 0))
    except (TypeError, ValueError):
        raise UsageError(f'policy board_compact_keep must be a whole number or null, '
                         f'got {pol["board_compact_keep"]!r}') from None
    pol['board_compact_every'] = dur(pol['board_compact_every']) if pol['board_compact_every'] else 21600.0
    pol['memory_snapshot_every'] = dur(pol['memory_snapshot_every']) if pol['memory_snapshot_every'] else 3600.0
    try:
        pol['eta_overrun'] = float(pol['eta_overrun'] or 2.0)
    except (TypeError, ValueError):
        raise UsageError(f'policy eta_overrun must be a number, got {pol["eta_overrun"]!r}') from None
    if not isinstance(pol['require_approval'], list):
        raise UsageError('policy require_approval must be a list of class names')
    pol['require_approval'] = [str(x) for x in pol['require_approval']]
    if not isinstance(pol['manual_skills'], list):
        raise UsageError('policy manual_skills must be a list of manual skill names')
    pol['manual_skills'] = [str(x) for x in pol['manual_skills']]
    return pol


def write_template(force=False, path=None):
    """`daemon init-policy`: the default policy into the policy file (~/.config/brickyard/policy.json; it serves
    every family, R4805=A: there is no per-family file). Refuses an existing file unless `force`. -> the path."""
    p = path or global_policy_path()
    if not p:
        raise UsageError('the policy file is off (AB_GLOBAL_POLICY): nowhere to write the template')
    if os.path.exists(p) and not force:
        raise UsageError(f'{p} exists (use --force to overwrite)')
    os.makedirs(os.path.dirname(p), exist_ok=True)
    tpl = json.loads(json.dumps(TEMPLATE))
    d = default_runtime()
    if d:
        tpl['runtime']['adapter'] = d['adapter']
        tpl['runtime']['options'].update(d['options'])
    with open(p, 'w', encoding='utf-8', newline='\n') as fh:
        fh.write(json.dumps(tpl, ensure_ascii=False, indent=2) + '\n')
    return p


def agent_rules(pol):
    """Lines for a brief: what an agent must ask the user about (the policy's agent-side classes)."""
    words = class_texts()
    return [words[c] for c in pol['require_approval'] if c in AGENT_CLASSES]
