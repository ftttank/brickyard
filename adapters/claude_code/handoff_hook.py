"""Claude Code adapter: the in-turn checkpoint for daemon instances (R299, R4440).

One signal, said once (R4513), with the sent skill `hook-checkpoint`: the context passed $AB_ROTATE_TOKENS
(policy rotate_at_tokens). Checked after every tool call, so Read/Grep reach it too. R6530: the time signal
(the turn past policy eta_default, AB_CHECKPOINT_S / AB_TURN_T) is gone: in 3 days it led to no mid-task
split (R6495: 0), turns of 14-43 minutes went on past it with work that could not be split.

Hooks get no context size, so it is read from the transcript: input + cache_read + cache_creation tokens of
the last main-chain assistant message. `window_for(model)` is the model's window (1M for every 5.x model and
opus-4-7+, 200k for older ones; AB_HANDOFF_WINDOW or CONTEXT_GUARD_WINDOW overrides), used by
runtime_claude for its context % telemetry.

As a hook:   python handoff_hook.py --checkpoint   (PostToolUse; reads the hook JSON on stdin; prints
             additionalContext when a signal is newly due; always exits 0. The old name `--token-guard`
             was dropped in R4615: any other argument is a silent no-op)

R1305: the 85% rotation prompt for interactive sessions (render / rotation_lines / successor_lines, `--hook`)
was removed with rules_interactive.md: it was never installed, and rotation is the daemon's job.
"""
import json
import os
import re
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(os.path.dirname(HERE))
if os.path.join(REPO, 'src') not in sys.path:
    sys.path.insert(0, os.path.join(REPO, 'src'))

TAIL_BYTES = 4 * 1024 * 1024


def _posix(p):
    return os.path.abspath(p).replace(os.sep, '/')


ABX = f'python "{_posix(os.path.join(HERE, "abx.py"))}"'


# ---------- context size (same method as context_guard.py) ----------
def window_for(model):
    override = os.environ.get('AB_HANDOFF_WINDOW') or os.environ.get('CONTEXT_GUARD_WINDOW')
    if override:
        return int(override)
    if '[1m]' in (model or ''):
        return 1_000_000
    m = re.match(r'claude-(?:opus|sonnet|haiku|fable)-(\d+)(?:-(\d+))?', model or '')
    if not m:
        return 1_000_000
    major, minor = int(m.group(1)), int(m.group(2) or 0)
    if major >= 5 or (major == 4 and 7 <= minor < 100):
        return 1_000_000
    return 200_000


def last_usage(path):
    """-> (used_tokens, model) of the last main-chain assistant message, or None."""
    size = os.path.getsize(path)
    with open(path, 'rb') as f:
        for start in ([max(0, size - TAIL_BYTES), 0] if size > TAIL_BYTES else [0]):
            f.seek(start)
            for raw in reversed(f.read().splitlines()):
                if b'"usage"' not in raw:
                    continue
                try:
                    o = json.loads(raw)
                except ValueError:
                    continue
                if not isinstance(o, dict) or o.get('type') != 'assistant' or o.get('isSidechain'):
                    continue
                msg = o.get('message') or {}
                u = msg.get('usage')
                if not u:
                    continue
                used = (u.get('input_tokens', 0) + u.get('cache_read_input_tokens', 0)
                        + u.get('cache_creation_input_tokens', 0))
                return used, msg.get('model', '')
    return None


# ---------- once-per-crossing state ----------
def _state_path(state_dir, key):
    safe = ''.join(c if c.isalnum() or c in '-_.' else '_' for c in key)[:120] or 'unknown'
    return os.path.join(state_dir, safe + '.json')


def _read_state(path):
    try:
        with open(path, encoding='utf-8') as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return {}


def _write_state(path, st):
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        tmp = f'{path}.{os.getpid()}.tmp'
        with open(tmp, 'w', encoding='utf-8') as fh:
            json.dump(st, fh)
        os.replace(tmp, path)
    except OSError:
        pass   # can't remember: worst case the reminder repeats, it never blocks


def _num(v):
    try:
        return float(v or 0)
    except (TypeError, ValueError):
        return 0.0


def checkpoint_text(transcript_path, ids, limit, env=None, state_dir=None):
    """R4440: the checkpoint for daemon instances, '' when nothing is newly due. Said once (R4513): the context
    past `limit` tokens once per instance (re-armed only when the context falls back under it: cleared /
    compacted). State: AB_HANDOFF_STATE_DIR (default <tmp>/brickyard-handoff), `<instance>-cp.json`.
    Never raises."""
    try:
        env = os.environ if env is None else env
        name = next((i for i in ids if i), None) or os.path.splitext(os.path.basename(transcript_path or ''))[0]
        state_dir = state_dir or env.get('AB_HANDOFF_STATE_DIR') or os.path.join(tempfile.gettempdir(),
                                                                               'brickyard-handoff')
        path = _state_path(state_dir, (name or 'unknown') + '-cp')
        st = _read_state(path)
        new = dict(st)
        used, big = 0, False
        if limit and transcript_path and os.path.isfile(transcript_path):
            found = last_usage(transcript_path)
            if found:
                used = found[0]
                if used < limit:
                    new['tok'] = False
                elif not st.get('tok'):
                    big = new['tok'] = True
        new.pop('turn', None)   # R6530: the time signal's state, from before it was removed
        if new != st:
            _write_state(path, new)
        if not big:
            return ''
        wl, board, plan = env.get('AB_WORKLOAD') or '<workload>', env.get('AB_BOARD') or '', env.get('AB_PLAN_DIR')
        hb = f'{ABX} handoff --board "{_posix(board)}" --as {wl}' if board else f'{ABX} handoff --as {wl}'
        hb += ' write' + (f' --plan-dir "{_posix(plan)}"' if plan else '')   # `{if}` does not nest in the body
        # R2084: the text is the sent skill `hook-checkpoint` (brickyard/actionrules/hook-checkpoint/RULE.md);
        # imported only now, when a reminder is due, not at every tool call
        from brickyard import actionrules
        return actionrules.render('hook-checkpoint', {'plan': bool(plan)}, {
            'context-k': f'{used / 1000:.0f}', 'limit-k': f'{limit / 1000:.0f}', 'handoff': hb,
            'plan': _posix(plan) if plan else ''})[0]
    except Exception:
        return ''


def _checkpoint_main():
    data = json.loads(sys.stdin.buffer.read().decode('utf-8'))
    limit = int(_num(os.environ.get('AB_ROTATE_TOKENS')))
    tp = data.get('transcript_path') or ''
    ids = [i for i in (os.environ.get('AB_INSTANCE', ''), data.get('session_id', '')) if i]
    text = checkpoint_text(tp, ids, limit)
    if text:
        print(json.dumps({'hookSpecificOutput': {'hookEventName': data.get('hook_event_name') or 'PostToolUse',
                                                 'additionalContext': text}}))


if __name__ == '__main__':
    try:
        sys.stdout.reconfigure(encoding='utf-8')
    except Exception:
        pass
    try:
        if len(sys.argv) > 1 and sys.argv[1] == '--checkpoint':
            _checkpoint_main()
    except Exception:
        pass
    sys.exit(0)
