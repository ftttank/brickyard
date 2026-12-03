"""Process-creation flags that never put a console window on the user's screen (Windows; no-ops elsewhere).

Why not DETACHED_PROCESS: Windows ignores CREATE_NO_WINDOW when DETACHED_PROCESS is set, so the process runs
with no console at all, and every console program it starts later (git, taskkill, python, a shell) gets a new,
visible console window: the "terminal windows flashing" the user saw (board R88). CREATE_NO_WINDOW alone gives
the process its own hidden console, which its children inherit, and it is still not tied to the parent's
console (closing that one doesn't kill it).
"""
import os

NEW_PROCESS_GROUP = 0x00000200
NO_WINDOW = 0x08000000
BREAKAWAY_FROM_JOB = 0x01000000
BELOW_NORMAL_PRIORITY = 0x00004000


def quiet_kw(low_priority=False):
    """For short helper commands (taskkill, git, a shell): no window. `low_priority`: below-normal CPU priority,
    inherited by its children (R532: the merge queue's test suite must not slow the user's machine down)."""
    if os.name == 'nt':
        return {'creationflags': NO_WINDOW | (BELOW_NORMAL_PRIORITY if low_priority else 0)}
    if low_priority and hasattr(os, 'nice'):
        return {'preexec_fn': lambda: os.nice(10)}
    return {}


def background_kw(breakaway=False):
    """For a long-lived background process: its own process group and hidden console (POSIX: own session)."""
    if os.name == 'nt':
        return {'creationflags': NEW_PROCESS_GROUP | NO_WINDOW | (BREAKAWAY_FROM_JOB if breakaway else 0)}
    return {'start_new_session': True}
