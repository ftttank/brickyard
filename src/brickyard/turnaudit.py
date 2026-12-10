"""What went wrong inside one agent turn, read from the turn's raw output, not from what the agent reports (R315).

Input: the turn's tool events, as a runtime protocol's optional `tool_events(event)` gives them (full text, not
clipped):
    {'kind': 'tool', 'id': <tool_use id>, 'tool': 'Bash', 'text': <main argument, e.g. the command>}
    {'kind': 'tool_result', 'id': <tool_use id>, 'text': <full output>, 'error': bool}

Output of `audit(events)`:
    {'tool_errors': int,                     every tool result marked as an error (denials included)
     'denied': [{'tool', 'text', 'key'}],    the calls refused by a permission check (key: see denial_key)
     'errors': [{'tool', 'text', 'out'}],    the other failed calls (first lines of their output)
     'pytest': [{'cmd', 'passed', 'failed', 'errors', 'skipped', 'failed_names'}],   each pytest run, in order
     'parallel': {'calls', 'messages', 'max', 'serial'}}   tool calls per assistant message (parallelism();
                                             R1425); serial: lone lookups that could have joined the one before

`gate(runs, result_text)` is the merge rule: the last full-suite run must have 0 failures, or every failure
must be named in the result and pass in a later run of the same turn (the "it's flaky" evidence).
"""
import re

DENIED_RE = re.compile(r'permission\b[^\n]{0,80}\bdenied|denied by (?:the )?(?:auto|classifier|hook|policy)|'
                       r'blocked by (?:the )?(?:auto|classifier|hook|permission)', re.I)
# R9565: pytest >= 9 adds `15 subtests passed` to the line once a test uses subTest; without `subtests? ` the
# whole line missed, every failed name was lost and the merge queue took a flaky test for base broken (R9564)
SUMMARY_RE = re.compile(r'^[=\s]*((?:\d+ (?:subtests? )?(?:failed|passed|errors?|skipped|xfailed|xpassed|warnings?|'
                        r'deselected|rerun)(?:, |\s)?)+)\s*in [\d.]+s', re.M)
COUNT_RE = re.compile(r'(\d+) (failed|passed|errors?|skipped)')
FAILED_RE = re.compile(r'^(?:FAILED|ERROR) (\S+?)(?: - .*)?$', re.M)


def is_denial(text):
    return bool(DENIED_RE.search(text or ''))


# R7619 (R7615): a runtime's auto-mode classifier may say why: "… denied by the … auto mode classifier.
# Reason: [Undermining Oversight]. …" (a category, e.g. [Unauthorized Access]); a refusal for lack of a grant
# (no approval surface headless) has no such line.
REASON_RE = re.compile(r'\bReason: (\[[^\]\n]{1,80}\]|[^\n]{1,160}?)(?:\.\s|\.?$)', re.M)


def denial_reason(text):
    """The reason a refusal gives (the classifier's category), or None."""
    m = REASON_RE.search(text or '')
    return m.group(1).strip() if m else None


WORD_RE = re.compile(r'''(?:"[^"]*"|'[^']*'|[^\s"']|["'])+''')


def denial_key(tool, text):
    """The same kind of call: the tool and the command's first two words, after any leading `cd <dir> &&`.
    `Bash: git push`, `Bash: python -m`, `Write`."""
    t = (text or '').strip()
    t = re.sub(r'^(?:(?:cd|Set-Location)\s+(?:"[^"]*"|\S+)\s*(?:&&|;)\s*)+', '', t)
    t = re.sub(r'^(?:\w+=(?:"[^"]*"|\'[^\']*\'|\S*)\s*;?\s*)+', '', t)       # VAR=... prefixes
    # R13378: a quoted argument is one word, spaces and all (`git -C "D:/x v1.1/Sub" commit` is a commit,
    # not `git Sub`); a quote left open (a clipped command) is taken as a plain character
    words = [re.sub('["\']', '', w) for w in WORD_RE.findall(t)]
    if tool not in ('Bash', 'PowerShell') or not words:
        return tool or 'tool'
    head, rest = words[0].replace('\\', '/').rsplit('/', 1)[-1], words[1:]
    if head == 'git':
        while rest[:1] in (['-C'], ['-c']):
            rest = rest[2:]
    elif re.match(r'python[\d.]*(?:\.exe)?$|py$', head):
        while rest and rest[0].startswith('-') and rest[0] != '-m' and rest[0] != '-c':
            rest = rest[1:]
        if rest[:1] == ['-m']:
            rest = rest[1:]
    nxt = rest[0].replace('\\', '/').rsplit('/', 1)[-1] if rest else ''
    return f'{tool}: {head} {nxt}'.rstrip()


