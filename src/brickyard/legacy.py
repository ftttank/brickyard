"""Compatibility with the provisional name this project had before brickyard (R8704, R8721).

Every place that still knows the old name lives here (plus the src/agentboard import shim and the
shell `ab` shim in the adapters), so a later cleanup deletes one module:

- config_dir(): ~/.config/brickyard; on first use, when only the old ~/.config/agentboard exists, it is
  copied over (into a temp dir, then renamed, so a half copy never counts as done). The old folder is left in
  place: processes started before the rename (old resident supervisors, the old daemon until its restart)
  still read it. The one-time switch (R8704-3) removes it once everything runs on the new name.
- tool_section(): `[tool.brickyard.<name>]` of a parsed pyproject.toml, else the old `[tool.agentboard.<name>]`
  with a note on stderr asking to rename the section.
- is_daemon_brief(): the first line of a daemon brief, under either name (transcripts written before the
  rename say "started by the agentboard daemon").
- LEGACY_TASK_PREFIX: the old name of the Windows watchdog task; installing the new task removes the old one.
"""
import os
import shutil
import sys

NAME = 'brickyard'
OLD_NAME = 'agentboard'
LEGACY_TASK_PREFIX = f'{OLD_NAME} watchdog'


def config_dir(home=None):
    """~/.config/brickyard, filled from ~/.config/agentboard the first time it is asked for. A copy that fails
    (disk, permissions) leaves the new folder absent and returns the old one, so nothing reads empty settings."""
    base = os.path.join(home or os.path.expanduser('~'), '.config')
    new, old = os.path.join(base, NAME), os.path.join(base, OLD_NAME)
    if os.path.exists(new) or not os.path.isdir(old):
        return new
    tmp = f'{new}.migrating-{os.getpid()}'
    try:
        shutil.copytree(old, tmp)
        os.rename(tmp, new)
    except OSError:
        shutil.rmtree(tmp, ignore_errors=True)
        return new if os.path.isdir(new) else old   # another process won the race, else keep reading the old one
    print(f'{NAME}: copied the settings folder {old} to {new} (the project was renamed; the old folder is no '
          f'longer read and can be deleted)', file=sys.stderr)
    return new


def config_path(*parts, home=None):
    return os.path.join(config_dir(home), *parts)


def tool_section(pyproject, name, where='pyproject.toml'):
    """`[tool.brickyard.<name>]` of a parsed pyproject.toml; the old `[tool.agentboard.<name>]` when only that
    one is there (with a note on stderr). None when neither."""
    tool = (pyproject or {}).get('tool') or {}
    if not isinstance(tool, dict):
        return None
    sec = (tool.get(NAME) or {}).get(name) if isinstance(tool.get(NAME), dict) else None
    if sec is not None:
        return sec
    old = tool.get(OLD_NAME)
    sec = old.get(name) if isinstance(old, dict) else None
    if sec is not None:
        print(f'{NAME}: {where} has [tool.{OLD_NAME}.{name}]; it is still read, rename it to '
              f'[tool.{NAME}.{name}]', file=sys.stderr)
    return sec


def is_daemon_brief(text):
    return any(f'started by the {n} daemon' in text for n in (NAME, OLD_NAME))
