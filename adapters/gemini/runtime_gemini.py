"""Gemini API Runtime adapter (EXPERIMENTAL, ported from PR #1 in R1544; tested only against fakes): the
tool-calling agent of adapters/vertex (bash / read_file / write_file / end_turn, multi-turn, budget-capped) on the
Gemini API with an API key from Google AI Studio, instead of Vertex AI with a service account.

Options: those of runtime_vertex.Vertex (model, max_usd, max_steps, tool_timeout, max_tool_output, ledger,
max_output, window) plus `api_key_file` (default ~/.config/brickyard/gemini_api_key). Credentials, in order:
$GEMINI_API_KEY, $GOOGLE_API_KEY, the key file. Spend goes to <runtime_dir>/gemini_spend.jsonl.
"""
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(os.path.dirname(HERE))
for p in (os.path.join(REPO, 'adapters', 'vertex'), HERE):
    if p not in sys.path:
        sys.path.insert(0, p)

from runtime_vertex import Vertex  # noqa: E402


class Gemini(Vertex):
    """brickyard Runtime over the Gemini API. Entry point of adapters/gemini/adapter.json."""
    name = 'gemini'
    label = 'Gemini'

    def __init__(self, model='gemini-3.8-flash', api_key_file=None, **options):
        for k in ('location', 'project', 'auth'):   # Vertex only; auth is always the API key here
            options.pop(k, None)
        super().__init__(model=model, auth='api_key', api_key_file=api_key_file, **options)
