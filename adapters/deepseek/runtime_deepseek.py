"""DeepSeek Runtime adapter (EXPERIMENTAL, ported from PR #1 in R1544; tested only against a fake server): the
tool-calling agent of tool_loop.py (bash / read_file / write_file / end_turn, multi-turn, budget-capped, each turn in its own
worker process, R1569) driven by DeepSeek's Chat Completions API (deepseek_client.py, standard library only).
A task may pick any model of deepseek_client.PRICES (AB_MODEL); `prices` then applies only to the configured model.

Options: those of tool_loop.ToolLoop (model, max_usd, max_steps, tool_timeout, max_tool_output, ledger,
max_output, window) plus the client's: thinking (default true), reasoning_effort (low|high|max), temperature,
base_url, api_key_file (default ~/.config/brickyard/deepseek_api_key), prices, timeout. Credentials:
$DEEPSEEK_API_KEY, else the key file. Spend goes to <runtime_dir>/deepseek_spend.jsonl.
"""
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(os.path.dirname(HERE))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

from tool_loop import ToolLoop  # noqa: E402

CLIENT_KEYS = ('thinking', 'reasoning_effort', 'temperature', 'base_url', 'api_key_file', 'prices', 'timeout')


class DeepSeek(ToolLoop):
    """brickyard Runtime over DeepSeek. Entry point of adapters/deepseek/adapter.json."""
    name = 'deepseek'
    label = 'DeepSeek'

    def __init__(self, model='deepseek-flash', max_output=16384, window=None, client=None, **options):
        self.client_opts = {k: options.pop(k) for k in CLIENT_KEYS if k in options}
        for k in ('location', 'project', 'auth'):     # options of the removed Vertex / Gemini adapters (R12838)
            options.pop(k, None)
        super().__init__(model=model, max_output=max_output, client=client, window=window, **options)

    def worker_options(self, model=None):
        opts = dict(super().worker_options(model), **self.client_opts)
        if opts['model'] != self.model:
            opts.pop('prices', None)         # custom prices are for the configured model
        return opts

    def known_models(self):
        from deepseek_client import PRICES
        return set(PRICES)

    def context_window(self, model):
        from deepseek_client import CONTEXT_WINDOWS
        return CONTEXT_WINDOWS.get(model, 1_000_000)

    def _build_client(self):
        from deepseek_client import DeepSeekClient
        return DeepSeekClient(model=self.model, max_output=self.max_output, **self.client_opts)
