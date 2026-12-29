The words knowstale.py gives an instance: why an entry is stale, and the body and title of a knowledge review. How this
file is written: prompttext.py.
The program reads some of it back from the card: `review.row` starts `- knowledge/<file>: ` (_LISTED_RE), and `pairs`
starts `Cross-check (R1491)` (listed_entries). Keep those forms.

@@ stale.expires
class: interface
watch: [#entry_reason]

expires {day} passed

@@ stale.until
class: interface
watch: [#entry_reason]

until {id}: that item is done

@@ stale.renamed
class: interface
watch: [#rename_reason, #parse_renames]

renamed in brickyard {sha} {date}: "{old}" is now "{new}"

@@ stale.audit
class: interface
watch: [#audit_findings]

audit {ws}: a problem at line {line}, see also {other} ({title})

@@ stale.audit_fails
class: interface
watch: [#audit_findings]

audit {ws}: line {line} fails (claim {claim}; see {other})

@@ pairs.row
class: interface
watch: [#pairs_section]

- knowledge/{name} ({title})

@@ pairs.against
class: interface
watch: [#pairs_section]

    vs knowledge/{name} ({title}; shared: {shared})

@@ pairs
class:
  - wish: "the newer decision holds unless the user said otherwise"; a code-anchored entry contradicting the user's own words: fix that one, or ask the user
  - habit: "For each pair read both"; "In the result name every pair ... with the reason"
  - interface: the rest
watch: [#pairs_section, #new_pairs]

Cross-check (R1491): entries anchored on user:/env:/tool: are marked stale by a code commit only through their `watch:`, so a later decision written in a code-anchored entry can contradict them unseen. Each is listed with the code-anchored entries on the same topic (word overlap, new pairings only; `ab plan knowledge pairs "{fam}"` lists all):
{rows}
For each pair read both: they agree or are about different things -> nothing to change; they contradict -> the newer decision holds unless the user said otherwise: delete the outdated entry (`git -C <the folder that holds knowledge/> rm -q knowledge/<file>`) or merge what still holds into one entry; a code-anchored entry contradicting the user's own words -> fix that one (or ask the user when unclear). In the result name every pair: agree / unrelated / deleted / merged, with the reason.

@@ written
class: interface
watch: [#review_rows, brickyard:src/brickyard/control/knowstale.py#written_entries]

written or changed since the last pass

@@ unused
class:
  - wish: "delete it unless you name the moment a worker calls on it"
  - interface: the rest
watch: [#review_rows, #unused_candidates, #UNUSED_DAYS]

listed on {k} items in {days} days, opened on none: delete it unless you name the moment a worker calls on it

@@ stale.since
class: interface
watch: [#review_rows]

{why} (since {since})

@@ review.pairs-only
class: interface
watch: [#review_body]

{nl}Run `ab plan lint "{fam}"`, then `ab plan knowledge commit "{fam}" -m "R<id>: cross-check knowledge" knowledge/<files>`.

@@ review.row
class: interface
watch: [#review_body, #listed_entries]

- knowledge/{n}: {why} (anchor {anchor})

@@ review
class:
  - wish: what stays and what goes (a sentence stays only when a later worker has a clear moment to call on it and nothing else says it; "History does not count"); a stable rule is best enforced in code; a rule found wrong is corrected, not only named
  - habit: "sentence by sentence"; a sentence is fixed against the code as it is now; a number or conclusion is also checked against the result it cites and the other entries on the same quantity, "the later result holds"; re-measure or drop a number, "never keep it with a note like ..."; read the rules of shortening before the first rewrite; 'not kept "just in case"'; "a keep of a stale one names the file or function you compared it with"
  - interface: the rest (what called it up, the commands, the result's lines)
watch: [#review_body, brickyard:src/brickyard/control/knowstale.py#unnamed_entries, brickyard:src/brickyard/promptscope.py]

{n} knowledge entr{if one}y{end}{if no one}ies{end} to go through, keep / rewrite / delete (R13311-1: the one pass every entry gets; reconcile calls it up when an entry is written or changed, when the code it is about changed, and when it is listed to workers again and again and opened by none):

{lines}

Go through each entry sentence by sentence. A sentence stays only when a later worker has a clear moment to call on it (a kind of task that will need it) and the code, docs/*.md, the rules or another entry do not already say it. History does not count: what was removed or renamed, how it came about, a one-off event, a number measured for one decision, lists of R ids (git log has them). A sentence the code no longer bears out is fixed against the code as it is now (`git -C <repo> log <since>..HEAD -- <path>` shows what changed; <since> is the commit after `since` in its line above; a date there, or an id cut to fewer than 7 characters: `log --since="<date> 00:00" -- <path>`, with that date or the one in brackets). A sentence with a number or a conclusion is also checked against what it rests on, even when the code did not change: open the result file or card it cites, and the other entries and result files on the same quantity (grep the quantity's name in knowledge/ and the results; `ab plan knowledge near "{fam}" <id> --text "<the sentence>"`); where they disagree, the later result holds: fix or drop the sentence, never keep it. Entries marked stale do not count as knowledge until stamped (a `knowledge` field naming one is refused); "renamed in brickyard": put in the new name; "audit ...": read the place it names and the audit's report.md, then fix whichever is wrong (a keep says why the entry is right). Then, per entry, one of:
1) keep: every sentence passes; a stale one is stamped (`ab plan knowledge stamp "{fam}" knowledge/<file>`: a commit of its own records the check and ends the mark; the file does not change).
2) rewrite: drop the sentences that do not pass, fix the wrong ones, merge it into the entry on the same point if there is one; then stamp it the same way. A measured number the change made out of date: re-measure and replace it, or drop it, never keep it with a note like "measured before the change". Before the first rewrite read `ab plan knowledge rules "{fam}"`: what shortening may not change (the scope and source of a number, the subject of a sentence).
3) delete: nothing in it passes, or nobody will read it again: `git -C <this card's knowledge folder> rm -q knowledge/<file>` (the folder above the knowledge/ that `ab plan knowledge rules "{fam}"` names in its first line, never the shared `.brickyard` checkout, which only the daemon writes; git log brings it back); not kept "just in case".
A stable rule ("always/never do X") is best enforced in code, or said in the worker rules / an area's docs/*.md: this card adds no rule, so keep it and name it in the result as a move candidate, with where it would go. A rule you find wrong on the way (skills/, actionrules/: the text or its trigger) is corrected, not only named.
Run `ab plan lint "{fam}"`, then `ab plan knowledge commit "{fam}" -m "R<id>: review knowledge" knowledge/<files>`. In the result write one line per listed entry, its file name first: `<file>: keep | rewrite | delete — <reason>` (a delete says why; a keep of a stale one names the file or function you compared it with; a keep of an entry with numbers or conclusions also names the results or entries you compared them with). `ab done` refuses a result that leaves a listed entry out.

@@ title
class: interface
watch: [#request_review]

knowledge: {what}{part}

@@ title.entries
class: interface
watch: [#request_review]

{n} entr{if one}y{end}{if no one}ies{end} to keep / rewrite / delete

@@ title.memories
class: interface
watch: [#request_review]

{n} other memor{if one}y{end}{if no one}ies{end} (goal, rules, program prompts, preferences, configs) to keep / rewrite / delete

@@ title.pairs
class: interface
watch: [#request_review]

{n} user/env/tool entr{if one}y{end}{if no one}ies{end} to cross-check for contradictions

@@ title.part
class: interface
watch: [#request_review]

 (part {k}/{parts})

@@ part
class: interface
watch: [#request_review, #review_parts]

Part {k} of {parts} of one review (R6536): the other parts, posted with it, list the other entries for other workers; go through only the entries below.{nl}{nl}
