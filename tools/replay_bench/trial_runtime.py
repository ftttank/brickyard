"""How every arm starts Claude Code: the live adapter with the bench's one set of model, tools and rules on top.

- `Board`: the runtime the trial family's daemon loads (policy runtime.adapter), brickyard's hooks and brief included.
- `PlainCli`: argv and environment for the sessions of the `lead` and `fresh` arms: same flags, no brickyard hooks.

Both drop PYTHONPATH: it would name the pinned brickyard, and an old test suite would then test (and show) later code.
Loaded by path in the daemon and in each supervisor, from the pinned copy."""
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(os.path.dirname(HERE))
for _p in (HERE, os.path.join(REPO, 'adapters', 'claude_code'), os.path.join(REPO, 'src')):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import common  # noqa: E402
import runtime_claude as rc  # noqa: E402


def options(mcp_file):
    return {'permission_mode': common.PERMISSION_MODE, 'model': common.MODEL, 'effort': common.EFFORT,
            'tools': list(common.TOOLS), 'extra_allowed_tools': list(common.ALLOW),
            'disallowed_tools': list(common.DENY), 'extra_args': ['--mcp-config', common.posix(mcp_file)]}


class TrialCli(rc.ClaudeRuntime):
    def child_env(self, env):
        e = super().child_env(env)
        e.pop('PYTHONPATH', None)
        return e


class PlainCli(TrialCli):
    def default_allowed(self):
        return []

    def instance_settings(self, env, hook_url=None):
        return {'autoMemoryEnabled': False, 'attribution': {'commit': '', 'pr': ''}}

    def child_env(self, env):
        return {k: v for k, v in super().child_env(env).items() if not k.startswith(('AB_', 'RB_'))}


class TrialProtocol(rc.ClaudeProtocol):
    def __init__(self, **opts):
        self.cli = TrialCli(**opts)


class Board(rc.ClaudeResidentRuntime):
    def __init__(self, **opts):
        super().__init__(**opts)
        proto = dict(self.protocol_options)
        self.cli = TrialCli(**proto)
        self.protocol = TrialProtocol(**proto)
        self.protocol_spec = f'{os.path.abspath(__file__)}:TrialProtocol'