def pytest_run(cmd, out):
    """-> {passed, failed, errors, skipped, failed_names} from pytest's summary line, or None if `out` has none."""
    out = re.sub(r'\r\n?', '\n', out or '')    # R7874: Windows CRLF output; `$` in FAILED_RE would miss every name
    m = None
    for m in SUMMARY_RE.finditer(out):
        pass
    if m is None:
        return None
    n = {'passed': 0, 'failed': 0, 'errors': 0, 'skipped': 0}
    for c, k in COUNT_RE.findall(m.group(1)):
        n['errors' if k.startswith('error') else k] += int(c)
    names = [x.replace('\\', '/') for x in FAILED_RE.findall(out)]
    return dict(n, cmd=cmd, failed_names=list(dict.fromkeys(names)))


def parallelism(events):
    """How many tool calls the agent sent per assistant message (R1425): calls of one message share the event's
    `msg` id (a protocol without it: each call counts as its own message).
    -> {'calls': n, 'messages': messages with at least one call, 'max': most calls in one message}."""
    per = {}
    for i, ev in enumerate(events):
        if ev.get('kind') == 'tool':
            k = ev.get('msg') or ('#', i)
            per[k] = per.get(k, 0) + 1
    return {'calls': sum(per.values()), 'messages': len(per), 'max': max(per.values(), default=0),
            'serial': serial_lookups(events)}


LOOKUP_TOOLS = ('Read', 'Grep', 'Glob')
LOOKUP_CMDS = {'ls', 'cat', 'head', 'tail', 'grep', 'rg', 'find', 'wc', 'sed', 'git log', 'git show', 'git status',
               'git diff', 'git branch', 'git blame', 'git grep', 'git rev-parse', 'git ls-files', 'git worktree'}
TOKEN_RE = re.compile(r'[\w.:/\\-]{6,}')


def is_lookup(tool, text):
    """A read-only look (Read/Grep/Glob, or a shell `ls`/`cat`/`grep`/`git log|show|status|diff…`), the kind of
    call that can go into one message with the next one when the next does not need its output (R6694)."""
    if tool in LOOKUP_TOOLS:
        return True
    if tool not in ('Bash', 'PowerShell'):
        return False
    key = denial_key(tool, text).split(': ', 1)[-1]
    return key in LOOKUP_CMDS or key.split(' ')[0] in LOOKUP_CMDS


def serial_lookups(events):
    """R6694: messages that could have been sent with the message before them: both messages hold exactly one call,
    both calls are lookups (is_lookup), and the later call's argument uses no word (6+ characters: a path, a
    sha, a name) that the earlier call's output has and its argument has not. An upper bound on "sent one by one
    though independent" (a choice made after reading the output is not seen); the same count before and after a
    change is comparable."""
    msgs, results = [], {}
    for i, ev in enumerate(events):
        if ev.get('kind') == 'tool_result':
            results[ev.get('id')] = ev.get('text') or ''
        elif ev.get('kind') == 'tool':
            k = ev.get('msg') or ('#', i)
            if not msgs or msgs[-1][0] != k:
                msgs.append((k, []))
            msgs[-1][1].append(ev)
    n = 0
    for (_, a), (_, b) in zip(msgs, msgs[1:]):
        if len(a) != 1 or len(b) != 1:
            continue
        a, b = a[0], b[0]
        if not (is_lookup(a.get('tool'), a.get('text')) and is_lookup(b.get('tool'), b.get('text'))):
            continue
        out, before = results.get(a.get('id'), ''), a.get('text') or ''
        if any(w in out and w not in before for w in TOKEN_RE.findall(b.get('text') or '')):
            continue
        n += 1
    return n


def per_message(p):
    """calls / messages, rounded to 2 places; None with no calls."""
    return round(p['calls'] / p['messages'], 2) if p and p.get('messages') else None


