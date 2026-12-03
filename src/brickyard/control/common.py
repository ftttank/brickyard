"""Shared helpers: clock, durations, paths, JSON files."""
import json
import os
from datetime import datetime

from ..board import BoardError, _clock, _safe, atomic_write  # noqa: F401  (re-exported)
from ..identity import split_plan_name


class ControlError(BoardError):
    """Exit code 4: not found / not allowed."""
    code = 4


class UsageError(BoardError):
    code = 2


def now():
    """Current epoch seconds; $AB_NOW pins it (tests, replays)."""
    return _clock()


def dur(v):
    """'90' / '30m' / '4h' / '2d' / 90 -> seconds (float)."""
    if isinstance(v, (int, float)):
        return float(v)
    s = str(v).strip().lower()
    mult = {'s': 1, 'm': 60, 'h': 3600, 'd': 86400}
    try:
        if s and s[-1] in mult:
            return float(s[:-1]) * mult[s[-1]]
        return float(s)
    except ValueError:
        raise UsageError(f'bad duration {v!r} (use e.g. 90, 30m, 4h, 2d)') from None


def fmt_t(t):
    return datetime.fromtimestamp(t).strftime('%m-%d %H:%M') if t else '—'


def iso(t):
    return datetime.fromtimestamp(t).astimezone().isoformat(timespec='seconds')


def fmt_age(sec):
    if sec is None:
        return '—'
    sec = max(0, int(sec))
    if sec < 60:
        return f'{sec}s'
    if sec < 3600:
        return f'{sec // 60}m'
    if sec < 86400:
        h, m = divmod(sec // 60, 60)
        return f'{h}h{m:02d}m' if m and h < 10 else f'{h}h'
    d, h = divmod(sec // 3600, 24)
    return f'{d}d{h}h' if h and d < 10 else f'{d}d'


def paths(family_dir):
    f = os.path.abspath(family_dir)
    b = os.path.join(f, '_board')
    return {
        'family': f,
        'name': os.path.basename(f.rstrip('\\/')),
        'plan': os.path.join(f, 'task_plan.md'),
        'policy': os.path.join(f, 'control.json'),
        'status': os.path.join(f, '_status'),
        'dashboard': os.path.join(f, 'dashboard.md'),
        'board': b,
        'proposals': os.path.join(b, 'proposals.json'),
        'decisions': os.path.join(b, 'decisions.jsonl'),
        'lock': os.path.join(b, 'control.lock'),
    }


def family_from_plan(plan_dir):
    """<root>/.planning/<family>--<workload>/ -> (<root>/.planning/<family>, workload).
    The family's top plan <root>/.planning/<family>/ maps to itself, workload = family."""
    p = os.path.normpath(os.path.abspath(plan_dir))
    fam, wl = split_plan_name(os.path.basename(p))
    return os.path.join(os.path.dirname(p), fam), wl


def read_json(path, default=None):
    try:
        with open(path, encoding='utf-8') as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return default


def write_json(path, obj):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    atomic_write(path, json.dumps(obj, ensure_ascii=False, indent=1, sort_keys=True) + '\n')


def read_jsonl(path):
    out = []
    try:
        with open(path, encoding='utf-8') as fh:
            for line in fh:
                line = line.strip()
                if line:
                    try:
                        out.append(json.loads(line))
                    except ValueError:
                        pass  # torn last line
    except OSError:
        pass
    return out


def one_line(s, n=70):
    s = ' '.join(str(s if s is not None else '').split())
    return s if len(s) <= n else s[:n - 1] + '…'


def cell(s, n=70):
    """Safe markdown table cell."""
    return one_line(s, n).replace('|', '\\|') or '—'
