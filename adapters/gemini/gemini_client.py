"""Gemini as an brickyard ModelClient (REST): on Vertex AI with a service account, or on the Gemini API with an
API key (Google AI Studio). The request body (contents, tools, generationConfig) is the same for both.

Credentials are loaded in-process and never printed. `auth`:
  vertex   a service-account JSON from the environment only (no default file): AB_GEMINI_SA_FILE (a plain SA
           json), or AB_GEMINI_SECRETS (a json file with key `vertexai_service_account_json`: a list of
           {value, active} entries)
  api_key  $GEMINI_API_KEY, else $GOOGLE_API_KEY, else the file `api_key_file` (default
           ~/.config/brickyard/gemini_api_key, one line)
  auto     vertex when one of its variables is set, else api_key (the default)
`requests` is needed for real calls (and google-auth for vertex); both are imported on first use, so the module
imports without them. (Ported from PR #1, R1544.)

Prices: Google's Vertex pricing page, global endpoint, read 2026-11-17 (USD per 1M tokens). The same table is used
for the Gemini API, so its cost figures are estimates.
"""
import json
import os
import sys
import random
import threading
import time

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), 'src'))
from brickyard import confdir  # noqa: E402
from brickyard.llm import Reply, Slots, Usage  # noqa: E402

PRICES = {  # model: (input, cached input, output)
    'gemini-3.8-flash': (0.75, 0.075, 3.75),
    'gemini-3.7-flash': (0.75, 0.075, 3.75),
    'gemini-3.6-flash': (0.75, 0.075, 3.75),
    'gemini-3.5-flash': (1.50, 0.15, 9.00),
    'gemini-3.1-pro-preview': (2.00, 0.20, 12.00),   # prompts <= 200k
    'gemini-3.1-flash-lite': (0.25, 0.025, 1.50),
}


def _load_sa():
    p = os.environ.get('AB_GEMINI_SA_FILE')
    if p:
        with open(p, encoding='utf-8') as fh:
            return json.load(fh)
    p = os.environ.get('AB_GEMINI_SECRETS')
    if not p:
        raise RuntimeError('no Vertex credentials: set AB_GEMINI_SA_FILE (a service-account json) '
                           'or AB_GEMINI_SECRETS (a json with key vertexai_service_account_json)')
    with open(p, encoding='utf-8') as fh:
        sec = json.load(fh)
    entries = sec['vertexai_service_account_json']
    entry = next((e for e in entries if e.get('active')), entries[0])
    return json.loads(entry['value'])


API_KEY_FILE = confdir.config_path('gemini_api_key')
API_URL = 'https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent'


def has_vertex_credentials(env=None):
    env = os.environ if env is None else env
    return bool(env.get('AB_GEMINI_SA_FILE') or env.get('AB_GEMINI_SECRETS'))


def load_api_key(api_key_file=None, env=None):
    """-> the Gemini API key, or None. $GEMINI_API_KEY, $GOOGLE_API_KEY, then the key file."""
    env = os.environ if env is None else env
    for k in ('GEMINI_API_KEY', 'GOOGLE_API_KEY'):
        if (env.get(k) or '').strip():
            return env[k].strip()
    try:
        with open(os.path.expanduser(api_key_file or API_KEY_FILE), encoding='utf-8') as fh:
            return fh.read().strip() or None
    except OSError:
        return None


