"""DeepSeek as an brickyard ModelClient: the OpenAI-compatible Chat Completions API with tool calls, standard
library only (urllib). EXPERIMENTAL: ported from PR #1 in R1544 and tested only against a local fake server.

Facts as PR #1 states them from DeepSeek's API docs (api-docs.deepseek.com, "read 2026-11-23"; not re-checked here):
- Models: `deepseek-flash` and `deepseek-v4-pro`, both 1M context. `deepseek-v4-flash` is still accepted and
  billed as Flash.
- Thinking is on by default (`thinking: {type: enabled|disabled}`, `reasoning_effort: low|high|max`). When a
  request carries `tools`, the `reasoning_content` of every earlier assistant message must be sent back, else
  the API answers 400. This client keeps it in the message's `raw` and always sends it back.
- Prices per 1M tokens (cache hit, cache miss, output), peak and off-peak; off-peak is half. Peak hours are
  01:00-04:00 and 06:00-10:00 UTC, Monday to Friday (holidays not modelled: billed at the peak estimate).

Credentials, never printed: $DEEPSEEK_API_KEY, else the file `api_key_file` (default
~/.config/brickyard/deepseek_api_key, one line).
"""
import json
import os
import random
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), 'src'))
from brickyard import confdir  # noqa: E402
from brickyard.llm import Reply, Slots, Usage  # noqa: E402

BASE_URL = 'https://api.deepseek.com'
API_KEY_FILE = confdir.config_path('deepseek_api_key')
# model: {'peak': (cache hit, cache miss, output), 'off': (...)} in USD per 1M tokens
PRICES = {
    'deepseek-flash': {'peak': (0.006, 0.30, 1.20), 'off': (0.003, 0.15, 0.60)},
    'deepseek-v4-pro': {'peak': (0.044, 1.32, 3.96), 'off': (0.022, 0.66, 1.98)},
}
PRICES['deepseek-v4-flash'] = PRICES['deepseek-flash']   # legacy name, served and billed as Flash
CONTEXT_WINDOWS = {'deepseek-flash': 1_000_000, 'deepseek-v4-pro': 1_000_000, 'deepseek-v4-flash': 1_000_000}
PEAK_HOURS = ((1, 4), (6, 10))   # UTC, Monday-Friday


def is_peak(t=None):
    d = datetime.fromtimestamp(time.time() if t is None else t, timezone.utc)
    return d.weekday() < 5 and any(a <= d.hour < b for a, b in PEAK_HOURS)


def load_api_key(api_key_file=None, env=None):
    env = os.environ if env is None else env
    if (env.get('DEEPSEEK_API_KEY') or '').strip():
        return env['DEEPSEEK_API_KEY'].strip()
    try:
        with open(os.path.expanduser(api_key_file or API_KEY_FILE), encoding='utf-8') as fh:
            return fh.read().strip() or None
    except OSError:
        return None


