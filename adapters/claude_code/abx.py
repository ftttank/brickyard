"""Run an brickyard module with the Claude Code adapter's identity config, no install needed.

    python <repo>/adapters/claude_code/abx.py ab       <ab args>        (= the `ab` CLI)
    python <repo>/adapters/claude_code/abx.py handoff  <handoff args>

Sets PYTHONPATH-equivalent and AB_CONFIG (adapter config.toml: instance = oldest id of this
conversation's session chain, plan = the armed plan) unless already set. Also sets AB_CMD so that
rendered briefs name a command that works in a fresh session without `ab` on PATH.
"""
import os
import runpy
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(os.path.dirname(HERE))
MODULES = {'ab': 'brickyard', 'handoff': 'brickyard.handoff'}


def cmd_prefix():
    """Shell-ready command for this shim (forward slashes work in both Bash and PowerShell)."""
    return f'python "{os.path.abspath(__file__).replace(os.sep, "/")}"'


def main():
    if len(sys.argv) < 2 or sys.argv[1] not in MODULES:
        print(f'usage: abx.py {{{"|".join(MODULES)}}} ...', file=sys.stderr)
        return 2
    sys.path.insert(0, os.path.join(REPO, 'src'))
    os.environ.setdefault('AB_CONFIG', os.path.join(HERE, 'config.toml'))
    os.environ.setdefault('AB_CMD', f'{cmd_prefix()} ab')
    mod = MODULES[sys.argv[1]]
    sys.argv = [mod] + sys.argv[2:]
    runpy.run_module(mod, run_name='__main__', alter_sys=True)
    return 0


if __name__ == '__main__':
    sys.exit(main())
