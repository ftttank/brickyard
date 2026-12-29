The words boardclient.py gives an instance. How this file is written: prompttext.py.

@@ service.start
class: interface
watch: [#_start_hint, brickyard:src/brickyard/daemon/core_console.py#ConsoleSteps.board_service]

its launcher, the daemon or the watchdog starts it again by itself: make the same call again after a minute, for up to 5 minutes. Still nothing: `python -m brickyard.boardsvc --family-dir <the family whose console serves this one; no console: this family>` in the background (it keeps running)

@@ service.none
class: interface
watch: [#post, #find_service]

no board service recorded for family {family} (no _runtime/boardsvc.json in it or beside it): `ab` on this machine goes through it and does not read the board files itself (R14784); {start}

@@ service.silent
class: interface
watch: [#post]

the board service of {home} (port {port}, pid {pid}) does not answer ({error}): `ab` on this machine goes through it and does not read the board files itself (R14784); {start}

@@ service.older
class: interface
watch: [#post]

the board service of {home} (pid {pid}) does not know {method} yet (older code; it restarts on new code by itself): {msg}
