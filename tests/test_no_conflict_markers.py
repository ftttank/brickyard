"""R14292: no committed file may keep a merge conflict marker.

Static files (src/brickyard/ui/static/*.html, *.css, *.js) are not compiled by Python or tsc, so a
leftover '=======' / '>>>>>>> <commit>' line there (c42164a left one in index.html, which dropped the
end of #help-dlg and nested #ask-dlg inside it) passed every other test. This scans every tracked
text file for a line that is exactly a git conflict marker.
"""

import re
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
# git writes '<<<<<<< <label>', '=======', '>>>>>>> <label>' (and '||||||| <label>' with diff3);
# exactly seven characters, so setext underlines and '==========' separators in test data do not match.
MARKER = re.compile(r"^(<{7}( .*)?|={7}|>{7}( .*)?|\|{7}( .*)?)\r?$")


def _tracked_files():
    if shutil.which("git") is None or not (ROOT / ".git").exists():
        pytest.skip("not a git checkout")
    out = subprocess.run(["git", "-C", str(ROOT), "ls-files", "-z"], capture_output=True, check=True).stdout
    return [ROOT / p for p in out.decode("utf-8").split("\0") if p]


def find_markers(text):
    return [(n, line) for n, line in enumerate(text.split("\n"), 1) if MARKER.match(line)]


def test_marker_pattern():
    assert find_markers("a\n=======\nb") == [(2, "=======")]
    assert find_markers(">>>>>>> 77d1b64 (x)\n") == [(1, ">>>>>>> 77d1b64 (x)")]
    assert find_markers("<<<<<<< HEAD\r\n") == [(1, "<<<<<<< HEAD\r")]
    assert find_markers("==========\n======= x\n>>>>>>>>\n") == []


def test_no_conflict_markers_in_tracked_files():
    bad = []
    for path in _tracked_files():
        if not path.is_file():
            continue
        data = path.read_bytes()
        if b"\0" in data:
            continue  # binary
        for n, line in find_markers(data.decode("utf-8", errors="replace")):
            bad.append(f"{path.relative_to(ROOT).as_posix()}:{n}: {line.strip()[:60]}")
    assert not bad, "merge conflict markers left in committed files:\n" + "\n".join(bad)