def audit(events):
    tools, out = {}, {'tool_errors': 0, 'denied': [], 'errors': [], 'pytest': [], 'parallel': parallelism(events)}
    for ev in events:
        if ev.get('kind') == 'tool':
            tools[ev.get('id')] = ev
            continue
        if ev.get('kind') != 'tool_result':
            continue
        call = tools.get(ev.get('id')) or {}
        tool, cmd, text = call.get('tool') or '?', call.get('text') or '', ev.get('text') or ''
        if ev.get('error'):
            out['tool_errors'] += 1
            if is_denial(text):
                out['denied'].append({'tool': tool, 'text': cmd[:400], 'key': denial_key(tool, cmd),
                                      'reason': denial_reason(text)})
            else:
                out['errors'].append({'tool': tool, 'text': cmd[:300], 'out': '\n'.join(text.splitlines()[:3])[:300]})
        if 'pytest' in cmd:
            run = pytest_run(cmd[:300], text)
            if run:
                out['pytest'].append(run)
    return out


def summary(a):
    """One short line: '2 tool errors (1 denied) · pytest 314 passed, 0 failed'."""
    if not a:
        return ''
    bits = []
    if a['tool_errors']:
        bits.append(f'{a["tool_errors"]} tool error{"s" if a["tool_errors"] != 1 else ""}'
                    + (f' ({len(a["denied"])} denied)' if a['denied'] else ''))
    if a['pytest']:
        r = a['pytest'][-1]
        bits.append(f'pytest {r["passed"]} passed, {r["failed"] + r["errors"]} failed')
    return ' · '.join(bits)


def _size(r):
    return r['passed'] + r['failed'] + r['errors']


def gate(runs, result_text=''):
    """-> None when the turn may be marked done/merged, else the reason it may not.
    The full-suite run is the largest run of the turn (ties: the later one); its failures must be 0, or each
    failing test must be named in `result_text` and pass in a later run that names it on its command line."""
    if not runs:
        return None
    big = max(_size(r) for r in runs)
    i = max(k for k, r in enumerate(runs) if _size(r) == big)
    full = runs[i]
    bad = full['failed_names'] or ([] if not (full['failed'] or full['errors']) else None)
    if bad == []:
        return None
    if bad is None:
        return (f'the full test run ({full["failed"] + full["errors"]} failed) printed no test names; rerun it '
                'without cutting its output and fix or explain each failure')
    missing = [b for b in bad if b not in (result_text or '') and b.split('::', 1)[-1] not in (result_text or '')]
    later = runs[i + 1:]
    unproven = [b for b in bad if not any(b.split('::')[-1] in r['cmd'] or b in r['cmd'] for r in later
                                          if not (r['failed'] or r['errors']) and r['passed'])]
    if not missing and not unproven:
        return None
    why = []
    if unproven:
        why.append('no later passing rerun for: ' + ', '.join(unproven[:8]))
    if missing:
        why.append('not named in the result: ' + ', '.join(missing[:8]))
    return (f'the full test run had {len(bad)} failing test(s); ' + '; '.join(why) +
            '. Fix them, or (if one is really environmental) rerun each by itself, name it in explain and say why.')


def audit_file(path, protocol):
    """turn-N.jsonl -> audit(), through `protocol.parse(line)` and `protocol.tool_events(event)`."""
    evs = []
    with open(path, encoding='utf-8', errors='replace') as fh:
        for line in fh:
            for ev in protocol.parse(line):
                evs.extend(protocol.tool_events(ev) or [])
    return audit(evs)


def _instance_dirs(board_root, instance='*'):
    """-> [(instance dir, protocol)] under `<family>/_runtime/<log_name>/<instance>/` whose resident.spec.json
    names a protocol with tool_events."""
    import glob
    import json
    import os
    from .runtime import load_object
    base = os.path.join(os.path.dirname(os.path.abspath(board_root)), '_runtime')
    out = []
    for d in sorted(glob.glob(os.path.join(base, '*', instance if instance == '*' else glob.escape(instance)))):
        try:
            with open(os.path.join(d, 'resident.spec.json'), encoding='utf-8') as fh:
                spec = json.load(fh)
            proto = load_object(spec['protocol'], spec.get('protocol_options'), spec.get('base_dir'), 'protocol')
        except Exception:
            continue
        if hasattr(proto, 'tool_events'):
            out.append((d, proto))
    return out


def _turn_numbers(d):
    import os
    return sorted(int(m.group(1)) for m in (re.match(r'turn-(\d+)\.jsonl$', f) for f in os.listdir(d)) if m)