class DeepSeekClient:
    def __init__(self, model='deepseek-flash', max_output=16384, thinking=True, reasoning_effort=None,
                 temperature=None, base_url=BASE_URL, api_key=None, api_key_file=None, timeout=600, prices=None,
                 clock=None):
        if prices is None and model not in PRICES:
            raise ValueError(f'no price for {model}: pass prices={{"peak": [hit, miss, out], "off": [...]}} '
                             '(USD per 1M tokens) from the official pricing page')
        self.model, self.max_output, self.timeout = model, int(max_output), float(timeout)
        self.thinking, self.reasoning_effort, self.temperature = thinking, reasoning_effort, temperature
        self.url = base_url.rstrip('/') + '/chat/completions'
        self.prices = {k: tuple(v) for k, v in (prices or PRICES[model]).items()}
        self.clock = clock or time.time
        self._key = api_key or load_api_key(api_key_file)
        if not self._key:
            raise RuntimeError('no DeepSeek API key: set DEEPSEEK_API_KEY or put the key in '
                               f'{api_key_file or API_KEY_FILE}')

    # ---------- pricing ----------
    def cost(self, prompt, hit, output, t=None):
        p_hit, p_miss, p_out = self.prices['peak' if is_peak(t if t is not None else self.clock()) else 'off']
        return (hit * p_hit + max(0, prompt - hit) * p_miss + output * p_out) / 1e6

    def estimate_usd(self, system, messages, tools, max_output):
        chars = len(system) + len(json.dumps(tools)) + sum(len(json.dumps(m, ensure_ascii=False, default=str))
                                                          for m in messages)
        p_hit, p_miss, p_out = self.prices['peak']        # worst case: peak rate, nothing cached
        return (chars / 2.5 * p_miss + max_output * p_out) / 1e6

    # ---------- request mapping ----------
    def messages(self, system, messages):
        out = [{'role': 'system', 'content': system}] if system else []
        for m in messages:
            if m['role'] == 'user':
                out.append({'role': 'user', 'content': m['content']})
            elif m['role'] == 'assistant':
                raw = m.get('raw') if isinstance(m.get('raw'), dict) else {}
                msg = {'role': 'assistant', 'content': m.get('content') or ''}
                calls = raw.get('tool_calls') or [
                    {'id': c['id'], 'type': 'function',
                     'function': {'name': c['name'], 'arguments': json.dumps(c.get('args') or {}, ensure_ascii=False)}}
                    for c in m.get('tool_calls') or []]
                if calls:
                    msg['tool_calls'] = calls
                if raw.get('reasoning_content'):
                    msg['reasoning_content'] = raw['reasoning_content']   # required back whenever tools are sent
                out.append(msg)
            elif m['role'] == 'tool':
                out.append({'role': 'tool', 'tool_call_id': m['tool_call_id'], 'content': m['content']})
        return out

    def body(self, system, messages, tools):
        b = {'model': self.model, 'messages': self.messages(system, messages), 'max_tokens': self.max_output,
             'stream': False, 'thinking': {'type': 'enabled' if self.thinking else 'disabled'}}
        if self.thinking and self.reasoning_effort:
            b['reasoning_effort'] = self.reasoning_effort
        if self.temperature is not None:
            b['temperature'] = self.temperature
        if tools:
            b['tools'] = [{'type': 'function', 'function': {'name': t['name'], 'description': t['description'],
                                                            'parameters': t['parameters']}} for t in tools]
        return b

    def complete(self, system, messages, tools):
        t0 = self.clock()
        data = self._post(self.body(system, messages, tools))
        choice = (data.get('choices') or [{}])[0]
        msg = choice.get('message') or {}
        calls = []
        for i, c in enumerate(msg.get('tool_calls') or []):
            fn = c.get('function') or {}
            try:
                args = json.loads(fn.get('arguments') or '{}')
            except ValueError:
                args = {'_unparsed': fn.get('arguments')}
            calls.append({'id': c.get('id') or f'c{i}', 'name': fn.get('name'),
                          'args': args if isinstance(args, dict) else {}})
        u = data.get('usage') or {}
        prompt = int(u.get('prompt_tokens') or 0)
        hit = u.get('prompt_cache_hit_tokens')
        if hit is None:
            hit = (u.get('prompt_tokens_details') or {}).get('cached_tokens') or 0
        output = int(u.get('completion_tokens') or 0)
        usage = Usage(prompt, int(hit), output, self.cost(prompt, int(hit), output, t0))
        raw = {k: msg[k] for k in ('content', 'reasoning_content', 'tool_calls') if msg.get(k)}
        return Reply({'role': 'assistant', 'content': msg.get('content') or '', 'tool_calls': calls, 'raw': raw,
                      'finish': choice.get('finish_reason')}, usage)

    def _post(self, body, tries=8):
        data = json.dumps(body, ensure_ascii=False).encode('utf-8')
        for k in range(tries):
            req = urllib.request.Request(self.url, data=data, method='POST', headers={
                'Content-Type': 'application/json', 'Accept': 'application/json',
                'Authorization': 'Bearer ' + self._key})
            try:
                with _INFLIGHT, urllib.request.urlopen(req, timeout=self.timeout) as r:
                    return json.loads(r.read().decode('utf-8'))
            except urllib.error.HTTPError as e:
                text = e.read().decode('utf-8', 'replace')[:500]
                if e.code in (429, 500, 502, 503) and k < tries - 1:
                    ra = e.headers.get('Retry-After') if e.headers else None
                    time.sleep(float(ra) if ra and ra.replace('.', '', 1).isdigit() else _backoff(k))
                    continue
                raise RuntimeError(f'DeepSeek {e.code}: {text}') from None
            except (urllib.error.URLError, TimeoutError, ConnectionError) as e:
                if k < tries - 1:
                    time.sleep(_backoff(k))
                    continue
                raise RuntimeError(f'DeepSeek unreachable: {e}') from None


def _backoff(k):
    return min(120.0, 2.0 * 2 ** k) * (0.5 + random.random())


# every worker process takes a slot here, so the cap holds for all instances of this user together
# (those that see the same temp directory; see brickyard.llm.Slots)
_INFLIGHT = Slots('deepseek-requests',int(os.environ.get('AB_DEEPSEEK_MAX_INFLIGHT', '8')))
