"""Ingress router (spec §7d): which workload gets a task the user typed into the console.

Deterministic, zero tokens. First match wins:

  1. prefix    `@<workload> …` names the workload (it must be in the spec or already seen on the board)
  2. fallback  the family's top workload's queue (any free instance of it claims it); a spec with a single
               workload gives every task to it (R593)
  3. unrouted  nobody (no top workload in the spec): the console asks the user "which workload?". An unknown
               `@name` too.

R2837: the multi-workload guessing is gone (keyword scoring against Owns/Notes, R372's model classifier and its
`router_classifier` policy). Every family runs one ai workload, so it never ran (R2810); a second workload is
addressed with an explicit `@name`, the way K8s routes by label and not by request content (R2817).

Leading `#<type>` tokens set the item's `type` (a tag on the card);
they can be mixed with the `@` prefix in any order (`@scripts #mirror-fix …`).

Human workloads (executor `human`, and the addresses `user` / `human`) are never routing targets.

Splitting is not decided here (R2007): the worker who claims a task decides how to split it (the brief's split
step) and `ab post`'s split hint.
"""
import re

HUMAN_ADDRESSES = ('user', 'human')

_PREFIX = re.compile(r'^\s*([@#])([^\s:：,，;；]+)[\s:：,，;；]*')


def targets(spec):
    """Spec rows that can receive work from the console (not human)."""
    return [w for w in spec.get('workloads', []) if w['executor'] != 'human' and w['name'] not in HUMAN_ADDRESSES]


def strip_prefix(text):
    """-> (rest, workload or None, type or None)."""
    wl = typ = None
    rest = text or ''
    while True:
        m = _PREFIX.match(rest)
        if not m:
            break
        sigil, val = m.group(1), m.group(2)
        if sigil == '@' and wl is None:
            wl = val
        elif sigil == '#' and typ is None:
            typ = val
        else:
            break
        rest = rest[m.end():]
    return rest.strip(), wl, typ


def route(text, spec, known=(), fallback=None):
    """Decide where a console task goes. Pure.

    -> {'text': text without prefixes, 'workload': name or None, 'how': prefix|fallback|unrouted,
        'reason': str, 'candidates': [names], 'type': str or None}
    `known`: other workload names that may be addressed with `@` (seen on the board / in status files).
    `fallback`: the family's top workload; gets the task when there is no `@` prefix (how='fallback').
    """
    rest, wl, typ = strip_prefix(text)
    tg = targets(spec)
    names = [w['name'] for w in tg]
    humans = {w['name'] for w in spec.get('workloads', []) if w['executor'] == 'human'} | set(HUMAN_ADDRESSES)
    out = {'text': rest, 'workload': None, 'how': 'unrouted', 'reason': '', 'candidates': names, 'type': typ}
    if wl is not None:
        match = next((n for n in names if n == wl), None) or next((n for n in names if n.lower() == wl.lower()), None)
        if match is None and wl in known and wl not in humans:
            match = wl
        if match:
            out.update(workload=match, how='prefix', reason=f'@{match} prefix', candidates=[])
            return out
        out['reason'] = (f'@{wl} is a person, not a workload' if wl in humans
                         else f'unknown workload @{wl} (not in the spec or on the board)')
        return out
    if len(tg) == 1:     # nothing to choose between (R593)
        out.update(workload=names[0], how='fallback', reason=f'`{names[0]}` is the only workload in the spec')
        return out
    if fallback in names:   # user decision 2026-11-17, option A: a queue, not a session (R372)
        out.update(workload=fallback, how='fallback',
                   reason=f'no @prefix; queued for the top workload `{fallback}` (any free instance of it claims it)')
        return out
    out['reason'] = 'no @prefix and no top workload in the spec'
    return out
