"""A stand-in ACP agent for tests/test_acp_adapter.py (R12788): speaks the Agent Client Protocol on stdin/stdout.

Every message it gets goes to $FAKE_ACP_LOG (one JSON line, plus the environment names it saw on initialize).
Prompt text decides the turn: "hang" waits for session/cancel; "crash" exits 3; else one tool call with a permission
request, a two-chunk answer "done: <text>", a usage_update and end_turn. FAKE_ACP_NO_LOAD=1: no loadSession;
FAKE_ACP_AUTH=1: session/new wants a login.
"""
import json
import os
import sys

LOG = os.environ.get('FAKE_ACP_LOG')


def log(entry):
    if LOG:
        with open(LOG, 'a', encoding='utf-8') as fh:
            fh.write(json.dumps(entry, ensure_ascii=False) + '\n')


def send(msg):
    sys.stdout.write(json.dumps(dict(msg, jsonrpc='2.0'), ensure_ascii=False) + '\n')
    sys.stdout.flush()


def read():
    line = sys.stdin.readline()
    if not line:
        sys.exit(0)
    m = json.loads(line)
    log({'got': m.get('method') or 'response', 'id': m.get('id'), 'params': m.get('params'),
         'result': m.get('result'), 'error': m.get('error')})
    return m


def update(sid, u):
    send({'method': 'session/update', 'params': {'sessionId': sid, 'update': u}})


def prompt(m):
    sid = m['params']['sessionId']
    text = ''.join(p.get('text', '') for p in m['params']['prompt'])
    if 'crash' in text:
        sys.exit(3)
    if 'hang' in text:
        while True:
            c = read()
            if c.get('method') == 'session/cancel':
                send({'id': m['id'], 'result': {'stopReason': 'cancelled'}})
                return
    update(sid, {'sessionUpdate': 'tool_call', 'toolCallId': 't1', 'title': 'Shell', 'kind': 'execute',
                 'status': 'pending', 'rawInput': {'command': 'echo hi'}})
    send({'id': 900, 'method': 'session/request_permission',
          'params': {'sessionId': sid, 'toolCall': {'toolCallId': 't1', 'title': 'Shell'},
                     'options': [{'optionId': 'no', 'name': 'Reject', 'kind': 'reject_once'},
                                 {'optionId': 'once', 'name': 'Allow', 'kind': 'allow_once'},
                                 {'optionId': 'always', 'name': 'Always', 'kind': 'allow_always'}]}})
    while True:
        r = read()
        if r.get('id') == 900 and 'method' not in r:
            break
    send({'id': 901, 'method': 'fs/read_text_file', 'params': {'sessionId': sid, 'path': 'x'}})
    while True:
        r = read()
        if r.get('id') == 901 and 'method' not in r:
            break
    update(sid, {'sessionUpdate': 'tool_call_update', 'toolCallId': 't1', 'status': 'completed',
                 'content': [{'type': 'content', 'content': {'type': 'text', 'text': 'hi'}}]})
    update(sid, {'sessionUpdate': 'agent_thought_chunk', 'content': {'type': 'text', 'text': 'thinking'}})
    update(sid, {'sessionUpdate': 'agent_message_chunk', 'content': {'type': 'text', 'text': 'done: '}})
    update(sid, {'sessionUpdate': 'agent_message_chunk', 'content': {'type': 'text', 'text': text[-40:]}})
    update(sid, {'sessionUpdate': 'usage_update', 'used': 1234, 'size': 10000, 'cost': {'amount': 0.01, 'currency': 'USD'}})
    send({'id': m['id'], 'result': {'stopReason': 'end_turn',
                                    'usage': {'inputTokens': 100, 'outputTokens': 20, 'totalTokens': 120}}})


def main():
    n = 0
    while True:
        m = read()
        method = m.get('method')
        if method == 'initialize':
            log({'env': sorted(k for k in os.environ if k.endswith('_KEY') or k.startswith(('AB_', 'VSCODE_'))),
                 'google': {k: v for k, v in os.environ.items() if k.startswith('GOOGLE_')}})
            send({'id': m['id'], 'result': {'protocolVersion': 1, 'authMethods': [],
                                            'agentCapabilities': {'loadSession': os.environ.get('FAKE_ACP_NO_LOAD') != '1'}}})
        elif method == 'authenticate':
            send({'id': m['id'], 'result': {}})
        elif method == 'session/new':
            if os.environ.get('FAKE_ACP_AUTH') == '1':
                send({'id': m['id'], 'error': {'code': -32000, 'message': 'Authentication required'}})
                continue
            n += 1
            send({'id': m['id'], 'result': {'sessionId': f'sess-{os.getpid()}-{n}'}})
        elif method == 'session/load':
            update(m['params']['sessionId'], {'sessionUpdate': 'agent_message_chunk',
                                              'content': {'type': 'text', 'text': 'OLD REPLAY'}})
            send({'id': m['id'], 'result': None})
        elif method == 'session/prompt':
            prompt(m)


if __name__ == '__main__':
    main()
