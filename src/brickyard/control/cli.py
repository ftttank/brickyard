"""`python -m brickyard.control`: status / reconcile / proposals / approve / reject / spec.

Exit codes: 0 ok, 2 usage, 4 not found / not allowed.
"""
import argparse
import json
import os
import sys

from .. import identity
from ..board import BoardError
from .common import UsageError, family_from_plan, iso, now as _now, paths
from .reconcile import decide, load_policy, reconcile
from .spec import load_spec
from .status import STATES, write_status


def _family_dir(a):
    """--family-dir, else derived from --plan / $AB_PLAN_DIR, else the current folder."""
    if getattr(a, 'family_dir', None):
        return a.family_dir
    plan = getattr(a, 'plan', None) or os.environ.get('AB_PLAN_DIR')
    if plan:
        return family_from_plan(plan)[0]
    return os.getcwd()


def _policy_flags(s):
    g = s.add_argument_group('policy (overrides control.json)')
    g.add_argument('--stale-after', help='status older than this = instance gone (default 30m)')
    g.add_argument('--idle-after', help='idle this long with no backlog -> propose pause (default 2h)')
    g.add_argument('--unblock-after', help='deps done this long ago, unclaimed -> propose unblock (default 30m)')
    g.add_argument('--unread-after', help='decision unread this long -> flag (default 24h)')
    g.add_argument('--max-total', type=int, help='cap on live AI instances in the family (default none)')


def _policy(a, fdir):
    return load_policy(fdir, {k: getattr(a, k, None) for k in
                              ('stale_after', 'idle_after', 'unblock_after', 'unread_after', 'max_total')})


def _parser():
    p = argparse.ArgumentParser(prog='python -m brickyard.control',
                                description='Control plane: spec, status, reconcile proposals, user admission.')
    sub = p.add_subparsers(dest='cmd', required=True)
    fam = argparse.ArgumentParser(add_help=False)
    fam.add_argument('--family-dir', help="the family's top plan folder (<project>/.planning/<family>)")
    fam.add_argument('--json', action='store_true', help='machine-readable output')

    s = sub.add_parser('status', parents=[fam], help="report this instance's status")
    s.add_argument('--plan', help='my plan folder (<project>/.planning/<family>--<workload>); default $AB_PLAN_DIR')
    s.add_argument('--workload', help='override the workload name derived from the plan folder')
    s.add_argument('--instance', help='my instance id (default: $AB_INSTANCE or the brickyard config)')
    s.add_argument('--state', default='running', choices=STATES)
    s.add_argument('--context-pct', type=float)
    s.add_argument('--note')
    s.add_argument('--tokens', type=int, help='cumulative tokens used by this instance')
    s.add_argument('--cost-usd', type=float, help='cumulative cost of this instance in USD')

    s = sub.add_parser('reconcile', parents=[fam], help='diff spec/status/board -> proposals.json + dashboard.md')
    s.add_argument('--dry-run', action='store_true', help='print proposals, write nothing')
    _policy_flags(s)

    s = sub.add_parser('proposals', parents=[fam], help='list current proposals (as of the last reconcile)')
    s.add_argument('--all', action='store_true', help='include approved, rejected and cleared ones')

    for name in ('approve', 'reject'):
        s = sub.add_parser(name, parents=[fam], help=f'{name} a proposal (recorded only; nothing is started)')
        s.add_argument('id')
        s.add_argument('--by', default='user')
        s.add_argument('--note')
        s.add_argument('--no-refresh', action='store_true', help="don't re-run reconcile afterwards")
        _policy_flags(s)

    sub.add_parser('spec', parents=[fam], help='print the parsed Workloads table')
    return p


def main(argv=None):
    try:
        sys.stdout.reconfigure(encoding='utf-8')
    except Exception:
        pass
    a = _parser().parse_args(argv)
    try:
        if a.cmd == 'status':
            return _status(a)
        fdir = _family_dir(a)
        if a.cmd == 'spec':
            spec = load_spec(fdir)
            if a.json:
                print(json.dumps(spec, ensure_ascii=False, indent=1))
            else:
                for w in spec['workloads']:
                    print(f'{w["name"]:<20} {w["kind"]:<6} {w["executor"]:<6} desired={w["desired_raw"]:<8} '
                          f'max={w["max"]} owns={",".join(w["owns"]) or "-"}')
                for e in spec['errors']:
                    print(f'! {e}')
                if not spec['found']:
                    print(f'(no `## Workloads` table in {paths(fdir)["plan"]})')
            return 0
        if a.cmd == 'reconcile':
            doc, _, md = reconcile(fdir, policy=_policy(a, fdir), write=not a.dry_run)
            if a.json:
                print(json.dumps(doc, ensure_ascii=False, indent=1, sort_keys=True))
            else:
                _print_props(doc, False)
                if not a.dry_run:
                    print(f'dashboard: {paths(fdir)["dashboard"]}')
            return 0
        if a.cmd == 'proposals':
            from .common import read_json
            doc = read_json(paths(fdir)['proposals'], None)
            if doc is None:
                print('no proposals yet; run reconcile first', file=sys.stderr)
                return 4
            if a.json:
                print(json.dumps(doc if a.all else [p for p in doc['proposals'] if p['state'] == 'open'],
                                 ensure_ascii=False, indent=1, sort_keys=True))
            else:
                _print_props(doc, a.all)
            return 0
        if a.cmd in ('approve', 'reject'):
            ev = decide(fdir, a.id, a.cmd, by=a.by, note=a.note, policy=_policy(a, fdir), refresh=not a.no_refresh)
            print(json.dumps(ev, ensure_ascii=False) if a.json else f'{"approved" if a.cmd == "approve" else "rejected"} {a.id} (recorded; nothing was started)')
            return 0
    except BoardError as e:
        print(f'control: {e}', file=sys.stderr)
        return e.code
    return 2


def _status(a):
    if a.family_dir:
        fdir, wl = a.family_dir, a.workload
    else:
        plan = a.plan or identity.plan_dir(identity.load_config())
        if not plan:
            raise UsageError('status needs --plan (or $AB_PLAN_DIR), or --family-dir with --workload')
        fdir, wl = family_from_plan(plan)
        wl = a.workload or wl
    if not wl:
        raise UsageError('unknown workload: pass --workload')
    inst = identity.resolve(board='-', workload='-', instance=a.instance)['instance']
    if not inst:
        raise UsageError('unknown instance id: pass --instance or set AB_INSTANCE')
    st = write_status(fdir, wl, inst, a.state, a.context_pct, a.note, a.tokens, a.cost_usd, now=_now())
    print(json.dumps(st, ensure_ascii=False) if a.json else f'{wl}/{inst}: {st["state"]} at {st["ts"]}')
    return 0


def _print_props(doc, show_all):
    props = doc.get('proposals', [])
    open_p = [p for p in props if p['state'] == 'open']
    print(f'{len(open_p)} open proposal(s), {sum(p["state"] == "approved" for p in props)} approved, '
          f'{sum(p["state"] == "rejected" for p in props)} rejected (as of {doc.get("generated", "?")})')
    for p in props if show_all else open_p:
        tag = '' if p['state'] == 'open' else f' [{p["state"]}]'
        print(f'  {p["id"]}{tag}: {p["summary"]}  ({p["reason"]})')
    if show_all:
        for p in doc.get('cleared', [])[-20:]:
            print(f'  {p["id"]} [cleared {iso(p["cleared_t"])}]: {p["summary"]}')
