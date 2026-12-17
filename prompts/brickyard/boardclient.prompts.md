The words boardclient.py gives an instance. How this file is written: prompttext.py.

@@ service.start
class: interface
watch: [#_start_hint]

start it: `python -m brickyard.boardsvc --family-dir <the family whose console serves this one>` (the daemon's tick and watchdog start it while the console runs)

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
