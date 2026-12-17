"""Ending the real daemon / console processes a test started, by the records they wrote."""
import os
import time

from brickyard.daemon.console import is_running


def end_recorded(recs):
    """End the process of each record ({pid, ctime, exe}) and wait until it is gone. Only while the pid is still that
    process: one that ended during the test may have left its pid to a child of another xdist worker (R18272)."""
    for rec in recs:
        if is_running(rec):
            try:
                os.kill(rec['pid'], 15)
            except OSError:
                pass
    while any(is_running(rec) for rec in recs):     # R11189: no deadline
        time.sleep(0.1)
