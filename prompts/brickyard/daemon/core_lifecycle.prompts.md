The words core_lifecycle.py gives an instance that goes on after the plan usage limit. How this file is written:
prompttext.py.

@@ limit.moved.why
class: interface
watch: [#LifecycleSteps.limit_resumes, brickyard:src/brickyard/daemon/core_handover.py#HandoverSteps.hand_on]

account {old} is over its plan limit until {until}; the work continues under the selected account {cur}

@@ limit.moved.line
class: interface
watch: [#LifecycleSteps.limit_resumes, brickyard:src/brickyard/daemon/core_handover.py#HandoverSteps.hand_on]

your predecessor was cut off by the plan usage limit of account {old}; you run under account {cur}: continue its item

@@ limit.moved.note
class: interface
watch: [#LifecycleSteps.limit_resumes, brickyard:src/brickyard/daemon/core_handover.py#HandoverSteps.hand_on]

its account {old} hit the plan usage limit; moved to {cur}

@@ limit.resume
class: interface
watch: [#LifecycleSteps.limit_resumes, brickyard:src/brickyard/daemon/core_handover.py#HandoverSteps.deliver]

resume: your last turn was cut off by the plan usage limit, which has reset now; continue the item you hold