class GeminiClient:
    def __init__(self, model='gemini-3.8-flash', location='global', temperature=0.2, thinking_budget=None,
                 max_output=2048, timeout=180, thinking_level='low', auth='auto', api_key_file=None):
        if model not in PRICES:
            raise ValueError(f'no price for {model}; add it to PRICES from the official page first')
        if auth not in ('auto', 'vertex', 'api_key'):
            raise ValueError(f'auth {auth!r}: auto, vertex or api_key')
        self.model, self.location, self.temperature = model, location, temperature
        self.thinking_budget, self.max_output, self.timeout = thinking_budget, max_output, timeout
        self.thinking_level = thinking_level
        self._cred = self._api_key = None
        if auth == 'vertex' or (auth == 'auto' and has_vertex_credentials()):
            info = _load_sa()
            from google.oauth2 import service_account
            self.auth = 'vertex'
            self.project = info['project_id']
            self._cred = service_account.Credentials.from_service_account_info(
                info, scopes=['https://www.googleapis.com/auth/cloud-platform'])
            host = 'aiplatform.googleapis.com' if location == 'global' else f'{location}-aiplatform.googleapis.com'
            self.url = (f'https://{host}/v1/projects/{self.project}/locations/{location}'
                        f'/publishers/google/models/{model}:generateContent')
        else:
            self._api_key = load_api_key(api_key_file)
            if not self._api_key:
                raise RuntimeError('no Gemini credentials: set GEMINI_API_KEY (or put the key in '
                                   f'{api_key_file or API_KEY_FILE}), or AB_GEMINI_SA_FILE / AB_GEMINI_SECRETS '
                                   'for Vertex AI')
            self.auth = 'api_key'
            self.project = None
            self.url = API_URL.format(model=model)

    # ---------- pricing ----------
    def cost(self, prompt, cached, output):
        pin, pcached, pout = PRICES[self.model]
        return ((prompt - cached) * pin + cached * pcached + output * pout) / 1e6

    def estimate_usd(self, system, messages, tools, max_output):
        chars = len(system) + len(json.dumps(tools)) + sum(len(json.dumps(m, ensure_ascii=False, default=str)) for m in messages)
        prompt = chars / 2.5          # conservative: CJK-heavy text tokenizes densely
        return self.cost(prompt, 0, max_output)   # maxOutputTokens caps response + reasoning together

    # ---------- request mapping ----------
    def _contents(self, messages):
        out = []
        for m in messages:
            if m['role'] == 'user':
                out.append({'role': 'user', 'parts': [{'text': m['content']}]})
            elif m['role'] == 'assistant':
                parts = m.get('raw') or (
                    ([{'text': m['content']}] if m.get('content') else [])
                    + [{'functionCall': {'name': c['name'], 'args': c['args']}} for c in m.get('tool_calls', [])])
                if not parts:                     # an empty model reply can't be sent back (400: no parts)
                    parts = [{'text': '(no response)'}]
                out.append({'role': 'model', 'parts': parts})
            elif m['role'] == 'tool':
                part = {'functionResponse': {'name': m['name'], 'response': {'result': m['content']}}}
                if out and out[-1]['role'] == 'user' and all('functionResponse' in p for p in out[-1]['parts']):
                    out[-1]['parts'].append(part)
                else:
                    out.append({'role': 'user', 'parts': [part]})
        return out

    def complete(self, system, messages, tools):
        body = {
            'contents': self._contents(messages),
            'generationConfig': {'temperature': self.temperature, 'maxOutputTokens': self.max_output},
        }
        if system:
            body['systemInstruction'] = {'parts': [{'text': system}]}
        if tools:
            body['tools'] = [{'functionDeclarations': [
                {'name': t['name'], 'description': t['description'], 'parameters': t['parameters']} for t in tools]}]
        if self.thinking_level:
            body['generationConfig']['thinkingConfig'] = {'thinkingLevel': self.thinking_level}
        elif self.thinking_budget is not None:
            body['generationConfig']['thinkingConfig'] = {'thinkingBudget': self.thinking_budget}
        data = self._post(body)
        cand = (data.get('candidates') or [{}])[0]
        parts = (cand.get('content') or {}).get('parts') or []
        text = ''.join(p.get('text', '') for p in parts if not p.get('thought'))
        calls = [{'id': f'c{i}', 'name': p['functionCall']['name'], 'args': p['functionCall'].get('args') or {}}
                 for i, p in enumerate(parts) if 'functionCall' in p]
        um = data.get('usageMetadata') or {}
        prompt = um.get('promptTokenCount', 0)
        cached = um.get('cachedContentTokenCount', 0)
        output = um.get('candidatesTokenCount', 0) + um.get('thoughtsTokenCount', 0)
        usage = Usage(prompt, cached, output, self.cost(prompt, cached, output))
        msg = {'role': 'assistant', 'content': text, 'tool_calls': calls, 'raw': parts,
               'finish': cand.get('finishReason')}
        return Reply(msg, usage)

    def _headers(self):
        if self._api_key:
            return {'x-goog-api-key': self._api_key}    # a header, not ?key=: URLs end up in logs and errors
        if not self._cred.valid:
            import google.auth.transport.requests as gtr
            with _CRED_LOCK:
                if not self._cred.valid:
                    self._cred.refresh(gtr.Request())
        return {'Authorization': 'Bearer ' + self._cred.token}

    def _post(self, body, tries=12):
        import requests
        where = 'Vertex' if self.auth == 'vertex' else 'Gemini API'
        for k in range(tries):
            try:
                headers = self._headers()
                with _INFLIGHT:          # cap on concurrent requests across processes (quota is per project / key)
                    r = requests.post(self.url, json=body, timeout=self.timeout, headers=headers)
            except (requests.exceptions.Timeout, requests.exceptions.ConnectionError):
                if k < tries - 1:
                    time.sleep(_backoff(k))
                    continue
                raise
            if r.status_code == 200:
                return r.json()
            if r.status_code in (429, 500, 503) and k < tries - 1:
                RATE_EVENTS['retries'] += 1
                ra = r.headers.get('Retry-After')
                time.sleep(float(ra) if ra and ra.replace('.', '', 1).isdigit() else _backoff(k))
                continue
            raise RuntimeError(f'{where} {r.status_code}: {r.text[:500]}')


def _backoff(k):
    return min(180.0, 5.0 * 2 ** k) * (0.5 + random.random())   # 1.5-4.5 s, 3-9 s, ... capped near 90 s


# every worker process takes a slot here, so the cap holds for all instances of this user together
# (those that see the same temp directory; see brickyard.llm.Slots)
_INFLIGHT = Slots('gemini-requests', int(os.environ.get('AB_GEMINI_MAX_INFLIGHT', '6')))
_CRED_LOCK = threading.Lock()
RATE_EVENTS = {'retries': 0}
