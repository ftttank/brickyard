The words of the board service (boardsvc.py) an instance reads: why its `ab` call was refused. How this file is written: prompttext.py.

@@ hostrun.not-live
class: interface
watch: [#Service.hostrun_call]

not a live instance of this board

@@ hostrun.only-ab
class: interface
watch: [#Service.hostrun_call]

this token answers only `ab` calls

@@ executor.not-open
class: interface
watch: [#who, brickyard:src/brickyard/memberwork.py#EXECUTOR_CALLS]

not open to an executor: its token is only for work on its member's cards
