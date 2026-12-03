"""A stand-in for `claude -p --input-format stream-json --output-format stream-json --verbose` (zero tokens):
reads SDK user messages from stdin, one JSON object per line, and answers each with the event shapes the
real CLI streams (system/init once, assistant with usage, rate_limit_event, result with a running
`total_cost_usd` and a per-result `model_usage_since_last_result`). A malformed input line ends it with
exit code 1, as the real input parser does ("Expected message role 'user'").

`FakeClaudeProtocol` = the adapter's ClaudeProtocol with argv pointing here; everything else (encoding,
parsing, telemetry, replies) is the real adapter code.
"""
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
for p in (os.path.join(REPO, 'src'), os.path.join(REPO, 'adapters', 'claude_code')):
    if p not in sys.path:
        sys.path.insert(0, p)

from runtime_claude import ClaudeProtocol  # noqa: E402

MODEL = 'fake-model-1'
TURN_USD = 0.1


class FakeClaudeProtocol(ClaudeProtocol):
    def argv(self, instance_id, workdir, env, name=None, limits=None):
        real = super().argv(instance_id, workdir, env, name, limits)
        return [sys.executable, os.path.abspath(__file__)] + real[1:]


def main():
    args = sys.argv[1:]
    sid = args[args.index('--session-id') + 1] if '--session-id' in args else 'no-session'
    if '--input-format' not in args or args[args.index('--input-format') + 1] != 'stream-json':
        print('fake: wants --input-format stream-json', file=sys.stderr)
        sys.exit(2)

    def out(o):
        sys.stdout.write(json.dumps(o) + '\n')
        sys.stdout.flush()

    total, turn = 0.0, 0
    for line in sys.stdin:
        o = json.loads(line)
        if o.get('type') == 'control_response':
            continue
        msg = o.get('message') or {}
        if o.get('type') != 'user' or msg.get('role') != 'user' or not isinstance(msg.get('content'), (str, list)):
            print(f"Error: Expected message role 'user', got {msg.get('role')!r}", file=sys.stderr)
            sys.exit(1)
        turn += 1
        if turn == 1:
            out({'type': 'system', 'subtype': 'init', 'session_id': sid, 'model': MODEL, 'tools': []})
        text = msg['content'] if isinstance(msg['content'], str) else json.dumps(msg['content'])
        if 'PERMISSION' in text:
            out({'type': 'control_request', 'request_id': f'req-{turn}',
                 'request': {'subtype': 'can_use_tool', 'tool_name': 'Bash'}})
            ans = json.loads(sys.stdin.readline())
            text = f'host said {ans["response"]["subtype"]}'
        used = 100000 * turn
        out({'type': 'rate_limit_event', 'rate_limit_info': {'status': 'allowed', 'utilization': 0.1 * turn}})
        out({'type': 'assistant', 'parent_tool_use_id': None, 'session_id': sid,
             'message': {'model': MODEL, 'usage': {'input_tokens': 10, 'cache_read_input_tokens': used - 10,
                                                   'cache_creation_input_tokens': 0, 'output_tokens': 5}}})
        total += TURN_USD
        out({'type': 'result', 'subtype': 'success', 'is_error': False, 'num_turns': 1, 'session_id': sid,
             'result': f'got: {text}', 'total_cost_usd': round(total, 6),
             'usage': {'input_tokens': 10 * turn, 'output_tokens': 5 * turn},
             'modelUsage': {MODEL: {'contextWindow': 1000000, 'costUSD': round(total, 6)}},
             'model_usage_since_last_result': {MODEL: {'inputTokens': 10, 'outputTokens': 5,
                                                       'cacheReadInputTokens': used - 10,
                                                       'cacheCreationInputTokens': 0, 'costUSD': TURN_USD,
                                                       'contextWindow': 1000000}}})
    sys.exit(0)


if __name__ == '__main__':
    main()