def current_turn(board_root, instance):
    """The audit of `instance`'s newest turn, found under `<family>/_runtime/<log_name>/<instance>/` (a resident
    runtime's files; the protocol comes from its resident.spec.json). None when there is none to read."""
    import os
    if not instance:
        return None
    for d, proto in _instance_dirs(board_root, instance):
        ns = _turn_numbers(d)
        if ns:
            return audit_file(os.path.join(d, f'turn-{ns[-1]}.jsonl'), proto)
    return None


def _brief_text(d):
    """What the instance was started with: its system prompt file (`_runtime/briefs/<instance>-system.md`, where a
    runtime with system_prompt_file puts the start brief) and its first turn prompt (turn-<n>.prompt.md)."""
    import os
    paths = [os.path.join(os.path.dirname(os.path.dirname(d)), 'briefs', os.path.basename(d) + '-system.md')]
    paths += [os.path.join(d, f'turn-{n}.prompt.md') for n in _turn_numbers(d)]
    text = []
    for i, p in enumerate(paths):
        try:
            with open(p, encoding='utf-8', errors='replace') as fh:
                text.append(fh.read())
        except OSError:
            continue
        if i:
            break
    return '\n'.join(text)


def _turn_model(path, protocol):
    """The model that sent most of the turn's assistant messages (`message.model` of stream-json), or '?'."""
    seen = {}
    with open(path, encoding='utf-8', errors='replace') as fh:
        for line in fh:
            for ev in protocol.parse(line):
                msg = ev.get('message') if ev.get('type') == 'assistant' else None
                if isinstance(msg, dict) and msg.get('model'):
                    seen[msg['model']] = seen.get(msg['model'], 0) + 1
    return max(seen, key=seen.get) if seen else '?'


def parallel_report(board_root, instance=None, since=None, until=None, by='instance'):
    """Tool calls per assistant message (R1425) over the turn files of one instance (`instance`, a prefix of its
    id is enough) or of all, limited to turn files last written in [since, until) (epoch seconds; None = open).
    Rows are per `by`: 'instance', 'model' (the turn's model) or 'prompt:<text>' (R6694: whether what the
    instance was started with, _brief_text(), contains <text>: 'has' / 'lacks').
    -> {'instances': [{'instance' (the row's key), 'turns', 'calls', 'messages', 'max', 'serial', 'per_message'}],
    'total': {same, no 'instance'}}; rows with no tool call in range are left out. `serial`: serial_lookups()."""
    import os
    keys = ('turns', 'calls', 'messages', 'serial')
    groups, tot = {}, dict.fromkeys(keys, 0) | {'max': 0}
    for d, proto in _instance_dirs(board_root):
        name = os.path.basename(d)
        if instance and not name.startswith(instance):
            continue
        if by.startswith('prompt:'):
            name = 'has' if by[len('prompt:'):] in _brief_text(d) else 'lacks'
        for n in _turn_numbers(d):
            path = os.path.join(d, f'turn-{n}.jsonl')
            t = os.path.getmtime(path)
            if (since is not None and t < since) or (until is not None and t >= until):
                continue
            p = audit_file(path, proto)['parallel']
            if not p['calls']:
                continue
            row = groups.setdefault(_turn_model(path, proto) if by == 'model' else name,
                                    dict.fromkeys(keys, 0) | {'max': 0})
            row['turns'] += 1
            for k in keys[1:]:
                row[k] += p[k]
            row['max'] = max(row['max'], p['max'])
    rows = []
    for key, row in groups.items():
        rows.append(dict(row, instance=key, per_message=per_message(row)))
        for k in keys:
            tot[k] += row[k]
        tot['max'] = max(tot['max'], row['max'])
    tot['per_message'] = per_message(tot)
    return {'instances': rows, 'total': tot}


