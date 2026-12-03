"""A stand-in for `codex exec --json` (tests/test_codex_adapter.py): reads the prompt from stdin and prints the JSONL
events of one turn, the shapes of codex-rs/exec/src/exec_events.rs. Records its argv, cwd and environment keys
in $FAKE_CODEX_LOG (one JSON line per run).

The prompt steers it: `FAIL` -> turn.failed, `CRASH` -> exits without events, `SLOW` -> sleeps 30 s first,
`FLAKY` -> an `error` event (a stream retry) before a normal turn.

Like the real 0.171 CLI, `exec resume` rejects the options of `exec` alone after `resume` (exit 2, clap's message).
"""
import json
import os
import sys
import time
import uuid

# `codex exec` options missing from `codex exec resume --help` (checked against the 0.171 binary)
EXEC_ONLY = ('-p', '--profile', '-s', '--sandbox', '-C', '--cd', '--add-dir', '--oss', '--local-provider', '--color',
             '--approve-for-me')


def emit(**e):
    print(json.dumps(e), flush=True)


def main():
    argv = sys.argv[1:]
    prompt = sys.stdin.read()
    log = os.environ.get('FAKE_CODEX_LOG')
    if log:
        with open(log, 'a', encoding='utf-8') as fh:
            fh.write(json.dumps({'argv': argv, 'cwd': os.getcwd(), 'env': sorted(os.environ),
                                 'prompt': prompt}) + '\n')
    if 'resume' in argv:
        for a in argv[argv.index('resume') + 1:]:
            if a.split('=', 1)[0] in EXEC_ONLY:
                print(f"error: unexpected argument '{a.split('=', 1)[0]}' found", file=sys.stderr)
                return 2
    if 'SLOW' in prompt:
        time.sleep(30)
    if 'CRASH' in prompt:
        print('fatal: something broke', file=sys.stderr)
        return 3
    thread = argv[-2] if 'resume' in argv else str(uuid.uuid4())   # resume [options] <thread> -
    emit(type='thread.started', thread_id=thread)
    emit(type='turn.started')
    if 'FAIL' in prompt:
        emit(type='turn.failed', error={'message': 'model refused'})
        return 1
    if 'FLAKY' in prompt:
        emit(type='error', message='Reconnecting... 1/5')
    emit(type='item.started', item={'id': 'item_0', 'type': 'command_execution', 'command': 'python -m brickyard inbox',
                                    'aggregated_output': '', 'exit_code': None, 'status': 'in_progress'})
    emit(type='item.completed', item={'id': 'item_0', 'type': 'command_execution', 'command': 'python -m brickyard inbox',
                                      'aggregated_output': 'R1 open', 'exit_code': 0, 'status': 'completed'})
    emit(type='item.completed', item={'id': 'item_1', 'type': 'file_change', 'status': 'completed',
                                      'changes': [{'path': 'notes.txt', 'kind': 'add'}]})
    emit(type='item.completed', item={'id': 'item_2', 'type': 'agent_message', 'text': 'did: ' + prompt.strip()[:40]})
    emit(type='turn.completed', usage={'input_tokens': 1200, 'cached_input_tokens': 1000, 'output_tokens': 80,
                                       'reasoning_output_tokens': 20})
    return 0


if __name__ == '__main__':
    sys.exit(main())
