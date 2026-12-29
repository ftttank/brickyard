The words reconcile.py gives an instance: the proposals as dashboard.md shows them (summary, reason, action), and what
the cap held back. How this file is written: prompttext.py.

@@ held-back
class: interface
watch: [#candidates, brickyard:src/brickyard/control/dashboard.py#render, brickyard:src/brickyard/ui/views_sessions.py#alerts]

{name}: +{n} would exceed the family cap {cap}

@@ start.summary
class: interface
watch: [#candidates, brickyard:src/brickyard/control/dashboard.py#render]

start {n} instance(s) of `{name}` ({executor})

@@ start.by-backlog
class: interface
watch: [#candidates, brickyard:src/brickyard/control/dashboard.py#render]

{ready} ready item(s), no live instance (scale 0..{max} by backlog)

@@ start.action
class: interface
watch: [#candidates, brickyard:src/brickyard/control/dashboard.py#render]

start `{name}`; name the first `{next}`

@@ start.spec-wants
class: interface
watch: [#candidates, brickyard:src/brickyard/control/dashboard.py#render]

spec wants {desired}, no live instance

@@ start.spec-paused
class: interface
watch: [#candidates, brickyard:src/brickyard/control/dashboard.py#render]

{ready} ready item(s) but spec says paused

@@ start.also-ready
class: interface
watch: [#candidates, brickyard:src/brickyard/control/dashboard.py#render]

; {ready} ready item(s)

@@ scale.summary
class: interface
watch: [#candidates, brickyard:src/brickyard/control/dashboard.py#render]

scale `{name}` {live} -> {target} (max {max})

@@ scale.by-backlog
class: interface
watch: [#candidates, brickyard:src/brickyard/control/dashboard.py#render]

{ready} ready item(s) > {free} idle live instance(s) ({busy} busy with a claim)

@@ scale.action-more
class: interface
watch: [#candidates, brickyard:src/brickyard/control/dashboard.py#render]

start {n} more `{name}` instance(s); the first named `{next}`

@@ scale.spec-wants
class: interface
watch: [#candidates, brickyard:src/brickyard/control/dashboard.py#render]

spec wants {desired}, {live} live

@@ scale.ready
class: interface
watch: [#candidates, brickyard:src/brickyard/control/dashboard.py#render]

{ready} ready independent item(s) > {live} live instance(s)

@@ scale.action
class: interface
watch: [#candidates, brickyard:src/brickyard/control/dashboard.py#render]

start one more `{name}` instance; name it `{next}`

@@ pause.summary
class: interface
watch: [#candidates, brickyard:src/brickyard/control/dashboard.py#render]

pause `{name}` (scale to 0)

@@ pause.spec
class: interface
watch: [#candidates, brickyard:src/brickyard/control/dashboard.py#render]

spec says paused but {live} instance(s) live

@@ pause.spec-action
class: interface
watch: [#candidates, brickyard:src/brickyard/control/dashboard.py#render, brickyard:src/brickyard/daemon/core_lifecycle.py#LifecycleSteps.stop_paused]

end the live `{name}` instance(s)

@@ pause.idle
class: interface
watch: [#candidates, brickyard:src/brickyard/control/dashboard.py#render]

idle {age}, no backlog, no claims

@@ pause.idle-action
class: interface
watch: [#candidates, brickyard:src/brickyard/control/dashboard.py#render]

end the idle `{name}` instance(s){if desired}; to keep it stopped, set Desired to paused in the spec{end}

@@ pause.cap
class: interface
watch: [#candidates, brickyard:src/brickyard/control/dashboard.py#render, brickyard:src/brickyard/daemon/core_starts.py#StartSteps.do_pause]

family has {live} live AI instances, cap {cap}; lowest priority first

@@ pause.cap-action
class: interface
watch: [#candidates, brickyard:src/brickyard/control/dashboard.py#render, brickyard:src/brickyard/daemon/core_lifecycle.py#LifecycleSteps.stop_paused]

end the `{name}` instance(s) at turn end; cards they hold go back to the queue

@@ unblock.action
class: interface
watch: [#candidates, brickyard:src/brickyard/control/dashboard.py#render, brickyard:src/brickyard/control/dashboard.py#monitor_rows]

see its row under Monitors: why no session has started for it

@@ unblock.summary
class: interface
watch: [#candidates, brickyard:src/brickyard/control/dashboard.py#render]

{id} -> `{who}` is ready (after {after} done) but unclaimed: {title}

@@ unblock.reason
class: interface
watch: [#candidates, brickyard:src/brickyard/control/dashboard.py#render]

ready for {age}

@@ unowned.summary
class: interface
watch: [#candidates, brickyard:src/brickyard/control/dashboard.py#render]

{id} -> `{to}`: no such workload here, nobody will claim it: {title}

@@ unowned.reason
class: interface
watch: [#candidates, brickyard:src/brickyard/control/dashboard.py#render]

addressed to `{to}`, which is not in the Workloads spec

@@ unowned.action
class: interface
watch: [#candidates, brickyard:src/brickyard/control/dashboard.py#render]

post it again to a workload of this family, then cancel this one (meant for plan family `{to}`: post it with `--board <plans>/{to}/_board`); or add `{to}` to the Workloads spec

@@ unclaimed.summary
class: interface
watch: [#candidates, brickyard:src/brickyard/control/dashboard.py#render]

{id} -> `{who}`: idle instance `{instance}` has not claimed it: {title}

@@ unclaimed.reason
class: interface
watch: [#candidates, brickyard:src/brickyard/control/dashboard.py#render]

`{instance}` idle and holding nothing while this item was ready

@@ unclaimed.action
class: interface
watch: [#candidates, brickyard:src/brickyard/control/dashboard.py#render]

look at that instance (it may be stuck) or stop it so a fresh one starts

@@ expired.summary
class: interface
watch: [#candidates, brickyard:src/brickyard/control/dashboard.py#render]

{id}: lease of `{holder}` expired; back in the queue: {title}

@@ expired.reason
class: interface
watch: [#candidates, brickyard:src/brickyard/control/dashboard.py#render]

no activity from the holder within its lease

@@ expired.action
class: interface
watch: [#candidates, brickyard:src/brickyard/control/dashboard.py#render]

nothing to do: a fresh `{to}` instance takes it, or cancel it

@@ stale.process-gone
class: interface
watch: [#candidates, brickyard:src/brickyard/control/dashboard.py#render]

holder {instance}'s process is gone

@@ stale.silent
class: interface
watch: [#candidates, brickyard:src/brickyard/control/dashboard.py#render]

holder {instance} last reported {age} ago

@@ stale.ending
class: interface
watch: [#candidates, brickyard:src/brickyard/control/dashboard.py#render]

holder {instance} is ending

@@ stale.summary
class: interface
watch: [#candidates, brickyard:src/brickyard/control/dashboard.py#render]

{id} held by `{by}` ({instance}), holder looks gone: {title}

@@ stale.action
class: interface
watch: [#candidates, brickyard:src/brickyard/control/dashboard.py#render, brickyard:src/brickyard/daemon/core_starts.py#StartSteps.do_stale]

approve: back in the queue for a fresh instance (a live daemon holder is stopped first); or the holder runs `ab release {id}`

@@ unread.summary
class: interface
watch: [#candidates, brickyard:src/brickyard/control/dashboard.py#render]

decision {id} unread by {missing}: {title}

@@ unread.reason
class: interface
watch: [#candidates, brickyard:src/brickyard/control/dashboard.py#render]

posted {age} ago

@@ unread.action
class: interface
watch: [#candidates, brickyard:src/brickyard/control/dashboard.py#render]

each listed workload runs `ab read {id}`