def main(argv=None):
    """python -m brickyard.turnaudit parallel --board <_board> [--instance <id prefix>] [--hours N]
    [--since T] [--until T] [--by instance|model|prompt:<text>]"""
    import argparse
    import time
    from datetime import datetime

    def when(s):
        """epoch seconds, or an ISO time (local time when it has no offset)"""
        try:
            return float(s)
        except ValueError:
            return datetime.fromisoformat(s).timestamp()
    ap = argparse.ArgumentParser(prog='python -m brickyard.turnaudit')
    sub = ap.add_subparsers(dest='cmd', required=True)
    p = sub.add_parser('parallel', help='tool calls per assistant message, per instance and in total')
    p.add_argument('--board', required=True)
    p.add_argument('--instance')
    p.add_argument('--hours', type=float, help='only turn files written in the last N hours')
    p.add_argument('--since', type=when, help='only turn files written at or after this time (epoch or ISO)')
    p.add_argument('--until', type=when, help='only turn files written before this time (epoch or ISO)')
    p.add_argument('--by', default='instance',
                   help="rows per 'instance', 'model', or 'prompt:<text>' (first turn prompt has / lacks <text>)")
    a = ap.parse_args(argv)
    since = time.time() - a.hours * 3600 if a.hours else a.since
    r = parallel_report(a.board, a.instance, since, a.until, a.by)
    width = max([8] + [len(x['instance']) for x in r['instances']]) if a.by != 'instance' else 8
    for row in r['instances'] + [dict(r['total'], instance='TOTAL')]:
        serial = f"{row['serial']} ({round(100 * row['serial'] / row['messages'])}%)" if row['messages'] else '-'
        print(f"{row['instance'][:width]:<{width}}  turns {row['turns']:>3}  calls {row['calls']:>5}  messages "
              f"{row['messages']:>5}  per message {row['per_message'] if row['per_message'] is not None else '-'}"
              f"  max {row['max']}  serial lookups {serial}")
    return 0


if __name__ == '__main__':
    raise SystemExit(main())


# ---------------------------------------------------------------- would the current grants allow it? (R423)
READ_ONLY = {'head', 'tail', 'grep', 'sort', 'uniq', 'wc', 'cut', 'tr', 'cat', 'less', 'more', 'echo', 'true', 'ls',
             'pwd'}
SPLIT_RE = re.compile(r'\s*(?:&&|\|\||;|\|)\s*')
REDIRECT_RE = re.compile(r'\s+\d?>&\d\b|\s+\d?>>?\s*(?:/dev/null|\$null)\b')
EDIT_TOOLS = ('Edit', 'Write', 'MultiEdit', 'NotebookEdit', 'Read')


def _rule_matches(rule, cmd):
    """One `Bash(...)` rule body against one simple command: exact, `prefix:*` / `prefix *` (the prefix alone
    too), `*` anywhere else as a wildcard."""
    if rule.endswith(':*'):
        p = rule[:-2]
        return cmd == p or cmd.startswith(p + ' ')
    if rule.endswith(' *') and '*' not in rule[:-2] and cmd == rule[:-2]:
        return True
    rx = '^' + '.*'.join(re.escape(x) for x in rule.split('*')) + '$'
    return re.match(rx, cmd, re.S) is not None


def allowed_by(tool, text, rules, dirs=()):
    """Would a refused call pass under these permission rules (adapter syntax: 'Bash(git -C X status*)',
    'Edit', ...) and extra working dirs? Approximate on purpose and leaning to 'no': a Bash command passes when
    every part of it (split at && || ; |) is a `cd`, a read-only filter (head, grep, ...) or matches a rule;
    `VAR=x cmd` never passes (the permission check doesn't strip it either). An edit/read passes when its path is
    inside one of `dirs`, or the bare tool name is a rule."""
    rules = list(rules or ())
    if tool in rules:
        return True
    if tool in ('Bash', 'PowerShell'):
        bodies = [r[len(tool) + 1:-1] for r in rules if r.startswith(tool + '(') and r.endswith(')')]
        cmd = REDIRECT_RE.sub('', (text or '').strip())
        if not cmd or '\n' in cmd or '$(' in cmd or '`' in cmd:
            return False
        for part in SPLIT_RE.split(cmd):
            words = part.split()
            if not words:
                continue
            if re.match(r'\w+=', words[0]):
                return False
            if words[0] in ('cd', 'Set-Location') and len(words) <= 2:
                continue
            if words[0] in READ_ONLY:
                continue
            if not any(_rule_matches(b, part) for b in bodies):
                return False
        return True
    if tool in EDIT_TOOLS:
        p = (text or '').strip().replace('\\', '/').rstrip('/').lower()
        for d in dirs or ():
            d = str(d).replace('\\', '/').rstrip('/').lower()
            if p == d or p.startswith(d + '/'):
                return True
    return False
