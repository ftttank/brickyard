---
order: 410
brief: Wiki: write or sync the plan's wiki.md
button: Wiki
default: off
page: wiki.md
stale_if: the user stops pressing Wiki in the families that turned it on (no Wiki card there in 90 days), or wiki.md stops being read (R2553 found only the refresh cards read it), or a family's wiki.md is written some other way (R1521, R1690)
when: The body of the card the Wiki button (or `ab plan run <plan> wiki`) posts to the family's workload. Off unless the family turns it on (policy `manual_skills`).
trigger:
  - button
---
{if wiki}Wiki refresh asked for by the user (the console's Wiki button / `ab plan run {plan} wiki`) for the plan `{plan}`: sync its `{plan}/wiki.md`. Scope = what changed since wiki.md was last written: first the Just-in-time skills (`ab rules`), then the newer knowledge/ (or findings.md) entries; open a done item only when an entry cites it (R3244: done items already write their lessons into knowledge/, do not walk the board log). If nothing qualifies, leave wiki.md as it is and say so in the result.{end}{if no wiki}A first wiki.md asked for by the user (the console's Wiki button / `ab plan run {plan} wiki`) for the plan `{plan}`: write `{plan}/wiki.md` (Write, the file is new). Scope = the whole plan: the Just-in-time skills (`ab rules`), all knowledge/ (or findings.md) entries and task_plan.md; open a done item only when an entry cites it (R3244).{end} Bring the durable knowledge into wiki.md with Edit per section, restructuring rather than appending. Do not touch task_plan.md or findings.md.

## What wiki.md is

An optional file next to `task_plan.md` / `knowledge/` (or `findings.md`) / `progress.md`, written **for the user to read and look things up in**, not for the next instance to resume from.

| | knowledge/ (or findings.md) | wiki.md |
|---|---|---|
| Reader | the next instance | the user |
| Unit | one entry per finding, with evidence | one `##` section per topic, built around tables |
| Admits | everything discovered, including half-formed | only stable, systematized knowledge likely to be looked up again |
| Changes by | updating / deleting entries | restructuring tables (add rows/columns, split, merge) |
| Maintained | continuously, by the instance finishing an item | only through a card of this button |

A plan has a wiki.md only once the user asked for it. Never create one on your own, and don't touch it while working on other items.

## Steps

1. **The plan** is the one named above; `wiki.md` means `<plan>/wiki.md`.
2. **Read**, most distilled first (R3244): (a) the Just-in-time skills that apply to the plan's family — `ab rules` lists them, `ab rules <topic>` prints one; they are knowledge already settled into rules, so they pass "stable" by construction; (b) the plan's `knowledge/` entries (`git -C <plan> log --since=<last sync date> --name-status -- knowledge/` shows what was added, changed or deleted since the last sync) or its findings.md; (c) task_plan.md's Goal and Direction; (d) wiki.md itself if it exists. Do **not** walk the done items one by one: every done item already writes what it taught into knowledge/ (`--result ... knowledge:`), so the board log mostly repeats it. Open a done item (`ab show <id>`) only when an entry cites it and you need the context, or a user decision you know of is missing from knowledge/. Skip `*_archive.md` unless a section needs history only they hold.
3. **Decide what goes in.** A piece of knowledge qualifies only if it is **stable** (verified or settled, not expected to flip next week), **looked up again** (not a one-off debugging detail) and **systematic** (it belongs to a group that forms a table: options compared, concepts distinguished, the parts of a system, measured baselines). A lone fact that fits no table stays in knowledge/. Deleted or superseded entries don't enter as current facts; if they change a fact already in the wiki, update that cell (rule below).
4. **Write or restructure.** A new wiki.md: `Write` the whole file. An existing one: `Edit` per section, restructuring the affected sections rather than appending at the end; if an Edit fails because the text changed, re-read that section and redo it. Update the sync line.
5. **Self-check**: every `##` section has at least one table; no standalone one-line bullets posing as entries; jargon explained where it first appears; the contents list matches the sections; the sync line is updated. Then say in the result which sections were created, restructured or left alone. "Nothing new qualified" is a valid result (leave wiki.md as it is).

## Writing rules

Write wiki.md in the user's language (Chinese for this user's plans).

```
# <plan topic> 知识手册
> 最后整理 YYYY-MM-DD。已同步 knowledge/ 到 YYYY-MM-DD（下次从这天起看 git log -- knowledge/）

## 目录
- [section title](#anchor) — one-line what it answers

## <section>
<1-2 sentences: what question this section answers>

| table |

<optional: at most ~3 short sentences of conclusions, caveats, or "why">

来源：knowledge/<slug>.md; <file paths>
```

| Table type | Rows | Columns (typical) | Use for |
|---|---|---|---|
| Comparison | options / tools | cost, speed, limits, when to choose | "which one should I use" |
| Concept distinction | easily-confused concepts | what it is, how it differs, example | "what's the difference between X and Y" |
| System map | parts of a system | location, role, who uses it, safe to change? | "how is this put together" |
| Baseline / measurement | conditions or versions | measured values, date, how measured | numbers compared against later |
| Procedure | steps | do what, why, watch out for | operations done repeatedly (≥3 steps) |
| Decision record | decisions | choice, reason, date, what was rejected | "why is it set up this way" |

- One topic = one `##` section; a section may hold several tables. Cells stay short; long explanations go in a "说明" column or after the table.
- Prose only frames a table (before: what it answers; after: the takeaway), under ~3 sentences.
- Plain relative links (`[text](knowledge/x.md)`), no `[[wikilinks]]`; no machine scaffolding (evidence lines, session ids, hashes) beyond the one `来源：` line per section.
- **When a fact changes**, update the cell and keep the change visible when it matters: "X（YYYY-MM-DD 起；之前是 Y）", or a "变化" column when several cells changed together.
- **Growth**: a section past about two screens is split; two overlapping sections are merged.
