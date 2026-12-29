The words plan.py (`ab plan ...`) gives an instance. How this file is written: prompttext.py.

@@ entry.cannot-list
class: interface
watch: [#knowledge_lint]

{kdir}: cannot list ({e})

@@ entry.unreadable
class: interface
watch: [#knowledge_lint]

{n}: unreadable ({e})

@@ entry.no-front-matter
class: interface
watch: [#knowledge_lint]

{n}: no front matter (--- title/anchor ... ---)

@@ entry.no-key
class: interface
watch: [#knowledge_lint, #KNOWLEDGE_REQUIRED]

{n}: front matter has no {k}

@@ entry.same-title
class: interface
watch: [#knowledge_lint, brickyard:src/brickyard/knowcheck.py#check_tree]

{n}: same title as {other}

@@ anchor.none
class: interface
watch: [#_anchor_problems]

{n}: no anchor: add `anchor: <kind>:<object>` (the one object it is about)

@@ anchor.shape
class: interface
watch: [#_anchor_problems]

{n}: anchor "{a}" is not <kind>:<object> (e.g. brickyard:src/x.py, tool:git)

@@ anchor.same
class:
  - habit: update that entry instead of adding one
  - interface: the rest
watch: [#_anchor_problems, brickyard:src/brickyard/knowcheck.py#check_tree]

{n}: same anchor as {other} ({a}): update that entry instead of adding one

@@ anchor.needs-expires
class: interface
watch: [#_anchor_problems]

{n}: {kind}: anchor needs expires: <YYYY-MM-DD> or expires: never

@@ anchor.tool-needs-watch
class: interface
watch: [#_anchor_problems]

{n}: tool: anchor needs watch: <repo>:<path> (the code behind the tool) or expires: <YYYY-MM-DD>|never

@@ anchor.watch-no-repo
class: interface
watch: [#_anchor_problems]

{n}: watch "{w}" has no <repo>: prefix (e.g. {repo}:{path}): without it the staleness check ignores it

@@ anchor.expires-shape
class: interface
watch: [#_anchor_problems]

{n}: expires "{exp}" is not YYYY-MM-DD or never

@@ entry.no-as-of
class: interface
watch: [#knowledge_warnings, #knowledge_stamp]

{n}: no check recorded: compare it with what its anchor names, fix what is wrong, then `ab plan knowledge stamp <plan_dir> knowledge/{n}`

@@ entry.old-header
class: interface
watch: [#knowledge_warnings, brickyard:src/brickyard/knowlog.py#strip]

{n}: {keys} in the header: delete the line, git has it (who changed the entry: its commits; the last check: `ab plan knowledge stamp`)

@@ entry.stale
class: interface
watch: [#knowledge_warnings]

{n}: stale ({why}): re-check it and stamp it, rewrite it, or delete it

@@ entry.expired
class: interface
watch: [#knowledge_warnings]

{n}: expired {exp}: re-check it (new expires) or delete it

@@ entry.unmapped-repo
class: interface
watch: [#_unmapped_warnings, #unmapped_anchor_repos]

anchors name repo "{name}", which no worktree or code_repos row maps (never checked for staleness): fix the name; another project's source: anchor it `tool:<cli>`; a repo this plan works with: ask the user to add it (console ⚙, Reference) ({entries})

@@ entry.history
class: habit
watch: [#_shape_warnings, brickyard:src/brickyard/knowledge.py#history_lines]

{n}: {hist} lines start with an R id or a date: it reads as a history; rewrite it to what holds now (drop what was replaced and the R ids: git log has both)

@@ budget.next-step
class:
  - habit: rewrite, never append
  - interface: the rest
watch: [#warnings, #NEXT_STEP_MAX]

Next Step is {lines} lines (max {max}): rewrite, never append

@@ budget.more-problems
class: interface
watch: [#warnings]

 (+{n} more: ab plan lint)

@@ budget.findings
class: interface
watch: [#warnings, #FINDINGS_BUDGET, #archive_main]

findings.md live {live}KB > {max}KB: move superseded or expired entries out with `ab plan archive <plan dir> --invalidate "<### heading>||<reason>"`

@@ budget.progress
class: interface
watch: [#warnings, #PROGRESS_BUDGET]

progress.md live {live}KB > {max}KB: `ab plan archive` moves the older dated blocks out (only those: it never moves the newest or an undated one)

@@ budget.undated
class: interface
watch: [#warnings]

progress.md heading without a date: "## {title}": add YYYY-MM-DD

@@ lint.help.knowledge
class: interface
watch: [#lint_main]

lint this knowledge/ dir only

@@ lint.help.all
class: interface
watch: [#lint_main]

list every knowledge warning, not the first 10

@@ lint.files
class: interface
watch: [#lint_main]

{count} files, {total}B; {problems} problem(s)

@@ warning
class: interface
watch: [#lint_main, #show_main]

warning: {w}

@@ lint.more-warnings
class: interface
watch: [#lint_main]

warning: knowledge/ ... {n} more (ab plan lint --all)

@@ lint.no-task-plan
class: interface
watch: [#lint_main]

warning: {d} has no task_plan.md

@@ lint.knowledge
class: interface
watch: [#lint_main]

knowledge/: {count} files, {total}B; {problems} problem(s)

@@ lint.no-knowledge
class: interface
watch: [#lint_main]

knowledge/: none (plan uses findings.md)

@@ lint.goal
class: interface
watch: [#lint_main]

task_plan.md Goal / Direction: {problems} problem(s)

@@ goal.state
class:
  - wish: the line keeps intent and limits; ask the user
  - interface: the rest
watch: [#goal_problems, brickyard:src/brickyard/control/goalcheck.py#state_lines]

task_plan.md:{n} (## {section}) reads as state ({words}): how it is done now / how far it got goes into a knowledge entry with an anchor, the line keeps intent and limits; ask the user (R13319)

@@ goal.gone-names
class:
  - wish: ask the user
  - interface: the rest
watch: [#goal_problems, brickyard:src/brickyard/control/goalcheck.py#stale_names]

task_plan.md:{n} (## {section}) names {gone}, found in none of the plan's repos: the line may describe what is gone; ask the user (R13319)

@@ show.no-task-plan
class: interface
watch: [#show_main]

{d}: no task_plan.md (start one with `ab plan init`)

@@ show.plan
class: interface
watch: [#show_main]

plan: {name} ({d}); daemon-managed: {if managed}yes{end}{if no managed}no{end}

@@ show.goal
class: interface
watch: [#show_main]

Goal: {goal}

@@ show.empty
class: interface
watch: [#show_main]

(empty)

@@ show.direction
class: interface
watch: [#show_main]

Direction: {lines} line(s)

@@ show.knowledge
class: interface
watch: [#show_main]

knowledge/: {count} entries, {kb}KB

@@ show.findings
class: interface
watch: [#show_main]

findings.md: {live}

@@ show.findings-live
class: interface
watch: [#show_main]

{kb}KB live

@@ show.no-board
class: interface
watch: [#show_main, #_board_counts]

board: no counts (no _board/ here, or its board service did not answer)

@@ show.board
class: interface
watch: [#show_main]

board: {counts} (`ab list` names each)

@@ show.nothing-open
class: interface
watch: [#show_main]

nothing open

@@ archive.nothing
class: interface
watch: [#apply]

{name}: nothing to archive

@@ archive.not-conserved
class: interface
watch: [#apply]

ABORT {name}: line-conservation check failed; nothing written

@@ archive.moved-to
class: interface
watch: [#apply]

Moved to `{arch}` (not read on resume; grep it when you need this history).

@@ archive.summary
class: interface
watch: [#apply]

{name}: archive {sections} section(s), {lines} lines -> {arch}; {before}B -> {after}B

@@ archive.dry-run
class: interface
watch: [#apply]

DRY-RUN {summary}
{moves}

@@ archive.changed-on-disk
class: interface
watch: [#apply]

ABORT {name}: file changed on disk since it was read; nothing written

@@ archive.title
class: interface
watch: [#apply]

# Archive of {name}

@@ archive.head
class: interface
watch: [#apply]

Sections moved out of `{name}` by `ab plan archive`. Not read on resume.

@@ archive.help.invalidate
class: interface
watch: [#archive_main]

"<exact ### heading line>||<reason>": move one findings entry to the archive with the reason

@@ archive.no-task-plan
class: interface
watch: [#archive_main]

error: {d} has no task_plan.md

@@ archive.small
class: interface
watch: [#archive_main]

{name}: {size}B <= threshold, skipped

@@ archive.findings-frozen
class: interface
watch: [#archive_main]

findings.md: this plan keeps its findings in knowledge/, nothing archived: delete the expired entry there and commit that with `ab plan knowledge commit`

@@ archive.findings-skipped
class: interface
watch: [#archive_main]

findings.md: plan uses knowledge/, skipped

@@ archive.invalidate-shape
class: interface
watch: [#archive_main]

findings.md: --invalidate needs "<heading>||<reason>", skipped: {spec}

@@ archive.heading-not-found
class: interface
watch: [#archive_main]

findings.md: heading not found, skipped: {h}

@@ archive.findings-big
class: interface
watch: [#archive_main]

findings.md: {size}B > threshold: for each entry whose `Keep while:` no longer holds, or that another entry supersedes, rerun with --invalidate "<exact ### heading line>||<reason>"

@@ archive.budget
class: interface
watch: [#archive_main]

BUDGET: {w}

@@ archive.budget-unavailable
class: interface
watch: [#archive_main]

BUDGET: check unavailable ({e})

@@ commit.outside
class: interface
watch: [#knowledge_commit]

not under the knowledge home {home}: {files}

@@ commit.lock-held
class: interface
watch: [#knowledge_commit, #knowledge_stamp, brickyard:src/brickyard/knowledge.py#commit_lock]

another process held the lock on the knowledge repository of {repo} too long; nothing committed: run the same command again

@@ help.hints-scores
class: interface
watch: [#knowledge_main]

also the score of each "possibly related" entry, and the 6 best-scoring entries with their shared terms

@@ help.near
class: interface
watch: [#knowledge_main]

before recording what an item taught: the 1-3 closest existing entries to merge into, or none (R6636)

@@ help.near-id
class: interface
watch: [#knowledge_main]

the item (its title and own words count)

@@ help.near-text
class: interface
watch: [#knowledge_main]

what you are about to record (the main signal)

@@ help.list
class: interface
watch: [#knowledge_main]

every entry: file name and title (R3403)

@@ help.audit
class: interface
watch: [#knowledge_main]

did instances open the entries their brief / the file hook listed? (R3433; reads instance transcripts and changes no entry)

@@ help.audit-transcripts
class: interface
watch: [#knowledge_main, brickyard:src/brickyard/knowaudit.py#transcripts_dir]

dir of *.jsonl (default: the default adapter's memory_snapshot_root()/<slug of the plan's parent dir>)

@@ help.audit-since
class: interface
watch: [#knowledge_main, brickyard:src/brickyard/knowaudit.py#split]

split the instances into before/after at this ISO time (no offset: UTC; default: after = the brief has the "best first" heading of R3403)

@@ help.audit-per-instance
class: interface
watch: [#knowledge_main]

one line per instance of the after group

@@ help.audit-replay
class: interface
watch: [#knowledge_main, brickyard:src/brickyard/knowaudit.py#replay, brickyard:src/brickyard/knowaudit.py#replay_strong, brickyard:src/brickyard/knowaudit.py#replay_hook]

also rerun today's matcher on the same items: the strong list for both groups, the file hook at a few bars for the after group, the weaker matches at a few RELATED_MIN / RELATED_HEAD settings for the before group (preliminary: uses today's entries)

@@ help.audit-hook-cost
class: interface
watch: [#knowledge_main, brickyard:src/brickyard/knowaudit.py#hook_cost]

after group: entries opened unlisted that the file hook's relevance bar hid, and what a lower bar would add (R5548; instance score files)

@@ help.audit-unused
class: interface
watch: [#knowledge_main, brickyard:src/brickyard/control/knowstale.py#entry_use, brickyard:src/brickyard/control/knowstale.py#unused_candidates]

instead of the report: the delete candidates a knowledge review would list now (listed on many items in the last DAYS days, default 30, opened or edited by none), then the least opened of the other entries (R6642; fills the transcript cache in _runtime/)

@@ help.pairs
class: interface
watch: [#knowledge_main]

user:/env:/tool: entries with the code-anchored entries on the same topic (R1491; check them for contradictions)

@@ help.pairs-min
class: interface
watch: [#knowledge_main]

score floor (tuning; default knowhints.PAIR_MIN)

@@ help.pairs-top
class: interface
watch: [#knowledge_main]

pairs per entry (default knowhints.PAIR_TOP)

@@ help.commit
class: interface
watch: [#knowledge_main, #knowledge_commit]

commit only the named knowledge/ (or skills/) files, in the knowledge home: the card's own knowledge worktree, else the knowledge repository (there it waits while the push thread moves it)

@@ help.commit-files
class: interface
watch: [#knowledge_main, #knowledge_commit]

knowledge/<file> (relative to the knowledge home) or an absolute path; a new file: `git add` it there first

@@ help.commit-message
class: interface
watch: [#knowledge_main]

"R<id>: <what>"

@@ no-knowledge-dir
class: interface
watch: [#knowledge_main]

{d}: no knowledge/ dir

@@ stale.restamp
class: interface
watch: [#knowledge_main, brickyard:src/brickyard/control/knowstale.py#name_check]

ok (re-stamp: none of its {names} names changed)

@@ stale.marked
class: interface
watch: [#knowledge_main]

(marked: {if stale}yes{end}{if no stale}no{end})

@@ stale.yes
class: interface
watch: [#knowledge_main]

STALE {why}

@@ stale.unknown
class: interface
watch: [#knowledge_main, brickyard:src/brickyard/control/knowstale.py#code_reason]

unknown (git log failed)

@@ stale.total
class: interface
watch: [#knowledge_main]

{stale} of {all} entries stale by the current rule

@@ no-such-item
class: interface
watch: [#knowledge_main]

{i}: no such item

@@ near.nothing-given
class: interface
watch: [#knowledge_main]

give an item id or --text "<what you are about to record>"

@@ near.no-knowledge
class: interface
watch: [#knowledge_main]

this plan has no knowledge/

@@ hints.none
class: interface
watch: [#knowledge_main]

(none)

@@ hints.score
class: interface
watch: [#knowledge_main]

[{score} head {head}, {shared} shared{if named}, named{end}]

@@ hints.marks
class: interface
watch: [#knowledge_main]

{score}{if named} named{end}{if no own} quote-only{end}

@@ hints.terms
class: interface
watch: [#knowledge_main]

head {head}, {shared} shared: {terms}

@@ unused.no-transcripts
class: interface
watch: [#knowledge_main, brickyard:src/brickyard/control/knowstale.py#entry_use]

no result: no transcript folder of this plan (name one with --transcripts), no knowledge/ folder, or reading them failed

@@ unused.head
class: interface
watch: [#knowledge_main, brickyard:src/brickyard/control/knowstale.py#unused_candidates]

{n} delete candidates (listed on >= {min} items in {days} days, opened or edited on none):

@@ unused.listed-on
class: interface
watch: [#knowledge_main]

listed on {k} items

@@ unused.rest
class: interface
watch: [#knowledge_main, brickyard:src/brickyard/control/knowstale.py#entry_use]

{n} entries in all, {never} never listed; the others, smallest share opened first (at most 20 shown):

@@ unused.listed-opened
class: interface
watch: [#knowledge_main, brickyard:src/brickyard/control/knowstale.py#entry_use]

listed on {k} items, opened or edited on {u}

@@ cost.head
class: interface
watch: [#knowledge_main, brickyard:src/brickyard/knowaudit.py#hook_cost]

hook cost (after group, {instances} instances, {scored} with a score file; bar {bar}): touched {touched}, listed before {hit} = {share}

@@ cost.unlisted
class: interface
watch: [#knowledge_main, brickyard:src/brickyard/knowaudit.py#hook_cost]

unlisted {n}: hidden by the bar {below}, linked but over the bar {over}, anchored on an opened file {whole}, no score file {no_scores}, no opened file links it {none}

@@ cost.below
class: interface
watch: [#knowledge_main, brickyard:src/brickyard/knowaudit.py#hook_cost]

{it} {n} ({k}, score {score})

@@ cost.no-link
class: interface
watch: [#knowledge_main, brickyard:src/brickyard/knowaudit.py#hook_cost]

most often opened with no listing and no file link: {names}

@@ cost.lower-bar
class: interface
watch: [#knowledge_main, brickyard:src/brickyard/knowaudit.py#hook_cost]

bar {bar}: hook +{listed} listed, +{used} opened -> precision {precision}; recall {recall} (+{caught})

@@ replay.strong
class: interface
watch: [#knowledge_main, brickyard:src/brickyard/knowaudit.py#replay_strong]

replay strong ({label} group, per item, {items} items of which {quotes} Quotes): as listed {recorded}, today's matcher {replayed}; Quotes only: as listed {quote_recorded}, today's matcher {quote_replayed}

@@ replay.hook-head
class: interface
watch: [#knowledge_main, brickyard:src/brickyard/knowaudit.py#replay_hook]

replay hook (after group; whole-file anchors always, symbol anchors and watches by item score):

@@ replay.hook
class: interface
watch: [#knowledge_main, brickyard:src/brickyard/knowaudit.py#replay_hook]

min {lo}: listed {listed} ({instances} instances), opened/edited {used} = precision {precision}; recall {hit}/{touched} = {recall}

@@ replay.head
class: interface
watch: [#knowledge_main, brickyard:src/brickyard/knowaudit.py#replay]

replay (today's matcher on the before group's items; weak = the weaker-match list):

@@ replay.setting
class: interface
watch: [#knowledge_main, brickyard:src/brickyard/knowaudit.py#replay]

min {min} head {head}: weak {weak}/instance, precision {precision}; recall strong {strong} -> with weak {both} ({instances} instances, {touched} touched); read-only {read_only}: {ro_strong} -> {ro_both}

@@ list.entry
class: interface
watch: [#knowledge_main]

{title}{if stale}  (stale){end}

@@ find.none
class: interface
watch: [#knowledge_main, #find_entries]

no entry has an anchor or `watch:` on {target}

@@ stamp.no-anchor
class: interface
watch: [#knowledge_stamp]

knowledge/{n}: no anchor: add `anchor: <kind>:<object>` first

@@ stamp.done
class: interface
watch: [#knowledge_stamp]

knowledge/{n}: checked at {v}, committed{if was} (stale mark cleared){end}

@@ stamp.not-recorded
class: interface
watch: [#knowledge_stamp]

the check was not recorded in {kh}: {out}

@@ prompts.help.text
class: interface
watch: [#prompts_main]

print the text of each too

@@ prompts.help.repo
class: interface
watch: [#prompts_main]

read the rules and program prompts of this brickyard checkout (default: the one the plan maps)

@@ prompts.no-watch
class: interface
watch: [#prompts_main]

(no watch: line)

@@ prompts.count
class: interface
watch: [#prompts_main]

{n} prompts

@@ usage
class: interface
watch: [#main]

usage: ab plan {cmds} <plan_dir> ... (knowledge takes its own command first: ab plan knowledge <command> <plan_dir>; arguments: ab plan <cmd> --help)
