The words actionrules/__init__.py itself gives an instance: what `ab rules` prints around a skill, and why a RULE.md is
refused (whoever wrote that file reads it). The skills' own text is in each RULE.md. How this file is written:
prompttext.py.

@@ cond.unknown
class: interface
watch: [#parse_cond, #FACTS]

skill condition not understood: {word} (`<fact>`, `no <fact>` or `<fact> a|b`; facts: {facts})

@@ trigger.unknown
class: interface
watch: [#parse_trigger]

action rule trigger not understood: {line}

@@ files.twice
class: interface
watch: [#_rule_files]

{path}: the skill `{topic}` is also at {other}: one folder per topic

@@ load.no-kind
class: interface
watch: [#_packed, #KINDS]

{path}: a skill of the brickyard package is at <kind>/<topic>/RULE.md, <kind> one of: {kinds} (R4844)

@@ load.no-front-matter
class: interface
watch: [#load]

{path}: no front matter

@@ load.families
class: interface
watch: [#load, #FAMILY_SKILLS]

{path}: `families:` is gone (R3438): a skill for one plan family goes in that family's folder, <family dir>/{skills}/<kind>/<topic>/RULE.md (<kind>: jit, principle or playbooks), without the key; one in the brickyard package is for every family

@@ load.unknown-key
class: interface
watch: [#load, #KEYS]

{path}: front matter key not understood: {unknown} (keys: {keys})

@@ load.start
class: interface
watch: [#load, #PARTS]

{path}: a start skill has `trigger: start` alone and `part:` one of {parts}

@@ load.not-start
class: interface
watch: [#load]

{path}: `if:` and `part:` are for a start skill (`trigger: start`)

@@ load.sent
class: interface
watch: [#load, #SENT_EVENTS]

{path}: a sent skill has only `daemon …` / `hook …` / `value …` triggers and a `when:`

@@ load.sent-family
class: interface
watch: [#load]

{path}: a sent skill is not a family's own (the sender decides who is sent it): it belongs in the brickyard package

@@ load.manual
class: interface
watch: [#load]

{path}: a manual skill has `trigger: button` alone, a `button:` label and a `brief:` (the card's title)

@@ load.not-manual
class: interface
watch: [#load]

{path}: `button:`, `default:` and `input:` are for a manual skill (`trigger: button`)

@@ load.playbook
class: interface
watch: [#load, #applies]

{path}: `playbook:` names the Playbook a Just-in-time skill of the brickyard package belongs to (given only where that Playbook is on); not for a start, sent or button skill, nor a family's own skill (its folder is its scope)

@@ load.default
class: interface
watch: [#load]

{path}: `default:` is on or off, and off only in the brickyard package (a family's own manual skill is always on for that family)

@@ load.each
class: interface
watch: [#load]

{path}: `each: trigger` is for a hook skill whose body has one paragraph per `trigger:` line ({lines} lines, {paragraphs} paragraphs)

@@ load.kind
class: interface
watch: [#load, #KINDS]

{path}: this skill belongs in {want}/ (R4844: `trigger: start` in principle/, `trigger: button` (a Playbook) in playbooks/, every other trigger in jit/), not in {kind}/

@@ load.value
class: interface
watch: [#load, #VALUES]

{path}: not a value the body of a skill can name: {bad} (values: {values}; each `{if <condition>}` needs its `{{end}}`, and they do not nest)

@@ rules-of.clash
class: interface
watch: [#rules_of]

{src}: {clash} is also a skill of the brickyard package: give the family's own skill another name

@@ scope.all
class: interface
watch: [#scope]

all plan families

@@ scope.family
class: interface
watch: [#scope]

only plan family {names}

@@ main.what
class: interface
watch: [#main]

rules for one moment of work (R574)

@@ main.plan-dir
class: interface
watch: [#main]

the plan dir (default: $AB_PLAN_DIR / $AB_FAMILY_DIR)

@@ main.no-topic
class: interface
watch: [#main]

ab rules: no topic {bad} (topics: {topics})

@@ main.scope-note
class: interface
watch: [#main, #scope]

[`{topic}` is for {scope}, from {src}]{nl}
