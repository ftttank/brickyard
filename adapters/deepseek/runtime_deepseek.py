"""DeepSeek Runtime adapter (R12789, replaces the own tool loop of R1544): the Claude Code adapter
(adapters/claude_code/runtime_claude.py, `ClaudeCode`) with its `api` option pointed at DeepSeek's
Anthropic-compatible endpoint, as DeepSeek's own docs set Claude Code up
(https://api-docs.deepseek.com/quick_start/agent_integrations/claude_code). Same hooks, permissions, resident
supervisor and brief as Claude instances; only the endpoint, the key and the model names differ.

Options: those of ClaudeCode (mode, permissions, tools, model, ...) plus `api_key_file` (default
~/.config/brickyard/deepseek_api_key) and `base_url` (default DeepSeek's Anthropic endpoint). Credentials:
$DEEPSEEK_API_KEY, else the key file. No Claude login or account token is ever passed to it (runtime_claude.api_env).
"""
import functools
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(os.path.dirname(HERE))
CLAUDE_DIR = os.path.join(REPO, 'adapters', 'claude_code')
if CLAUDE_DIR not in sys.path:
    sys.path.insert(0, CLAUDE_DIR)
if os.path.join(REPO, 'src') not in sys.path:
    sys.path.insert(0, os.path.join(REPO, 'src'))

from brickyard import confdir  # noqa: E402
from runtime_claude import ClaudeCode  # noqa: E402

BASE_URL = 'https://api.deepseek.com/anthropic'
KEY_ENV = 'DEEPSEEK_API_KEY'
API_KEY_FILE = confdir.config_path('deepseek_api_key')
DEFAULT_MODEL = 'deepseek-flash'
# DeepSeek's Claude Code page: every model slot the CLI may use (aliases, sub-agents, its small fast model) set to a
# DeepSeek model; [1m] tells the CLI the window is 1M tokens, and it compacts at 768k as that page advises
MODEL_ENV = {
    'ANTHROPIC_MODEL': f'{DEFAULT_MODEL}[1m]',
    'ANTHROPIC_DEFAULT_OPUS_MODEL': f'{DEFAULT_MODEL}[1m]',
    'ANTHROPIC_DEFAULT_SONNET_MODEL': f'{DEFAULT_MODEL}[1m]',
    'ANTHROPIC_DEFAULT_HAIKU_MODEL': DEFAULT_MODEL,
    'CLAUDE_CODE_SUBAGENT_MODEL': DEFAULT_MODEL,
    'CLAUDE_CODE_AUTO_COMPACT_WINDOW': '786432',
}
# options of the own tool loop removed in R12789 (and of the Vertex / Gemini adapters, R12838): dropped, so a policy
# written for them still loads
OLD_OPTIONS = ('thinking', 'reasoning_effort', 'temperature', 'prices', 'timeout', 'max_usd', 'max_steps',
               'tool_timeout', 'max_tool_output', 'ledger', 'max_output', 'window', 'location', 'project', 'auth')


def _tagged(fn):
    """The handle names its agent, as the Codex and ACP adapters' handles do. The instance id is a UUID like a
    Claude one, so a reader of instances.json (the VS Code extension) would otherwise take it for a Claude
    conversation and resume it with the user's own Claude login."""
    @functools.wraps(fn)
    def run(*args, **kw):
        return dict(fn(*args, **kw), agent='deepseek')
    return run


def DeepSeek(mode='resident', base_url=BASE_URL, api_key_file=None, **options):
    """Entry point of adapters/deepseek/adapter.json: ClaudeCode on DeepSeek's endpoint."""
    for k in OLD_OPTIONS:
        options.pop(k, None)
    if base_url.rstrip('/') == 'https://api.deepseek.com':   # the old adapter's OpenAI-format default
        base_url = BASE_URL
    options.setdefault('ask_model', DEFAULT_MODEL)
    options['api'] = {'base_url': base_url, 'key_env': KEY_ENV, 'key_file': api_key_file or API_KEY_FILE,
                      'label': 'DeepSeek', 'env': dict(MODEL_ENV, **((options.get('api') or {}).get('env') or {}))}
    rt = ClaudeCode(mode=mode, **options)
    rt.name = 'deepseek'
    rt.label = 'DeepSeek'
    rt.start, rt.send = _tagged(rt.start), _tagged(rt.send)
    return rt
