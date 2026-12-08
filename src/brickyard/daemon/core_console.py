"""Daemon tick steps (R11632): 8. console restarts, 9. repeated permission denials and the grants they are
checked against. A mixin of core.Tick sharing its state; helpers and constants from core_lib, never from core."""
import os

from ..board import CLAIMABLE
from ..turnaudit import allowed_by
from . import console
from .core_lib import DENIALS_V
from .policy import read_policy_raw


class ConsoleSteps:
    def consoles(self):
        from ..board import picked_option
        done = self.reg.data.setdefault('console_restarts', {})
        humans = set(self.view.get('human') or ()) | {'user'}
        for it in sorted(self.items.values(), key=lambda i: i['seq']):
            if it.get('type') != console.TYPE or it['kind'] not in CLAIMABLE or it['id'] in done:
                continue
            if it['state'] == 'cancelled':
                done[it['id']] = self.now
                continue
            if it['state'] != 'done':
                continue
            if self.dry:
                self.log('console_restart', id=it['id'], reason='would act on the answer (dry run)')
                continue
            key = picked_option(dict(it, options=it.get('options') or console.OPTIONS))
            if key == 'approve':
                ok, msg = self.console_restart(console.home_of(self.family_dir, console.find_record(self.family_dir)))
            else:
                ok, msg = True, f'not restarted: the answer was {(it.get("result") or "").strip()[:80]!r}'
            done[it['id']] = self.now
            self.log('console_restart', id=it['id'], ok=ok, reason=msg)
            asker = it.get('from')
            if asker and asker not in humans and asker != 'daemon':
                self.board.post('notice', asker, 'daemon', f'{it["id"]}: {msg}'[:200], msg, refs=[it['id']])
        if self.dry:
            return
        if self.pol.get('auto_restart'):
            return self.auto_console()
        (self.reg.data.get('restart_hold') or {}).pop('console', None)
        raw = read_policy_raw(self.family_dir)   # read here: the loader keeps known keys only
        if not (raw.get('propose_console_restart', True) if isinstance(raw, dict) else True):
            return
        rec = console.find_record(self.family_dir)
        if not rec or not console.is_running(rec) or not self.console_code_newer(rec):
            return
        if not console.restarts_here(self.family_dir, rec, getattr(self, 'daemon_alive', None)):
            return   # R60: a sibling family's daemon asks about (and restarts) this shared console
        if any(i.get('type') == console.TYPE and i['state'] in ('open', 'claimed') for i in self.items.values()):
            return
        mark = [rec['pid'], rec.get('started_t')]
        if self.reg.data.get('console_proposed_for') == mark:
            return   # asked once for this console process; a reject is not re-asked until it restarts
        self.reg.data['console_proposed_for'] = mark
        ev = self.board.post('request', 'user', 'daemon', 'Restart the console? Its code changed after it started',
                             f'The console web server (pid {rec["pid"]}, {rec.get("url") or ""}) still runs the Python '
                             'code it loaded at start; brickyard Python files changed since, so those changes are '
                             'not live in it. Approve and the daemon stops it and starts it again with the same '
                             'arguments at its next tick (a few seconds; reload the page after). Nothing else is '
                             'affected: no instance, task or board data.',
                             type=console.TYPE, options=console.OPTIONS, recommend='approve')
        self.log('console_restart_proposed', id=ev['id'], reason=f'console pid {rec["pid"]} older than its code')


    def auto_console(self):
        """policy auto_restart (R397): restart a stale console without asking, once merges settled; a notice says
        why. Each console process and change is tried once (a failed restart is not retried every tick)."""
        from . import autorestart
        holds = self.reg.data.setdefault('restart_hold', {})   # R610: why a stale console waits, for the console
        holds.pop('console', None)
        rec = console.find_record(self.family_dir)
        if not rec or not console.is_running(rec):
            return
        changed = self.console_changed(rec)
        if not changed:
            return
        if not console.restarts_here(self.family_dir, rec, getattr(self, 'daemon_alive', None)):
            return   # R60: the console's home family's daemon (or the first running sibling's) restarts it
        mark = [rec['pid'], rec.get('started_t'), changed[0][1]]
        if self.reg.data.get('console_auto_for') == mark:
            return
        busy = autorestart.blocking_turns(self.rt, self.reg.active())
        h = autorestart.hold(self.pol, self.now, changed, busy, newest=getattr(self, 'newest_change', None))
        if h:
            holds['console'] = h                     # not yet: merges still landing or turns running
            return
        self.reg.data['console_auto_for'] = mark
        title, body = autorestart.describe('console', rec, changed)
        ok, msg = self.console_restart(console.home_of(self.family_dir, rec))
        self.log('console_restart', id='auto', ok=ok, reason=msg)
        if ok:
            self.board.post('notice', 'user', 'daemon', title, f'{body}\n\n{msg}')
        else:
            self.board.post('notice', 'user', 'daemon', f'automatic console restart failed: {msg}'[:200],
                            f'{body}\n\nIt failed: {msg}. Not retried until the code changes again; restart it '
                            'yourself (python -m brickyard.ui ...) or set "auto_restart": false to be asked.')

    def denials(self):
        """R423: only turns that end after this version first ran are read (older turns are skipped once); a
        denial the current grants would now allow (from an instance started before the policy last changed) is
        not counted. R6087 (user answer R6065): a kind that reaches 2 is written into the family's own skill
        skills/jit/denied/RULE.md (deniedskill), not asked about; the hook gives it before the next such call."""
        from . import deniedskill
        fn = getattr(self.rt, 'turn_audit', None)
        if fn is None or self.dry:
            return
        data = self.reg.data
        scan = data.setdefault('denial_scan', {})     # instance -> last ended turn already read
        kinds = data.setdefault('denials', {})        # denial_key -> {n, examples, workloads, asked, answered}
        if data.get('denials_v') != DENIALS_V:
            data['denials_v'], data['denial_since'] = DENIALS_V, self.now
            for key in [key for key, k in kinds.items() if not (k.get('asked') or k.get('written'))]:
                del kinds[key]                        # counted before: the grants given since may cover them
            for rec in self.reg.instances.values():
                t = rec.get('turn') or {}
                scan[rec['id']] = int(t.get('n') or 0) - (1 if t.get('running') else 0)
            self.changed = True         # no action-log line: denial_since in the registry records it
        rules, dirs, granted = self.grants()
        for rec in list(self.reg.instances.values()):
            t = rec.get('turn') or {}
            last = int(t.get('n') or 0) - (1 if t.get('running') else 0)
            first = int(scan.get(rec['id'], 0)) + 1
            if last < first:
                continue
            old_grants = (rec.get('started_t') or 0) < granted
            for n in range(first, last + 1):
                try:
                    a = fn(rec.get('handle') or {'instance': rec['id']}, n)
                except Exception as e:
                    self.log('denials_error', instance=rec['id'], turn=n, error=repr(e)[:200])
                    a = None
                for d in (a or {}).get('denied') or []:
                    if old_grants and allowed_by(d['tool'], d['text'], rules, dirs):
                        self.log('denials_covered', instance=rec['id'], turn=n, key=d['key'])
                        continue
                    key = (deniedskill.CHAIN_KEY if d['tool'] in ('Bash', 'PowerShell')
                           and deniedskill.chained(d['text']) else d['key'])
                    k = kinds.setdefault(key, {'n': 0, 'examples': [], 'workloads': []})
                    k['n'] += 1
                    ex = f'{rec.get("name") or rec["id"]} turn {n}: {d["tool"]} {d["text"]}'[:300]
                    if len(k['examples']) < 5:
                        k['examples'].append(ex)
                    rs = k.setdefault('reasons', [])
                    if d.get('reason') and d['reason'] not in rs and len(rs) < 3:
                        rs.append(d['reason'])
                    if rec['workload'] not in k['workloads']:
                        k['workloads'].append(rec['workload'])
            scan[rec['id']] = last
            self.changed = True
        self.denied_skill(kinds, rules)

    def denied_skill(self, kinds, rules):
        """R6087: every kind seen 2+ times and not written yet -> one trigger line + paragraph in the family's
        skills/jit/denied/RULE.md (an existing pattern is not written twice), one plan-repo commit per tick.
        A kind put to the user before R6087 (`asked`): an open question is cancelled and the kind written; one
        answered rewrite is written; one answered allow (or cancelled) is left as it is."""
        from . import deniedskill
        todo = []
        for key, k in sorted(kinds.items()):
            if k.get('written') or k['n'] < 2:
                continue
            if k.get('asked'):
                it = self.items.get(k['asked']) or {}
                if it.get('state') in ('open', 'claimed'):
                    try:
                        self.board.cancel(k['asked'], 'daemon', reason='R6087：权限拒绝不再问用户，daemon 把换法写进 '
                                                                       'skills/jit/denied/RULE.md')
                    except Exception as e:
                        self.log('denials_error', id=k['asked'], error=repr(e)[:200])
                elif k.get('answered') != 'rewrite':
                    k['written'] = 'answered ' + str(k.get('answered') or it.get('state') or 'gone')
                    self.changed = True
                    continue
            pat = deniedskill.pattern_of(key)
            if pat is None:                 # an Edit/Write refusal: no command to match; counted in the audit only
                k['written'] = 'no command'
                self.changed = True
                continue
            if deniedskill.granted_forms(key, rules):
                # R8247 (R8214 = A): the program has a grant (the brief's own `abx.py ab …`): what was refused is
                # a form, which the brief already gives; a line would fire on every granted call of it too
                k['written'] = 'granted form'
                self.changed = True
                continue
            todo.append((key, k, pat))
        if not todo:
            return
        try:
            added = deniedskill.add(self.family_dir, [(pat, deniedskill.text_of(key, k))
                                                      for key, k, pat in todo])
        except Exception as e:
            self.log('denials_error', error=repr(e)[:200], keys=[key for key, _, _ in todo])
            return
        sha, err = (None, None)
        if added:
            sha, err = deniedskill.commit(self.family_dir, 'denied skill: ' + '; '.join(key for key, _, _ in todo
                                                                                          )[:150])
        for key, k, pat in todo:
            k['written'] = (sha or 'uncommitted') if pat in added else 'already there'
        self.changed = True
        self.log('denials_written', keys=[key for key, _, _ in todo], added=len(added), commit=sha, error=err)

    def grants(self):
        """-> (allow rules, extra dirs, when the policy file last changed): the runtime's own allow rules (R8247:
        the brief's `abx.py` form, which the policy does not list) and the policy's runtime options."""
        o = (self.pol.get('runtime') or {}).get('options') or {}
        own = [r for r in (getattr(self.rt, 'allowed', None) or ()) if isinstance(r, str)]
        from .policy import global_policy_path
        t, p = 0, global_policy_path()   # R4805: the one policy file holds the grants
        try:
            t = os.path.getmtime(p) if p else 0
        except OSError:
            pass
        rules = own + [r for r in (o.get('extra_allowed_tools') or ()) if r not in own]
        return rules, list(o.get('add_dirs') or ()), t
