"""R8369: members of a shared board (brickyard.members) and the console's remote-request guard."""
import json
import os
import shutil
import sys
import tempfile
import time
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(HERE), 'src'))
sys.path.insert(0, HERE)

from brickyard import members  # noqa: E402
from brickyard.board_base import Worker  # noqa: E402
from test_ui import ServerBase  # noqa: E402

FWD = {'X-Forwarded-For': '203.0.113.9'}   # what a tunnel (Tailscale Funnel) adds
FUNNEL = dict(FWD, **{'Tailscale-Funnel-Request': '?1'})
TAILNET = {'X-Forwarded-For': '100.101.102.103', 'X-Forwarded-Host': 'h.ts.net', 'Tailscale-User-Login': 'me@x'}


class MembersFileTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.f = self.tmp.name

    def test_add_check_revoke(self):
        tok = members.add(self.f, 'alice')
        self.assertTrue(tok.startswith(members.TOKEN_PREFIX))
        self.assertEqual(members.check(self.f, tok), 'alice')
        self.assertIsNone(members.check(self.f, tok + 'x'))
        self.assertIsNone(members.check(self.f, None))
        with open(members.members_path(self.f), encoding='utf-8') as fh:
            self.assertNotIn(tok, fh.read())          # only the hash is stored
        with self.assertRaises(members.MemberError):
            members.add(self.f, 'Alice')              # one device per name, any case
        with self.assertRaises(members.MemberError):
            members.add(self.f, 'user')
        with self.assertRaises(members.MemberError):
            members.add(self.f, 'a b')
        self.assertTrue(members.revoke(self.f, 'alice'))
        self.assertIsNone(members.check(self.f, tok))
        self.assertFalse(members.revoke(self.f, 'alice'))
        with self.assertRaises(members.MemberError):  # R17998: not a revoked one's either: its cards would show
            members.add(self.f, 'alice')
        tok2 = members.add(self.f, 'alice-2')
        self.assertEqual(members.check(self.f, tok2), 'alice-2')
        self.assertEqual([bool(m['revoked']) for m in members.listing(self.f)], [True, False])

    def _raw(self):
        with open(members.members_path(self.f), encoding='utf-8') as fh:
            return json.load(fh)['members']

    def test_the_owners_switches_per_member(self):
        """R16744: both off by default, independent, kept by the other writes to the file, gone with a revoke.
        R17998: each device has its own."""
        off = {'host_runs': False, 'can_code': False}
        tok = members.add(self.f, 'alice', now=1000.0)
        members.add(self.f, 'bob')
        self.assertEqual(members.settings(self.f, 'alice'), off)
        members.set_setting(self.f, 'alice', 'can_code', True)
        self.assertEqual(members.settings(self.f, 'alice'), dict(off, can_code=True))
        members.set_setting(self.f, 'alice', 'host_runs', True)
        self.assertEqual(members.settings(self.f, 'bob'), off)
        # R16825: noting a device's use (R16742) writes the same file: the switches stay
        self.assertEqual(members.check(self.f, tok, now=1000.0 + 86400), 'alice')
        self.assertEqual(members.listing(self.f)[0]['used'], 1000.0 + 86400)
        self.assertEqual(members.settings(self.f, 'alice'), {'host_runs': True, 'can_code': True})
        self.assertEqual([m['settings']['can_code'] for m in members._member_rows(self.f)], [True, False])
        members.revoke(self.f, 'alice')
        self.assertEqual(members.settings(self.f, 'alice'), off)
        with open(members.members_path(self.f), encoding='utf-8') as fh:
            self.assertEqual(json.load(fh)['people'], {})
        for name, key, value in (('nobody', 'can_code', True), ('bob', 'admin', True), ('bob', 'can_code', 'yes')):
            with self.assertRaises(members.MemberError):
                members.set_setting(self.f, name, key, value)

    def test_rows_from_before_devices(self):
        """R16738: an old members.json works as it is: a member's token, no device, no expiry, revocable by id."""
        members._write(members.members_path(self.f), {'members': [
            {'name': 'alice', 'sha256': members._hash('abm_old'), 'created': 1.0},
            {'name': 'bob', 'sha256': members._hash('abm_gone'), 'created': 1.0, 'revoked': 2.0}]})
        before = self._raw()
        who = members.identify(self.f, 'abm_old', now=1e12)
        self.assertEqual((who['person'], who['device'], who['role'], who['local']), ('alice', '', 'member', False))
        self.assertEqual(members.check(self.f, 'abm_old'), 'alice')
        self.assertIsNone(members.check(self.f, 'abm_gone'))
        self.assertEqual(self._raw(), [dict(before[0], used=1e12), before[1]])     # R16742: only the last use is noted
        self.assertEqual(members.listing(self.f)[0]['id'], who['id'])
        self.assertTrue(members.revoke(self.f, id=who['id']))
        self.assertIsNone(members.check(self.f, 'abm_old'))
        self.assertEqual(members.people(self.f), set())

    def test_devices_that_shared_a_name_before_one_revoked(self):
        """R17998: rows from when a member could have several devices: a line each, each revoked alone."""
        pc, phone = 'abm_pc', 'abm_phone'
        members._write(members.members_path(self.f), {'members': [
            {'id': d, 'name': 'alice', 'device': d, 'role': 'member', 'sha256': members._hash('abm_' + d),
             'created': t, 'expires': None} for t, d in ((100.0, 'pc'), (200.0, 'phone'))]})
        ids = {m['device']: m['id'] for m in members.listing(self.f)}
        self.assertFalse(members.revoke(self.f, 'bob', id=ids['pc']))       # not bob's
        self.assertEqual([(m['name'], m['device']) for m in members._member_rows(self.f)],
                         [('alice', 'pc'), ('alice', 'phone')])
        self.assertEqual(list(members.executor_state(self.f)), ['alice'])
        self.assertEqual(members.joined(self.f, 'alice'), 100.0)
        self.assertTrue(members.revoke(self.f, id=ids['pc']))
        self.assertIsNone(members.check(self.f, pc, now=300.0))
        self.assertEqual(members.check(self.f, phone, now=300.0), 'alice')
        self.assertEqual([bool(m['revoked']) for m in members._member_rows(self.f)], [True, False])
        members.add(self.f, 'alice', now=300.0, device='box', role='executor')
        row = members._member_rows(self.f)[1]
        self.assertEqual(([x['device'] for x in row['executors']], row['executor']['state']), (['box'], 'never'))
        self.assertTrue(members.revoke(self.f, id=ids['phone']))            # its executor goes with it
        self.assertTrue(all(m['revoked'] for m in members.listing(self.f)))
        self.assertEqual(members.people(self.f), set())

    def test_expiry_moves_on_with_use(self):
        day, idle = 86400, members.IDLE_S
        tok = members.add(self.f, 'alice', now=1000.0, device='pc')
        with mock.patch.object(members, '_write', side_effect=AssertionError('written')):
            self.assertEqual(members.check(self.f, tok, now=1000.0 + 60), 'alice')      # throttled
        self.assertEqual(members.check(self.f, tok, now=1000.0 + 80 * day), 'alice')
        self.assertEqual(self._raw()[0]['expires'], 1000.0 + 80 * day + idle)
        self.assertEqual(members.check(self.f, tok, now=1000.0 + 160 * day), 'alice')   # past the first date
        end = 1000.0 + 160 * day + idle
        self.assertIsNone(members.check(self.f, tok, now=end))
        self.assertIsNone(members.check(self.f, tok, now=end + day))                    # a refused use renews nothing
        self.assertTrue(members.listing(self.f, now=end)[0]['expired'])
        self.assertEqual(members.people(self.f), {'alice'})                             # still a member
        with self.assertRaises(members.MemberError):                                    # R17998: and keeps its name
            members.add(self.f, 'alice', now=end)
        box = members.add(self.f, 'alice', now=1000.0, device='box', role='executor')
        self.assertEqual(members.identify(self.f, box, now=1e12)['role'], 'executor')   # never expires

    def test_executors_of_a_member(self):
        """R16747: several, each with its own token and end; none without the member, nor after their last device."""
        with self.assertRaises(members.MemberError):
            members.add_machine(self.f, 'alice', 'box')                                 # no member of that name
        pc = members.add(self.f, 'alice', device='pc')
        one, two = (members.add_machine(self.f, 'alice', 'box') for _ in range(2))
        self.assertEqual((one['device'], two['device']), ('box', 'box-2'))
        self.assertEqual(members.machines(self.f, 'alice'), {one['id'], two['id']})
        for m in (one, two):
            members.note_seen(self.f, Worker('alice', m['id']), now=1000.0)
        self.assertTrue(members.revoke(self.f, id=one['id']))
        self.assertEqual([bool(members.identify(self.f, t)) for t in (one['token'], two['token'], pc)],
                         [False, True, True])
        self.assertEqual([members.machine_online(self.f, 'alice', m['id'], now=t)
                          for m, t in ((one, 1010.0), (two, 1010.0), (two, 1010.0 + members.EXECUTOR_STALE_S))],
                         [False, True, False])
        self.assertEqual(members.executor_state(self.f, now=1010.0)['alice']['state'], 'online')
        box = members.add(self.f, members.OWNER, device='box', role='executor')
        members.revoke(self.f, id=members.identify(self.f, pc)['id'])                   # alice is gone
        self.assertIsNone(members.identify(self.f, two['token']))
        self.assertTrue(members.identify(self.f, box))

    def test_renewal_that_cannot_be_written_still_answers(self):
        tok = members.add(self.f, 'alice', now=1000.0)
        for err in (PermissionError(13, 'denied'), members.LockTimeout('busy')):
            with mock.patch.object(members, '_write', side_effect=err):
                self.assertEqual(members.check(self.f, tok, now=1000.0 + 86400), 'alice')

    def test_roles_are_not_mixed_up(self):
        local = members.owner_token(self.f)
        phone = members.add(self.f, members.OWNER, device='phone', role='owner')
        box = members.add(self.f, members.OWNER, device='box', role='executor')
        self.assertEqual(members.identify(self.f, local), {
            'person': members.OWNER, 'device': '', 'role': 'owner', 'id': members.LOCAL_ID, 'local': True})
        who = members.identify(self.f, phone)
        self.assertEqual((who['person'], who['device'], who['role'], who['local']),
                         (members.OWNER, 'phone', 'owner', False))
        self.assertTrue(phone.startswith('abo_') and box.startswith('abe_'))
        for tok in (local, phone, box):
            self.assertIsNone(members.check(self.f, tok))                   # none of them is a member
        self.assertEqual([members.is_owner_token(self.f, t) for t in (local, phone, box)], [True, False, False])
        self.assertEqual((members.people(self.f), members._member_rows(self.f)), (set(), []))
        with self.assertRaises(members.MemberError):
            members.revoke(self.f, id=members.LOCAL_ID)
        members.revoke(self.f, members.OWNER)
        self.assertIsNone(members.identify(self.f, phone))
        self.assertTrue(members.is_owner_token(self.f, local))
        for name, kw in (('alice', {'role': 'owner', 'device': 'x'}), (members.OWNER, {}),
                         (members.OWNER, {'role': 'owner'}), ('alice', {'role': 'boss'}),
                         ('alice', {'device': 'x' * 41})):
            with self.assertRaises(members.MemberError):
                members.add(self.f, name, **kw)
        # a row whose role is not its token's prefix, or unknown, opens nothing
        for role in ('owner', 'boss'):
            members._write(members.members_path(self.f), {'members': [
                {'name': 'alice', 'role': role, 'sha256': members._hash('abm_t'), 'created': 1.0}]})
            self.assertIsNone(members.identify(self.f, 'abm_t'))

    def test_cli(self):
        import contextlib
        import io
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(members.main(['--family-dir', self.f, 'add', 'bob']), 0)
            self.assertEqual(members.main(['--family-dir', self.f, 'list']), 0)
            self.assertEqual(members.main(['--family-dir', self.f, 'coordinator', 'public', 'https://h.example']), 0)
            self.assertEqual(members.main(['--family-dir', self.f, 'revoke', 'nobody']), 2)
        tok = out.getvalue().split()[0]
        self.assertEqual(members.check(self.f, tok), 'bob')
        self.assertIn('bob\tactive', out.getvalue())

    def test_bearer(self):
        self.assertEqual(members.bearer('Bearer abm_x'), 'abm_x')
        self.assertEqual(members.bearer('bearer  abm_x '), 'abm_x')
        self.assertIsNone(members.bearer('Basic abc'))
        self.assertIsNone(members.bearer(None))

    def test_coordinator_address(self):
        self.assertEqual(members.coordinator(self.f)['mode'], 'local')
        members.set_public(self.f, 'https://host.example.ts.net/')
        self.assertEqual(members.coordinator(self.f)['public_url'], 'https://host.example.ts.net')
        with self.assertRaises(members.MemberError):
            members.join(self.f, 'http://host.example', 'abm_t')     # a token never over plain http
        with self.assertRaises(members.MemberError):
            members.join(self.f, 'https://host.example', 'nope')
        members.join(self.f, 'https://host.example', 'abm_t')
        c = members.coordinator(self.f)
        self.assertEqual((c['mode'], c['url'], c['token']), ('remote', 'https://host.example', 'abm_t'))
        members.local(self.f)
        c = members.coordinator(self.f)
        self.assertEqual((c['mode'], c['public_url']), ('local', 'https://host.example.ts.net'))

    def test_sharing_violation_is_not_a_missing_file(self):
        """R15050: on Windows an unlocked read (status()) that opens cooperate.json while another thread's write
        replaces it gets PermissionError; it read as 'no requests' (pending [] in the owner's view). And a replace
        while a reader has the file open fails the same way: the write must still land."""
        members.enable(self.f)
        members.apply(self.f, members._coop(self.f)['code'], 'bob')
        path = members.cooperate_path(self.f)
        real_open, real_replace, hits = open, os.replace, []

        def flaky_open(p, *a, **kw):
            if p == path and not hits:
                hits.append('open')
                raise PermissionError(13, 'Access is denied', p)
            return real_open(p, *a, **kw)
        with mock.patch('builtins.open', flaky_open):
            self.assertEqual([r['name'] for r in members._coop(self.f)['requests']], ['bob'])
        self.assertEqual(hits, ['open'])

        def busy_replace(src, dst):
            if hits == ['open']:
                hits.append('replace')
                raise PermissionError(13, 'Access is denied', dst)
            return real_replace(src, dst)
        with mock.patch.object(members.os, 'replace', busy_replace):
            members.disable(self.f)
        self.assertEqual(hits, ['open', 'replace'])
        self.assertFalse(members._coop(self.f)['enabled'])


class RemoteConsoleTest(ServerBase):
    runtime = False

    def setUp(self):
        super().setUp()
        self.tok = members.add(self.fdir, 'alice')
        self.auth = dict(FWD, Authorization='Bearer ' + self.tok)

    def test_owner_at_loopback_unchanged(self):
        self.assertEqual(self.c.get('/api/state')[0], 200)
        self.assertEqual(self.c.get('/api/settings')[0], 200)

    def test_remote_needs_a_member_token(self):
        self.assertEqual(self.c.get('/api/state', headers=FWD)[0], 401)
        self.assertEqual(self.c.get('/api/events', headers=FWD)[0], 401)
        self.assertEqual(self.c.get('/api/events?family=other', headers=self.auth)[0], 401)
        self.assertEqual(self.c.get('/api/state', headers=dict(FWD, Authorization='Bearer abm_wrong'))[0], 401)
        self.assertEqual(self.c.post('/api/submit', {'text': 'x'}, headers=FWD)[0], 401)
        self.assertEqual(self.c.get('/api/state', headers={'Tailscale-Funnel-Request': '?1'})[0], 401)
        self.assertEqual(self.c.get('/', headers=FWD)[0], 200)        # the page itself is public code
        self.assertEqual(self.items(), {})

    def test_member_reads_and_posts_with_attribution(self):
        code, st, _ = self.c.get('/api/state', headers=self.auth)
        self.assertEqual(code, 200)
        self.assertEqual((st['member'], st['family_dir']), ('alice', None))
        self.assertEqual([f['name'] for f in st['families']], ['fam'])
        self.assertIsNone(st['families'][0]['dir'])
        code, res, _ = self.c.post('/api/submit', {'text': '@scripts from alice', 'trigger': {'member': 'bob'}},
                                   headers=self.auth)
        self.assertEqual(code, 200, res)
        ev = [e for e in self.board.events() if e.get('id') == res['id']][0]
        self.assertEqual(ev['trigger']['member'], 'alice')
        # R8649: the card drawer row names the member; the page draws it as "by alice"
        code, card, _ = self.c.get('/api/card?id=' + res['id'])
        self.assertEqual((code, card.get('member')), (200, 'alice'))

    def test_member_picker_count_uses_cut_alerts(self):
        # R13527: the member's picker number = their Needs you + their cut Alerts count (questions only),
        # not the owner's (whose held actions / daemon alerts the member never sees)
        from brickyard.ui import memberview
        st = {'families': [{'name': 'fam', 'current': True, 'needs_you': 9, 'alerts': 5}],
              'tasks': {'counts': {'needs_you': 2}, 'tasks': []},
              'waiting': {'count': 5, 'items': [{'type': 'question', 'id': 'R1'},
                                                {'type': 'held', 'id': 'spawn:x'},
                                                {'type': 'alert', 'level': 'error', 'id': 'daemon-down'}]}}
        f = memberview.state(st, 'alice')['families'][0]
        self.assertEqual((f['needs_you'], f['alerts']), (3, 1))

    def test_summary_is_personal_and_skips_full_state(self):
        # R14225: the pair /api/events pushes (board_summary); GET /api/summary is gone
        from brickyard.ui import views, views_tasks
        fams = self.srv.families
        self.assertEqual(self.c.get('/api/summary', headers=self.auth)[0], 403)
        tid = self.c.post('/api/submit', {'text': '@scripts private task text'})[1]['id']
        self.board.claim(tid, 'scripts', 's1')
        self.board.done(tid, 's1', 'private result')
        self.assertEqual(self.c.post('/api/read', {'id': tid})[0], 200)
        alerts = {'count': 2, 'items': [{'type': 'question', 'id': 'R1'},
                                        {'type': 'held', 'id': 'private owner action'}]}
        with mock.patch.object(views, 'waiting', return_value=alerts):
            row = self.c.get('/api/state', headers=self.auth)[1]['families'][0]
            self.assertEqual(row['needs_you'], 2)  # unread for alice, plus the question only
            with mock.patch.object(self.srv.families.home, 'state', side_effect=AssertionError), \
                    mock.patch.object(views_tasks, '_task_card', side_effect=AssertionError):
                # R14993: the board service's summary view, asked with the member's token
                self.assertEqual(fams.board_summary(fams.home, 'alice', self.tok),
                                 {'needs_you': 2, 'power': row['power']})
                self.assertEqual(self.c.post('/api/read', {'id': tid}, headers=self.auth)[0], 200)
                self.assertEqual(fams.board_summary(fams.home, 'alice', self.tok)['needs_you'], 1)

    def test_member_state_has_model_pickers_only(self):
        # R10228: the Model / Effort pickers' lists reach the member; nothing else of sessions does
        from brickyard.ui import memberview
        st = {'sessions': {'daemon': {'models': ['m1', 'm2'], 'model': 'm1', 'efforts': {'*': ['low', 'high']},
                                      'effort_default': 'low', 'last_tick': 1, 'plan_limit': {'until': 2}},
                           'workloads': [{'name': 'w'}]}}
        self.assertEqual(memberview.state(st, 'alice')['sessions'],
                         {'daemon': {'models': ['m1', 'm2'], 'model': 'm1', 'efforts': {'*': ['low', 'high']},
                                     'effort_default': 'low'}})
        code, live, _ = self.c.get('/api/state', headers=self.auth)
        self.assertEqual(code, 200)
        self.assertEqual(set(live['sessions']), {'daemon'})
        # R15247: the lists themselves (the service reads them from adapter.json), the owner's own picker values
        owner = self.c.get('/api/state')[1]['sessions']['daemon']
        self.assertEqual(live['sessions']['daemon'], {k: owner[k] for k in memberview.PICKER_KEYS})

    def _member_state(self, etag=None):
        import urllib.error
        import urllib.request
        h = dict(self.auth, **({'If-None-Match': etag} if etag else {}))
        req = urllib.request.Request(self.c.base + '/api/state', headers=h)
        try:
            with urllib.request.urlopen(req) as r:          # R11189: no deadline
                return r.status, r.headers.get('ETag'), r.read().decode('utf-8')
        except urllib.error.HTTPError as e:
            with e:
                return e.code, e.headers.get('ETag'), None

    def test_member_state_is_cut_from_owner_cache(self):
        # R8540: a member's poll on an unchanged board neither rebuilds the state nor returns a body.
        # R14993: the member's state is the board service's state view for their token (boardview.FamilyViews),
        # never the owner's console state
        from brickyard import boardview
        from brickyard.board import Board
        sib = os.path.join(os.path.dirname(self.fdir), 'otherfam')
        Board(os.path.join(sib, '_board')).post('request', 'x', 'user', 'a sibling task')
        self.assertIn('otherfam', [f['name'] for f in self.c.get('/api/state')[1]['families']])   # owner sees it
        builds = []
        real = boardview.FamilyViews.build_state
        self.srv.families.state = mock.Mock(side_effect=AssertionError('the owner state is not built for a member'))
        # R19808: no real time decides it: under a loaded suite two polls can be more than the 5 s max age apart
        with mock.patch.object(boardview, 'STATE_MAX_AGE', 3600), \
                mock.patch.object(boardview.FamilyViews, 'build_state',
                                  lambda s, m, took=None: (builds.append(m), real(s, m, took))[1]):
            self._cut_checks(sib, builds)

    def _cut_checks(self, sib, builds):
        code, tag, raw = self._member_state()          # no etag: rebuilt once, like the owner's forced refresh
        self.assertEqual((code, builds), (200, ['alice']))
        st = json.loads(raw)
        self.assertEqual(next(iter(st)), 'now')
        self.assertEqual((st['member'], st['family_dir']), ('alice', None))
        self.assertEqual([f['name'] for f in st['families']], ['fam'])
        for p in (self.fdir, sib, json.dumps(self.fdir)[1:-1]):
            self.assertNotIn(p, raw)
        for _ in range(3):
            self.assertEqual(self._member_state(tag)[:2], (304, tag))
        self.assertEqual(len(builds), 1)                # served from the service's cache: no rebuild
        owner_tag = self.srv.families.home.state_cache[3]
        self.assertNotEqual(owner_tag, tag)             # the member's own ETag, not the owner's
        self.assertEqual(self._member_state(owner_tag)[0], 200)
        self.assertEqual(len(builds), 1)

    def test_read_is_per_person(self):
        # R10192: a member's Mark read moves the card into their own Done only, never the owner's (or the reverse)
        def unread(headers=None):
            st = self.c.get('/api/state', headers=headers)[1]
            return {t['id']: t['unread'] for t in st['tasks']['tasks']}

        res = self.c.post('/api/submit', {'text': '@scripts check it'})[1]
        tid = res['id']
        self.board.claim(tid, 'scripts', 's1')
        self.board.done(tid, 's1', 'ok')
        self.assertTrue(unread()[tid])
        self.assertTrue(unread(self.auth)[tid])
        code, out, _ = self.c.post('/api/read', {'id': tid, 'trigger': {'member': 'bob'}}, headers=self.auth)
        self.assertEqual(code, 200, out)
        self.assertEqual(self.items()[tid]['readers'], ['member:alice'])   # the server names the member
        self.assertTrue(unread()[tid])                     # the owner's card is still unread
        self.assertFalse(unread(self.auth)[tid])           # the member's is in their Done
        code, page, _ = self.c.get('/api/tasks?page=done', headers=self.auth)
        self.assertEqual((code, [t['id'] for t in page['tasks']]), (200, [tid]))
        self.assertEqual(self.c.get('/api/tasks?page=done')[1]['tasks'], [])
        self.assertTrue(self.c.post('/api/read', {'id': tid}, headers=self.auth)[1]['already'])
        self.c.post('/api/read', {'id': tid})
        self.assertFalse(unread()[tid])
        # something new on it: unread again for everyone
        self.board.note(tid, 'a late child result', by='scripts')
        self.assertEqual(self.items()[tid]['readers'], [])
        self.assertTrue(unread()[tid])
        self.assertTrue(unread(self.auth)[tid])
        # a member who joins later does not get the older results as unread
        bob = dict(FWD, Authorization='Bearer ' + members.add(self.fdir, 'bob'))
        self.assertFalse(unread(bob)[tid])
        self.assertTrue(unread(self.auth)[tid])

    def test_mine_all_people(self):   # R10270 (R10238-3): whose thread each task is, for the Mine / All switch
        a = self.c.post('/api/submit', {'text': '@scripts owner task'})[1]['id']
        b = self.c.post('/api/submit', {'text': '@scripts alice task'}, headers=self.auth)[1]['id']
        self.board.claim(b, 'scripts', 's1', extra={'member': 'alice'})   # her runner
        self.board.done(b, 's1', 'done b')
        q = self.c.post('/api/quote', {'id': b, 'text': 'owner follows up'})[1]['id']   # the owner Quotes alice's card
        self.board.claim(a, 'scripts', 's2')
        self.board.done(a, 's2', 'done a')     # unread: Needs you for both
        ts = self.c.get('/api/tasks')[1]
        people = {t['id']: t['people'] for t in ts['tasks']}
        self.assertEqual(people, {a: [''], b: ['alice'], q: ['', 'alice']})
        bucket = {t['id']: t['bucket'] for t in ts['tasks']}
        self.assertEqual(bucket[a], 'needs_you')
        pc = ts['people_counts']
        mine_alice = sum(pc['alice'].values())
        self.assertEqual(mine_alice, len({b, q, a}))   # her two threads + the owner's Needs-you card
        self.assertEqual(sum(pc[''].values()), len({a, q}) + (bucket[b] == 'needs_you'))
        self.assertIn('people_counts', self.c.get('/api/state', headers=self.auth)[1]['tasks'])   # a member's page too
        with open(os.path.join(os.path.dirname(HERE), 'src', 'brickyard', 'ui', 'static', 'app.js'), encoding='utf-8') as fh:
            js = fh.read()
        self.assertIn("function sharedBoard(st) { return !!(st.member || (st.cooperate && st.cooperate.enabled)); }", js)
        self.assertIn("S.scope = store('scope') === 'mine' ? 'mine' : 'everyone';", js)

    def test_owner_cannot_forge_member(self):
        code, res, _ = self.c.post('/api/submit', {'text': '@scripts x', 'trigger': {'member': 'bob', 'how': 'enter'}})
        self.assertEqual(code, 200)
        ev = [e for e in self.board.events() if e.get('id') == res['id']][0]
        self.assertNotIn('member', ev.get('trigger') or {})
        self.assertNotIn('member', self.c.get('/api/card?id=' + res['id'])[1])   # R8649: no "by" on the owner's card

    def test_member_cannot_administer(self):
        for path in ('/api/settings', '/api/sessions', '/api/attach?instance=x'):
            self.assertEqual(self.c.get(path, headers=self.auth)[0], 403, path)
        for path in ('/api/policy', '/api/account', '/api/terminate', '/api/family', '/api/rewind', '/api/stop'):
            self.assertEqual(self.c.post(path, {}, headers=self.auth)[0], 403, path)

    def test_revoked_token_is_refused(self):
        members.revoke(self.fdir, 'alice')
        self.assertEqual(self.c.get('/api/state', headers=self.auth)[0], 401)
        self.assertEqual(self.c.get('/api/events', headers=self.auth)[0], 401)


class CooperateTest(ServerBase):
    """R8635-1: enable -> apply -> approve -> claim -> use the token; reject, wrong code, limits, owner-only."""
    runtime = False
    CRED = 'c' * 24

    def setUp(self):
        super().setUp()
        members._funnel_cache.clear()
        self.addCleanup(members._funnel_cache.clear)
        p = mock.patch.object(members, '_tailscale_exe', return_value=None)   # no tailscale on this machine
        p.start()
        self.addCleanup(p.stop)

    def coop(self, op, **kw):
        code, res, _ = self.c.post('/api/cooperate', dict(kw, op=op))
        self.assertEqual(code, 200, res)
        if op in ('enable', 'disable'):       # R9104-1: only a request; the daemon turns it (finish_switch)
            self.assertEqual((res['switching'], res['enabled']), (op, op == 'disable'), res)
            members.finish_switch(self.fdir, op, True, 'done')
            res = self.c.get('/api/cooperate')[1]
            self.assertEqual((res['switching'], res['last_switch']['ok']), (None, True), res)
        return res

    def test_switch_is_a_request_until_the_daemon_turns_it(self):
        """R9104-1: enable/disable only record the wish; a refusal keeps the switch where it was, with the reason;
        asking for the state it is in drops the pending request."""
        c, st, _ =self.c.post('/api/cooperate', {'op': 'enable'})
        self.assertEqual((st['enabled'], st['code'], st['switching']), (False, None, 'enable'))
        self.assertEqual(self.c.get('/api/state')[1]['cooperate']['switching'], 'enable')
        members.finish_switch(self.fdir, 'enable', False, 'no origin')
        st = self.c.get('/api/cooperate')[1]
        self.assertEqual((st['enabled'], st['switching'], st['last_switch']['message']), (False, None, 'no origin'))
        self.c.post('/api/cooperate', {'op': 'enable'})
        self.c.post('/api/cooperate', {'op': 'disable'})                  # back to off: the request is dropped
        self.assertIsNone(members.switch_pending(self.fdir))

    def apply(self, code, name, cred=None, headers=FWD):
        body = {'code': code, 'name': name}
        if cred is not None:
            body['credential'] = cred
        return self.c.post('/api/join/apply', body, headers=headers)

    def claim(self, cred, headers=FWD):
        return self.c.post('/api/join/claim', {'credential': cred}, headers=headers)

    def test_full_flow(self):
        st = self.coop('enable')
        code = st['code']
        self.assertTrue(st['enabled'])
        self.assertEqual(len(code), 8)
        self.assertEqual(st['public_url'], 'https://ftttank.taile0c8dd.ts.net')
        self.assertEqual(st['funnel']['state'], 'unknown')
        c, res, _ = self.apply(code.lower(), 'alice', self.CRED)   # a code is case-blind
        self.assertEqual(c, 200, res)
        self.assertEqual(res['family'], 'fam')
        rid = res['id']
        self.assertEqual(self.claim(self.CRED)[1]['state'], 'pending')
        self.assertEqual(self.claim('x' * 24)[1]['state'], 'unknown')
        st = self.c.get('/api/cooperate')[1]
        self.assertEqual([r['name'] for r in st['pending']], ['alice'])
        # R8635-2: the owner's /api/state carries the count for the ⚙ red dot
        self.assertEqual(self.c.get('/api/state')[1]['cooperate'], {'enabled': True, 'pending': 1, 'switching': None})
        self.coop('approve', id=rid, role='member')
        self.assertEqual(self.c.get('/api/state')[1]['cooperate']['pending'], 0)
        c, res, _ = self.claim(self.CRED)
        self.assertEqual((c, res['state'], res['name']), (200, 'approved', 'alice'))
        tok = res['token']
        self.assertNotIn('token', self.claim(self.CRED)[1])           # given once
        self.assertEqual(self.claim(self.CRED)[1]['state'], 'claimed')
        auth = dict(FWD, Authorization='Bearer ' + tok)
        c, mst, _ = self.c.get('/api/state', headers=auth)
        self.assertEqual(c, 200)
        self.assertNotIn('cooperate', mst)                                # R8635-2: not a member's business
        c, res, _ = self.c.post('/api/submit', {'text': '@scripts hi'}, headers=auth)
        self.assertEqual(c, 200, res)
        st = self.c.get('/api/cooperate')[1]
        self.assertEqual([m['name'] for m in st['members']], ['alice'])
        raw = json.dumps(st)
        self.assertNotIn(tok, raw)
        self.assertNotIn('sha256', raw)
        self.assertNotIn(members._hash(self.CRED), raw)
        with open(members.cooperate_path(self.fdir), encoding='utf-8') as fh:
            disk = fh.read()
        self.assertNotIn(tok, disk)
        self.assertNotIn(self.CRED, disk)
        st = self.coop('revoke', name='alice')
        self.assertEqual(self.c.get('/api/state', headers=auth)[0], 401)

    def test_reject_wrong_code_and_off(self):
        code = self.coop('enable')['code']
        self.assertEqual(self.apply('ZZZZZZZZ', 'bob', self.CRED)[0], 403)
        c, res, _ = self.apply(code, 'bob')                              # server-made credential
        self.assertEqual(c, 200, res)
        cred = res['credential']
        self.assertEqual(self.apply(code, 'eve', cred)[0], 409)          # one credential, one request
        self.assertEqual(self.apply(code, ' ', 'd' * 24)[0], 400)        # no device name
        self.assertEqual(self.apply(code, 'x' * 41, 'd' * 24)[0], 400)   # name too long
        self.assertEqual(self.apply(code, 'eve', 'short')[0], 400)
        self.coop('reject', id=res['id'])
        self.assertEqual(self.claim(cred)[1]['state'], 'rejected')
        self.assertEqual(self.c.get('/api/cooperate')[1]['pending'], [])
        new = self.coop('regen')['code']
        self.assertNotEqual(new, code)
        self.assertEqual(self.apply(code, 'carol', 'e' * 24)[0], 403)    # the old code is dead
        self.coop('disable')
        st = self.c.get('/api/cooperate')[1]
        self.assertEqual((st['enabled'], st['code']), (False, None))
        self.assertEqual(self.apply(new, 'carol', 'e' * 24)[0], 403)
        self.assertEqual(self.c.post('/api/cooperate', {'op': 'regen'})[0], 400)

    def test_pending_limit(self):
        code = self.coop('enable')['code']
        for i in range(members.MAX_PENDING):
            self.assertEqual(self.apply(code, f'p{i}', f'{i:02d}' * 12)[0], 200)
        self.assertEqual(self.apply(code, 'late', 'z' * 24)[0], 429)

    # ---- R16742 (R16611-13): registering a device from its own browser
    def register(self, name, device, cred, headers=TAILNET, **body):
        return self.c.post('/api/join/apply', dict(body, name=name, device=device, credential=cred), headers=headers)

    def collect(self, cred, headers=TAILNET):
        c, res, _ = self.claim(cred, headers)
        self.assertEqual((c, res['state']), (200, 'approved'), res)
        return res

    def test_own_device_over_the_tailnet_needs_no_code(self):
        info = lambda h: {k: v for k, v in self.c.post('/api/join/info', headers=h)[1].items() if k != 'ok'}  # noqa: E731
        self.assertEqual(info(TAILNET), {'via': 'tailnet', 'code_needed': False})
        self.assertEqual(info(FUNNEL), {'via': 'public', 'code_needed': True})
        c, res, _ = self.register('sam', 'phone', self.CRED)            # sharing is off, no family named
        self.assertEqual((c, res['family']), (200, 'fam'), res)
        p = self.c.get('/api/cooperate')[1]['pending'][0]
        self.assertEqual([p[k] for k in ('device', 'via', 'addr', 'member_name', 'may_be_owner')],
                         ['phone', 'tailnet', '100.101.102.103', 'phone', True])
        self.assertEqual(self.c.post('/api/cooperate', {'op': 'approve', 'id': p['id']})[0], 400)    # no default role
        self.coop('approve', id=p['id'], role='owner')
        peek = self.c.post('/api/join/claim', {'credential': self.CRED, 'peek': True}, headers=TAILNET)[1]
        self.assertEqual((peek['state'], 'token' in peek), ('approved', False))
        self.assertEqual(self.claim(self.CRED, FUNNEL)[0], 403)          # an owner's token never leaves the tailnet
        res = self.collect(self.CRED)
        self.assertEqual(res['role'], 'owner')
        who = members.identify(self.fdir, res['token'])
        self.assertEqual((who['person'], who['device'], who['role'], who['local']),
                         (members.OWNER, 'phone', 'owner', False))
        st = self.c.get('/api/cooperate')[1]
        self.assertEqual([(d['id'] == members.LOCAL_ID, d['device']) for d in st['owner']['devices']],
                         [(True, ''), (False, 'phone')])
        self.assertTrue(st['owner']['devices'][1]['used'])               # collecting the token is its first use
        self.assertEqual(st['members'], [])
        self.assertEqual(self.c.post('/api/cooperate', {'op': 'revoke', 'id': members.LOCAL_ID})[0], 400)
        self.coop('revoke', id=who['id'])
        self.assertIsNone(members.identify(self.fdir, res['token']))

    def test_public_request_needs_the_code_and_is_never_the_owner(self):
        for h in (FUNNEL, FWD, dict(TAILNET, **{'CF-Connecting-IP': '1.2.3.4'}),
                  {'X-Forwarded-For': '100.101.102.103, 203.0.113.9'}, {'Host': 'evil.example'}):
            self.assertEqual(self.register('eve', 'pc', self.CRED, h)[0], 403, h)
        code = self.coop('enable')['code']
        self.assertEqual(self.register('eve', 'pc', self.CRED, FUNNEL)[0], 403)
        self.assertEqual(self.register('eve', 'pc', self.CRED, TAILNET, code='ZZZZZZZZ')[0], 403)   # sent: must be right
        c, res, _ = self.register('eve', 'pc', self.CRED, FUNNEL, code=code)
        self.assertEqual(c, 200, res)
        self.assertFalse(self.c.get('/api/cooperate')[1]['pending'][0]['may_be_owner'])
        c, err, _ = self.c.post('/api/cooperate', {'op': 'approve', 'id': res['id'], 'role': 'owner'})
        self.assertEqual(c, 400)
        self.assertIn('public address', err['error'])
        self.coop('approve', id=res['id'], role='member')
        self.assertEqual(members.check(self.fdir, self.collect(self.CRED, FUNNEL)['token']), 'pc')

    def let_in(self, device, cred, role='member', **body):
        rid = self.c.post('/api/join/apply', dict(body, device=device, credential=cred), headers=TAILNET)[1]['id']
        self.coop('approve', id=rid, role=role)
        return self.collect(cred)

    def test_a_device_is_never_added_to_another_member(self):
        """R17998: whatever it is called, each device let in is a member of its own, with its own switches and line; a
        name in use, or once in use, gets a number, and only the owner hears of it."""
        first = self.let_in('phone', 'a' * 24)
        c, res, _ = self.c.post('/api/join/apply', {'device': 'Phone', 'credential': 'b' * 24}, headers=TAILNET)
        self.assertEqual((c, sorted(res)), (200, ['family', 'id', 'ok']))      # nothing says the name is in use
        self.assertEqual(self.c.get('/api/cooperate')[1]['pending'][0]['member_name'], 'Phone-2')
        self.coop('approve', id=res['id'], role='member')
        third = self.let_in('phone', 'c' * 24)                              # one approved, not collected, counts too
        second = self.collect('b' * 24)
        self.assertEqual([members.check(self.fdir, r['token']) for r in (first, second, third)],
                         ['phone', 'Phone-2', 'phone-3'])
        self.assertEqual([r['name'] for r in (first, second, third)], ['phone', 'Phone-2', 'phone-3'])
        st = self.coop('set', name='phone', key='can_code', value=True)        # R16744: that device's only
        self.assertEqual([(m['name'], m['settings']['can_code']) for m in st['members']],
                         [('phone', True), ('phone-3', False), ('Phone-2', False)])
        self.coop('revoke', id=st['members'][0]['id'])
        self.assertEqual([members.check(self.fdir, r['token']) for r in (first, second)], [None, 'Phone-2'])
        self.assertEqual(self.let_in('phone', 'd' * 24)['name'], 'phone-4')     # not the revoked one's name
        # a name that cannot stand in a branch name, or is reserved
        for n, (said, want) in enumerate((('张三的手机', 'device'), ("Sam's iPad", 'Sam-s-iPad'), ('user', 'user-2'))):
            got = self.let_in(said, f'{n}' * 24)
            self.assertEqual(members.check(self.fdir, got['token']), want)
            self.assertEqual(members.listing(self.fdir)[-1]['device'], said)

    def test_own_devices_of_every_board_are_listed_and_revoked_here(self):
        """R17998: the owner's devices, one line each, also those registered on a board beside this one."""
        here = self.let_in('phone', 'a' * 24, 'owner')
        beside = os.path.join(os.path.dirname(self.fdir), 'other')
        os.makedirs(os.path.join(beside, '_board'))
        tv = members.add(beside, members.OWNER, device='tv', role='owner')
        members.add(beside, 'stranger')                                     # that board's member is not listed here
        devs = self.c.get('/api/cooperate')[1]['owner']['devices']
        self.assertEqual([(d['device'], d.get('family')) for d in devs], [('', None), ('phone', None), ('tv', 'other')])
        self.let_in('TV', 'b' * 24, 'owner')                                # numbered among all of them
        self.assertEqual(members.listing(self.fdir)[-1]['device'], 'TV-2')
        self.assertEqual(self.c.post('/api/cooperate', {'op': 'revoke', 'id': members.listing(beside)[1]['id']})[0], 400)
        self.coop('revoke', id=devs[2]['id'])
        self.assertIsNone(members.identify(beside, tv))
        self.assertTrue(members.identify(self.fdir, here['token']))

    def test_approved_before_for_a_member_there_was(self):
        """R17998: an approval from before it, to add a device to a member, not collected yet: a member of its own."""
        members.add(self.fdir, 'alice')
        rid = self.register('alice', 'phone', self.CRED)[1]['id']
        self.coop('approve', id=rid, role='member')
        members._coop_update(self.fdir, lambda c: c['requests'][0].update(name='alice', person='alice'))
        self.assertEqual(self.collect(self.CRED)['name'], 'alice-2')

    def test_older_console_without_a_device_name_still_joins(self):
        code = self.coop('enable')['code']
        members.add(self.fdir, 'alice')
        for cred in ('e' * 24, 'f' * 24):
            rid = self.apply(code, 'alice', cred)[1]['id']
            self.coop('approve', id=rid, role='member')
        self.assertEqual([members.check(self.fdir, self.collect(cred, FWD)['token']) for cred in ('e' * 24, 'f' * 24)],
                         ['alice-2', 'alice-3'])

    @unittest.skipUnless(shutil.which('node'), 'node not installed')
    def test_page_offers_own_device_only_from_inside_the_tailnet(self):
        """Runs the real app.js functions: the choice per request, and what each device row offers."""
        import re
        import subprocess
        with open(os.path.join(os.path.dirname(HERE), 'src', 'brickyard', 'ui', 'static', 'app.js'), encoding='utf-8') as fh:
            js = fh.read()
        part = js[js.index('const COOP_VIA'):js.index('async function coopSet(')]
        m = ("{id: 'm', name: 'pc', device: 'pc', used: 1, settings: {}, executor: {state: 'online'}, "
             "executors: [{id: 'e1', device: 'box', role: 'executor'}%s]}")
        run = ("const esc = s => String(s), age = t => 'T', badge = t => t;" + part + ';process.stdout.write(JSON.stringify(['
               "coopAsk({id: 'a', name: 'phone', device: 'phone', via: 'tailnet', may_be_owner: true, member_name: 'phone'}),"
               "coopAsk({id: 'b', name: 'pc', device: 'pc', via: 'public', may_be_owner: false, member_name: 'pc-2'}),"
               "coopDevice({id: 'local'}), coopDevice({id: 'x', device: 'phone', used: 1, expires: 1, family: 'other'}),"
               "coopMember(" + m % '' + "), coopMember(" + m % ", {id: 'e2', device: 'two', role: 'executor'}" + "),"
               "coopDevices([{id: 'local'}, {id: 'x', device: 'phone', used: 1}], [" + m % '' + "])]))")
        r = subprocess.run(['node', '-e', run], stdout=subprocess.PIPE, stderr=subprocess.PIPE, encoding='utf-8')
        self.assertEqual(r.returncode, 0, r.stderr)
        mine, theirs, here, phone, one, two, merged = json.loads(r.stdout)
        # R18828: one Devices list, no separate Your devices / Members headers: yours (full access) first, then members
        self.assertIn('<b>Devices</b> (3)', merged)
        self.assertNotIn('Your devices', merged)
        self.assertNotIn('<b>Members</b>', merged)
        self.assertLess(merged.index('This computer'), merged.index('phone'))
        self.assertLess(merged.rindex('full access'), merged.index('>member<'))
        self.assertIn('Run by this computer', merged)
        self.assertIn('>member<', one)
        roles = lambda h: re.findall(r'data-role="(\w+)"', h)                # noqa: E731
        self.assertEqual((roles(mine), roles(theirs)), (['owner', 'member'], ['member']))
        self.assertIn('will be called pc-2', theirs)
        self.assertNotIn('will be called', mine)
        self.assertNotIn('<button', here)
        self.assertIn('registered on other', phone)
        revokes = lambda h: re.findall(r'data-op="revoke" data-id="(\w+)"', h)      # noqa: E731
        self.assertEqual([revokes(h) for h in (phone, one, two)], [['x'], ['m'], ['m', 'e1', 'e2']])

    def test_approval_taken_back_before_the_token_is_collected(self):
        rid = self.register('sam', 'phone', self.CRED)[1]['id']
        self.coop('approve', id=rid, role='owner')
        self.assertEqual(self.c.get('/api/cooperate')[1]['approved'][0]['role'], 'owner')
        self.coop('reject', id=rid)
        self.assertEqual(self.claim(self.CRED, TAILNET)[1]['state'], 'rejected')

    def test_requests_without_a_code_cannot_fill_the_list_and_expire(self):
        src = lambda i: {'X-Forwarded-For': f'100.64.0.{i}'}                # noqa: E731
        for i in range(members.MAX_PER_SOURCE):
            self.assertEqual(self.register(f'p{i}', 'x', f'{i:02d}' * 12, src(1))[0], 200)
        self.assertEqual(self.register('more', 'x', 'z' * 24, src(1))[0], 429)
        for i in range(members.MAX_PER_SOURCE, members.MAX_OPEN_PENDING):
            self.assertEqual(self.register(f'p{i}', 'x', f'{i:02d}' * 12, src(i + 10))[0], 200)
        self.assertEqual(self.register('more', 'x', 'z' * 24, src(99))[0], 429)
        code = self.coop('enable')['code']
        self.assertEqual(self.apply(code, 'friend', self.CRED)[0], 200)     # a code still gets in
        later = time.time() + members.PENDING_TTL_S
        self.assertEqual(members.cooperate_status(self.fdir, now=later)['pending'], [])
        self.assertEqual(members.claim(self.fdir, self.CRED, now=later)['state'], 'unknown')

    def test_owner_endpoints_refuse_remote(self):
        tok = members.add(self.fdir, 'alice')
        for h, want in ((FWD, 401), (dict(FWD, Authorization='Bearer ' + tok), 403)):
            self.assertEqual(self.c.get('/api/cooperate', headers=h)[0], want)
            self.assertEqual(self.c.post('/api/cooperate', {'op': 'enable'}, headers=h)[0], want)
            self.assertEqual(self.c.get("/api/own_devices", headers=h)[0], want)        # R16743
            self.assertEqual(self.c.post("/api/own_devices", {"op": "enable"}, headers=h)[0], want)
        self.assertFalse(members._coop(self.fdir)['enabled'])
        self.assertFalse(members.own_devices(self.fdir)["enabled"])
        self.assertEqual(self.claim('q' * 24)[1]['state'], 'unknown')

    def test_own_devices_switch_records_the_wish(self):
        """R16743: off by default; the console only records it (pending until a daemon acted)."""
        st = self.c.get('/api/own_devices')[1]
        self.assertEqual((st['enabled'], st['pending'], st['state']), (False, False, 'unknown'))
        self.assertIn('没装', st['missing'])
        c, st, _ = self.c.post('/api/own_devices', {'op': 'enable'})
        self.assertEqual((c, st['enabled'], st['pending']), (200, True, True))
        self.assertEqual(self.c.post('/api/own_devices', {'op': 'x'})[0], 400)

    def test_funnel_status_parse(self):
        members._funnel_cache.clear()
        ran = mock.Mock(returncode=0, stdout='{"AllowFunnel": {"h.ts.net:443": true}}', stderr='')
        with mock.patch.object(members, '_tailscale_exe', return_value='tailscale'), \
                mock.patch('subprocess.run', return_value=ran):
            self.assertEqual(members.funnel_status(now=0)['state'], 'on')
            ran.stdout = '{}'
            self.assertEqual(members.funnel_status(now=100)['state'], 'off')
            ran.returncode = 1
            self.assertEqual(members.funnel_status(now=200)['state'], 'unknown')


class FunnelSyncTest(unittest.TestCase):
    """R10169: Funnel is on while ANY family on this machine shares, off when none does; only the https:443
    handler proxying to the console's port is touched; nothing runs when it already matches."""

    def setUp(self):
        from brickyard.daemon import console
        self.root = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.root, True)
        self.a, self.b = (os.path.join(self.root, n) for n in ('a', 'b'))
        for d in (self.a, self.b):
            os.makedirs(os.path.join(d, '_board'))
        console.write_record(self.a, [], '127.0.0.1', 8765)       # the one console, home family a (this process)
        self.status, self.calls, self.broken = {}, [], False
        self.ts = {'BackendState': 'Running', 'CertDomains': ['h.ts.net']}
        p = mock.patch.object(members, '_tailscale_exe', return_value='ts')
        p.start()
        self.addCleanup(p.stop)
        p = mock.patch.dict(os.environ, {'AB_FUNNEL_AUTO': ''})
        p.start()
        self.addCleanup(p.stop)

    def run_ts(self, args, timeout):
        """A fake tailscale: keeps the serve config as the real one does (`serve` on a public entry drops
        AllowFunnel, `--https=443 off` drops the handler). self.broken: it says yes and changes nothing."""
        self.calls.append(args[1:])
        if args[1:3] == ['funnel', 'status']:
            return 0, json.dumps(self.status) + '\nWarning: client version differs'
        if args[1] == 'status':
            return 0, json.dumps(self.ts)
        if not self.broken:
            if args[-1] == 'off':
                self.status = {}
            else:
                self.served('http://127.0.0.1:' + args[-1], on=args[1] == 'funnel')
        return 0, ''

    def changes(self):
        return [c for c in self.calls if c[:2] != ['funnel', 'status'] and c[0] != 'status']

    def served(self, target='http://127.0.0.1:8765', on=True):
        self.status = {'Web': {'h.ts.net:443': {'Handlers': {'/': {'Proxy': target}}}},
                       'AllowFunnel': {'h.ts.net:443': on}}

    def sync(self, fdir):
        return members.funnel_sync(fdir, run=self.run_ts)

    def test_any_family_sharing_turns_it_on(self):
        self.assertEqual(self.sync(self.b)['action'], 'none')     # nobody shares, Funnel off: nothing runs
        self.assertEqual(self.calls, [['funnel', 'status', '--json']])
        members.enable(self.b)                                      # b shares (a sibling: same console port)
        res = self.sync(self.b)
        self.assertEqual((res['action'], res['ok'], res['sharing']), ('on', True, ['b']))
        self.assertEqual(self.changes(), [['funnel', '--bg', '--yes', '8765']])
        with open(members.funnel_auto_path(self.b), encoding='utf-8') as fh:
            self.assertEqual(json.load(fh)['action'], 'on')
        self.assertTrue(os.path.isfile(os.path.join(self.a, '_runtime', 'funnel_auto.json')))  # console's home
        self.served()
        n = len(self.calls)
        self.assertEqual(self.sync(self.a)['action'], 'none')     # already on: only the status read
        self.assertEqual(len(self.calls), n + 1)

    def test_off_only_when_none_shares_and_only_our_port(self):
        members.enable(self.a)
        members.enable(self.b)
        self.served()
        members.disable(self.a)
        self.assertEqual(self.sync(self.a)['action'], 'none')     # b still shares: stays on
        members.disable(self.b)
        res = self.sync(self.b)
        self.assertEqual((res['action'], res['ok'], self.changes()), ('off', True, [['funnel', '--yes', '--https=443', 'off']]))
        self.served('http://127.0.0.1:3000')                       # 443 serves something else of the user's
        self.assertEqual(self.sync(self.b)['action'], 'none')     # left alone
        members.enable(self.b)
        res = self.sync(self.b)
        self.assertEqual((res['action'], res['ok']), ('skip', False))
        self.assertIn('443', res['message'])

    def test_stuck_on_tailnet_permission_keeps_the_link(self):
        members.enable(self.a)

        def run(args, timeout):
            if args[1:3] == ['funnel', 'status']:
                return 0, '{}'
            return None, 'Funnel is not enabled on your tailnet.\nTo enable, visit:\n\n  https://login.tailscale.com/f/funnel?node=abc\n'
        res = members.funnel_sync(self.a, run=run)
        self.assertEqual((res['action'], res['ok'], res['url']), ('on', False, 'https://login.tailscale.com/f/funnel?node=abc'))
        self.assertEqual(members.cooperate_status(self.a)['funnel_auto']['url'], res['url'])

    def test_my_devices_opens_the_tailnet_only_and_closes_again(self):
        """R16743: nobody shares + My devices on = `serve` (never Funnel); off again = closed."""
        members.set_own_devices(self.b, True, now=5)       # set from b's page: one switch for the machine
        self.assertEqual(members.own_devices(self.a), {'enabled': True, 't': 5})
        res = self.sync(self.a)
        self.assertEqual((res['action'], res['ok'], res['want'], res['devices_t']), ('lan', True, 'lan', 5))
        self.assertEqual(self.changes(), [['serve', '--bg', '--yes', '8765']])
        self.assertEqual(self.status['AllowFunnel'], {'h.ts.net:443': False})
        said = res['message']
        self.assertEqual((self.sync(self.b)['action'], len(self.changes())), ('none', 1))
        st = members.own_devices_status(self.b, run=self.run_ts)
        self.assertEqual((st['enabled'], st['pending'], st['state'], st['address'], st['missing']),
                         (True, False, 'lan', 'https://h.ts.net', None))
        self.assertEqual(st['last']['message'], said)      # a second daemon with nothing to do keeps it
        members.set_own_devices(self.a, False, now=6)
        self.assertTrue(members.own_devices_status(self.a, run=self.run_ts)['pending'])
        res = self.sync(self.a)
        self.assertEqual((res['action'], res['ok'], self.status), ('off', True, {}))

    def test_sharing_off_goes_back_to_the_tailnet_not_to_closed(self):
        members.set_own_devices(self.a, True)
        members.enable(self.b)
        self.assertEqual(self.sync(self.a)['action'], 'on')
        members.disable(self.b)
        res = self.sync(self.b)
        self.assertEqual((res['action'], res['ok'], res['was']), ('lan', True, 'public'))
        self.assertEqual(self.changes(), [['funnel', '--bg', '--yes', '8765'], ['serve', '--bg', '--yes', '8765']])
        self.assertFalse(self.status['AllowFunnel']['h.ts.net:443'])

    def test_still_public_after_the_change_is_reported(self):
        """Tailscale answers yes but the entry stays public: not ok, with the command (My devices on and off)."""
        self.broken = True
        for on in (True, False):
            members.set_own_devices(self.a, on)
            self.served()
            res = self.sync(self.a)
            self.assertFalse(res['ok'], res)
            self.assertIn('tailscale funnel --https=443 off', res['message'])
        self.status = {}
        members.enable(self.a)
        self.assertFalse(self.sync(self.a)['ok'])          # and one that did not open is not called open

    def test_taking_public_back_does_not_wait_for_what_is_missing(self):
        members.set_own_devices(self.a, True)
        self.ts = {'BackendState': 'Running', 'CertDomains': None}
        self.served()
        self.assertEqual((self.sync(self.a)['action'], self.status['AllowFunnel']['h.ts.net:443']), ('lan', False))

    def test_443_of_another_service_is_left_alone(self):
        members.set_own_devices(self.a, True)
        other = {'TCP': {'443': {'TCPForward': '127.0.0.1:22'}}}
        mixed = {'Web': {'h.ts.net:443': {'Handlers': {'/': {'Proxy': 'http://127.0.0.1:8765'}, '/x': {'Proxy': 'http://127.0.0.1:3000'}}}}}
        for self.status in (other, mixed):
            res = self.sync(self.a)
            self.assertEqual((res['action'], res['ok'], self.changes()), ('skip', False, []))
            self.assertIn('tailscale serve --bg 8765', res['message'])
            self.assertEqual(members.own_devices_status(self.a, run=self.run_ts)['state'], 'other')

    def test_what_is_missing_is_said(self):
        members.set_own_devices(self.a, True)
        for ts, word in (({'BackendState': 'NeedsLogin'}, '登录'), ({'BackendState': 'Stopped'}, '连接'),
                         ({'BackendState': 'Running', 'CertDomains': None}, 'HTTPS')):
            self.ts = ts
            res = self.sync(self.a)
            self.assertEqual((res['ok'], self.changes()), (False, []))
            self.assertIn(word, res['message'])
            self.assertIn(word, members.own_devices_status(self.a, run=self.run_ts)['missing'])
        with mock.patch.object(members, '_tailscale_exe', return_value=None):
            self.assertFalse(self.sync(self.a)['ok'])
            self.assertIn('没装', members.own_devices_status(self.a, run=self.run_ts)['missing'])

    def test_daemon_runs_it_at_start_and_once_per_setting(self):
        """The daemon's step: at its start, then only when the switch was set anew and no other daemon acted on it."""
        from types import SimpleNamespace
        from brickyard.daemon import clocks, core_cloud
        ran = []
        tick = SimpleNamespace(dry=False, family_dir=self.a, reg=SimpleNamespace(log=lambda e: None))

        def step():
            with mock.patch.object(members, 'funnel_sync', side_effect=lambda f: ran.append(f) or {'action': 'none', 'ok': True}), \
                    mock.patch.object(core_cloud.threading, 'Thread', side_effect=lambda target, **k: SimpleNamespace(start=target)):
                core_cloud.CloudSteps.funnel_checks(tick)
            return len(ran)
        self.assertEqual((step(), step()), (1, 1))
        tok = clocks.control_token(self.a)
        members.set_own_devices(self.b, True, now=7)        # from b's page: a, the console's home, hears of it too
        self.assertNotEqual(clocks.control_token(self.a), tok)
        self.assertEqual((step(), step()), (2, 2))
        members.set_own_devices(self.a, False, now=8)
        self.sync(self.b)                                   # b's daemon was first
        self.assertEqual(step(), 2)

    def test_off_switch(self):
        with mock.patch.dict(os.environ, {'AB_FUNNEL_AUTO': 'off'}):
            members.enable(self.a)
            members.set_own_devices(self.a, True)
            self.assertEqual(self.sync(self.a)['action'], 'skip')
        self.assertEqual(self.calls, [])


class JoinTwoConsolesTest(ServerBase):
    """R8635-3: two consoles on this machine: the host (self.c, ServerBase) and an applicant's console (self.j),
    whose /api/joining forwards to the host's port instead of the public address."""
    runtime = False

    def setUp(self):
        super().setUp()
        import threading
        from test_ui import Client, make_family
        from brickyard.ui.server import make_server
        self.jtmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.jtmp.cleanup)
        self.jdir = make_family(self.jtmp.name)
        self.jsrv = make_server(self.jdir, port=0)
        threading.Thread(target=self.jsrv.serve_forever, daemon=True).start()
        self.addCleanup(self.jsrv.server_close)
        self.addCleanup(self.jsrv.shutdown)
        self.j = Client(self.jsrv)
        self.host = self.c.base
        p = mock.patch.object(members, '_tailscale_exe', return_value=None)
        p.start()
        self.addCleanup(p.stop)

    def tearDown(self):
        """R14322: a request still pending on the host leaves the applicant's join watcher holding a claim call
        there, which re-reads the host's cooperate.json every JOIN_HOLD_LOOK_S; deleting the host's temp dir under
        it fails on Windows (WinError 32). Decide every pending request so the held call answers and the watcher
        ends, then wait for it (no deadline, R11189) before the host is torn down."""
        for req in self.c.get('/api/cooperate')[1].get('pending') or []:
            self.c.post('/api/cooperate', {'op': 'reject', 'id': req['id']})
        if (members._joining(self.jdir) or {}).get('url') == self.host:
            while members._watching(self.jdir):
                with members._WATCH:
                    members._WATCH.wait(0.1)
        super().tearDown()

    def joining(self, **body):
        c, res, _ = self.j.post('/api/joining', body)
        return c, res

    def code(self):
        self.c.post('/api/cooperate', {'op': 'enable'})
        members.finish_switch(self.fdir, 'enable', True, 'done')      # R9104-1: what the daemon does
        return self.c.get('/api/cooperate')[1]['code']

    def test_watcher_stores_the_decision_when_it_is_made(self):
        """R14214 (R14137 P4): after apply the applicant's console holds a claim call on the host; the owner's
        approval answers it at once and the token is stored with no page asking (no 15 s polling).
        R15024: no time limit and no elapsed-time bound (R11189): the held call's look interval and its longest hold
        are 3600 s here, so a decision stored at all was heard through the wake-up, not a later look or a new call."""
        for name in ('JOIN_HOLD_LOOK_S', 'JOIN_HOLD_MAX_S'):
            p = mock.patch.object(members, name, 3600)
            p.start()
            self.addCleanup(p.stop)        # cleanups run after tearDown: its reject wakes the held call first
        code = self.code()
        self.assertEqual(self.joining(op='apply', code=code, name='bob', url=self.host)[0], 200)
        self.assertTrue(members._watching(self.jdir))
        pend = self.c.get('/api/cooperate')[1]['pending']
        time.sleep(0.5)                                   # most likely held on the host by now (R14876 covers not yet)
        self.assertEqual(self.c.post('/api/cooperate', {'op': 'approve', 'id': pend[0]['id'], 'role': 'member'})[0], 200)
        with members._WATCH:
            members._WATCH.wait_for(lambda: members.joining_status(self.jdir)['state'] != 'pending')
        self.assertEqual(members.joining_status(self.jdir)['state'], 'joined')
        self.assertEqual(members.coordinator(self.jdir)['url'], self.host)
        with members._WATCH:                              # nothing pending: the watcher ends
            members._WATCH.wait_for(lambda: not members._watching(self.jdir))
        self.assertIsNone(members.watch_join(self.jdir))

    def test_held_claim_sees_a_decision_written_between_look_and_wait(self):
        """R14876: a decision written after a look answered pending but before the held call waits (its notify
        reaches nobody) makes it look again at once, not after JOIN_HOLD_LOOK_S."""
        import threading
        waits = []

        class Cond(type(threading.Condition())):
            def wait(self, timeout=None):
                waits.append(timeout)
                return super().wait(0)
        answers = iter([{'state': 'pending'}, {'state': 'approved'}])

        def look():
            res = next(answers)
            if res['state'] == 'pending':
                members._coop_update(self.fdir, lambda c: None)    # the owner decides right after this look
            return res
        with mock.patch.object(members, '_COOP_CHANGED', Cond()):
            res = members.held_claim(look, 25)
        self.assertEqual(res, {'state': 'approved', 'hold_s': 25})
        self.assertEqual(waits, [])

    def test_held_claim_answers_on_the_decision(self):
        """R14214: /api/join/claim with hold_s waits while pending and echoes hold_s; without it, answers at once."""
        import threading
        code = self.code()
        cred = 'c' * 32
        c, res, _ = self.c.post('/api/join/apply', {'code': code, 'name': 'carol', 'credential': cred},
                                headers=FWD)
        self.assertEqual(c, 200, res)
        self.assertNotIn('hold_s', self.c.post('/api/join/claim', {'credential': cred}, headers=FWD)[1])
        got = {}
        th = threading.Thread(target=lambda: got.update(
            res=self.c.post('/api/join/claim', {'credential': cred, 'hold_s': 25}, headers=FWD)[1]))
        th.start()
        time.sleep(0.5)
        self.assertTrue(th.is_alive())
        self.assertEqual(self.c.post('/api/cooperate', {'op': 'reject', 'id': res['id']})[0], 200)
        th.join()                                         # R15024: no deadline (R11189)
        self.assertEqual((got['res']['state'], got['res']['hold_s']), ('rejected', 25))

    def test_a_held_claim_waits_without_writing(self):
        """R16742: asking about a pending request changes nothing, so it writes nothing. Each look used to rewrite
        cooperate.json, which counted as a change and woke the same held call at once: it spun instead of waiting."""
        cred = 'w' * 32
        members.apply(self.fdir, self.code(), 'wendy', cred)
        looks = []

        def look():
            looks.append(1)
            return members.claim(self.fdir, cred)
        before = members._COOP_WRITES
        self.assertEqual(members.held_claim(look, 1)['state'], 'pending')
        self.assertLessEqual(len(looks), 3)
        self.assertEqual(members._COOP_WRITES, before)

    def test_apply_approve_open(self):
        code = self.code()
        c, res = self.joining(op='apply', code=code, name='bob', url=self.host)
        self.assertEqual((c, res['joining']['state']), (200, 'pending'), res)
        self.assertEqual(res['joining']['family'], 'fam')
        st = self.j.get('/api/state')[1]
        self.assertEqual(st['joining']['state'], 'pending')
        self.assertNotIn('credential', json.dumps(st['joining']))
        self.assertEqual(self.joining(op='check')[1]['joining']['state'], 'pending')
        self.assertEqual(self.joining(op='open')[0], 400)                 # R10564-6: no token link at all
        self.assertEqual(self.joining(op='apply', code=code, name='bob2', url=self.host)[0], 409)   # one at a time
        pend = self.c.get('/api/cooperate')[1]['pending']
        self.assertEqual([p['name'] for p in pend], ['bob'])
        self.assertEqual(self.c.post('/api/cooperate', {'op': 'approve', 'id': pend[0]['id'], 'role': 'member'})[0], 200)
        # R14876: the page's check waits only JOIN_CHECK_WAIT_S for the watcher to store the decision; a loaded
        # full suite can take longer. Wait for the watcher with no deadline (R11189), then check what is stored.
        with members._WATCH:
            members._WATCH.wait_for(lambda: members.joining_status(self.jdir)['state'] != 'pending')
        c, res = self.joining(op='check')
        self.assertEqual(res['joining']['state'], 'joined', res)
        co = members.coordinator(self.jdir)
        self.assertEqual((co['mode'], co['url']), ('remote', self.host))
        self.assertEqual(self.joining(op='check')[1]['joining']['state'], 'joined')   # asking again is harmless
        # R10564-1: the joined family's picker now lists the shared board right after it, under a key no local
        # family can have, labelled with the host's family name; no token in it
        st = self.j.get('/api/state')[1]
        mine = st['family']
        shared = [f for f in st['families'] if f.get('shared')]
        self.assertEqual([(f['name'], f['label'], f['dir'], f['current']) for f in shared],
                         [('shared:' + mine, 'fam · shared', None, False)])
        names = [f['name'] for f in st['families']]
        self.assertEqual(names.index('shared:' + mine), names.index(mine) + 1)
        self.assertEqual(shared[0]['shared']['name'], 'bob')
        self.assertNotIn('abm_', json.dumps(st['families']))
        self.assertEqual(members.shared_local('shared:' + mine), mine)
        from brickyard.ui import famadmin
        from brickyard.control.common import UsageError
        with self.assertRaises(UsageError):
            famadmin.check_name('shared:' + mine)
        self.assertEqual(self.joining(op='open')[0], 400)                 # R10564-6: no token link at all
        # R10564-7: the page has no button or link left for it; the approval toast points to the picker row
        self.assertFalse(hasattr(members, 'join_link'))
        js = self.j.get('/app.js')[1]
        for gone in ('join-open', 'Open shared board'):              # (#token= reading stays: CLI-made tokens)
            self.assertNotIn(gone, js)
        self.assertIn('· shared" in the family list', js)
        tok = members.coordinator(self.jdir)['token']
        self.assertTrue(tok.startswith('abm_'), tok)
        # the stored token opens the host's board as bob, through the tunnel
        auth = dict(FWD, Authorization='Bearer ' + tok)
        c, st, _ = self.c.get('/api/state?family=fam', headers=auth)
        self.assertEqual((c, st['member']), (200, 'bob'))
        self.assertNotIn('joining', st)                                   # a member never sees the host's own
        self.assertEqual([m['name'] for m in self.c.get('/api/cooperate')[1]['members']], ['bob'])
        # leaving: back to local here; the host still lists bob until its owner revokes him
        self.assertEqual(self.joining(op='forget')[1]['joining']['state'], 'none')
        self.assertEqual(members.coordinator(self.jdir)['mode'], 'local')
        self.assertFalse([f for f in self.j.get('/api/state')[1]['families'] if f.get('shared')])   # R10564-1

    def stream_into(self, push, key, fdir):
        """Run one page stream of `push` on a thread; -> (messages list, wait(n) -> the first n of them)."""
        import threading
        out, cond = [], threading.Condition()

        def write(m):
            with cond:
                out.append(m)
                cond.notify_all()
        threading.Thread(target=push.stream, args=(key, write, fdir, ''), daemon=True).start()

        def upto(n):
            with cond:      # no deadline (R11189): a hang fails the run by its own limit
                cond.wait_for(lambda: len(out) >= n)
                return out[:n]
        self.addCleanup(push.close)
        return out, upto

    def test_shared_board_subscribes_to_the_host(self):
        # R14997 (R14510-3): the member's console holds the host's /api/member/watch with the member token (the
        # same subscription as its own family's); a host write reaches the page, the pair comes from the host's
        # summary view, and local picker reads still never ask the host
        from brickyard.ui import sharedproxy
        from brickyard.ui.server import BOOT
        members.join(self.jdir, self.host, members.add(self.fdir, 'bob'))
        members._save_joining(self.jdir, {'state': 'joined', 'family': 'fam', 'name': 'bob', 'url': self.host})
        self.jsrv.families.sync = True
        self.assertEqual(self.j.get('/api/summary?family=shared:fam')[0], 403)

        def picker(path):
            c, body, _ = self.j.get(path)
            self.assertEqual(c, 200)
            row = next(f for f in body['families'] if f.get('shared'))
            return row['needs_you'], row['power']
        key, push = 'shared:fam', self.jsrv.push
        with mock.patch.object(sharedproxy, 'forward', wraps=sharedproxy.forward) as forward:
            for path in ('/api/state', '/api/families', '/api/state?family=fam'):
                self.assertEqual(picker(path), (None, None))
            forward.assert_not_called()                                  # local reads never ask the host
        out, upto = self.stream_into(push, key, self.jdir)
        hello, summ = upto(2)
        self.assertEqual(hello, {'hello': BOOT})
        self.assertEqual(set(summ['summary']), {'needs_you', 'power'})
        self.assertEqual(picker('/api/families'), (summ['summary']['needs_you'], summ['summary']['power']))
        self.board.post('request', 'scripts', 'user', 'a task on the host')
        self.assertEqual(upto(3)[2], {'changed': True})

    def test_shared_host_unreachable_the_page_is_told_why(self):
        # R14997 (R14496): nothing listens at the host's address: no hello, one `down` line with the sharedproxy
        # reason and its sentence, then the stream ends (the page waits before it connects again)
        import socket
        from brickyard.ui import sharedproxy
        s = socket.socket()
        s.bind(('127.0.0.1', 0))
        dead = 'http://127.0.0.1:%d' % s.getsockname()[1]
        s.close()
        members.join(self.jdir, dead, members.add(self.fdir, 'bob'))
        members._save_joining(self.jdir, {'state': 'joined', 'family': 'fam', 'name': 'bob', 'url': dead})
        out = []
        self.jsrv.push.stream('shared:fam', out.append, self.jdir, '')
        self.assertEqual(len(out), 1, out)
        self.assertEqual(out[0]['down']['reason'], 'refused')
        self.assertIn(sharedproxy.MESSAGES['refused'], out[0]['down']['error'])

    def test_join_approval_shows_on_both_pages_at_once(self):
        # R14997 (R14493 point 2): the owner's approve and the applicant's stored token each ring their console,
        # so the host's page and the applicant's page are told `changed` with nothing else moving
        hpush, jpush = self.srv.push, self.jsrv.push
        for p in (hpush, jpush):
            p.start()
            self.addCleanup(p.listener.close)
        code = self.code()
        self.assertEqual(self.joining(op='apply', code=code, name='bob', url=self.host)[1]['joining']['state'],
                         'pending')
        hout, hupto = self.stream_into(hpush, None, None)
        jout, jupto = self.stream_into(jpush, None, None)
        hupto(1)
        jupto(1)                                                         # hello on each
        hpush.look()
        jpush.look()                                                     # what moved before is told now
        hn, jn = len(hout), len(jout)
        pend = self.c.get('/api/cooperate')[1]['pending']
        self.assertEqual(self.c.post('/api/cooperate', {'op': 'approve', 'id': pend[0]['id'], 'role': 'member'})[0], 200)
        self.assertEqual(hupto(hn + 1)[hn], {'changed': True})
        self.assertEqual(jupto(jn + 1)[jn], {'changed': True})
        with members._WATCH:
            members._WATCH.wait_for(lambda: members.joining_status(self.jdir)['state'] != 'pending')
        self.assertEqual(self.j.get('/api/state')[1]['joining']['state'], 'joined')

    def test_shared_board_through_own_console(self):
        # R10564-2: after joining, the member's own console forwards the board routes to the host with the token
        from brickyard.control.common import paths
        from brickyard.ui import sharedproxy
        key = sharedproxy.shared_key(paths(self.jdir)['name'])
        q = '?family=' + key
        self.assertEqual(self.j.get('/api/state' + q)[0], 409)              # not joined yet: nothing goes out
        code = self.code()
        self.joining(op='apply', code=code, name='bob', url=self.host)
        self.c.post('/api/cooperate', {'op': 'approve', 'id': self.c.get('/api/cooperate')[1]['pending'][0]['id'],
                                       'role': 'member'})
        # R15024 (as R14876 at test_apply_approve_open): the check waits only JOIN_CHECK_WAIT_S for the watcher to
        # store the decision, too short under a loaded full suite: wait for it with no deadline (R11189) first
        with members._WATCH:
            members._WATCH.wait_for(lambda: members.joining_status(self.jdir)['state'] != 'pending')
        self.assertEqual(self.joining(op='check')[1]['joining']['state'], 'joined')
        c, st, _ = self.j.get('/api/state' + q)
        self.assertEqual((c, st.get('member')), (200, 'bob'), st)
        self.assertNotIn('abm_', json.dumps(st))                           # the token never reaches the page
        c, res, _ = self.j.post('/api/submit' + q, {'text': '@scripts from bob at home', 'family': key})
        self.assertEqual(c, 200, res)
        ev = [e for e in self.board.events() if e.get('id') == res['id']][0]
        self.assertEqual(ev['trigger']['member'], 'bob')                    # on the host's board, as bob
        self.assertEqual(self.j.get('/api/card?id=' + res['id'] + '&family=' + key)[0], 200)
        jb = os.path.join(paths(self.jdir)['board'], 'board.jsonl')
        self.assertNotIn('from bob at home', open(jb, encoding='utf-8').read() if os.path.exists(jb) else '')
        # R10564-3: the shared item carries the host's count and dot (what bob sees there), in the local picker
        # and on the shared page, whose picker is this console's own list with the shared item current
        fams = self.jsrv.families
        fams.sync = True
        auth = dict(FWD, Authorization='Bearer ' + members.coordinator(self.jdir)['token'])
        hrow = self.c.get('/api/state?family=fam', headers=auth)[1]['families'][0]
        want = (hrow['needs_you'], hrow['power'])
        self.assertIsNotNone(want[0])
        row = lambda st: [(f['needs_you'], f['power']) for f in st['families'] if f['name'] == key]
        self.assertEqual(row(self.j.get('/api/state')[1]), [want])
        st = self.j.get('/api/state' + q)[1]
        self.assertEqual((st['member'], row(st)), ('bob', [want]))
        self.assertEqual([(f['name'], f['current']) for f in st['families']],
                         [(paths(self.jdir)['name'], False), (key, True)])
        # ETag: of the whole reply (the host's view + this console's list); a 304 while both hold, a full reply once
        # the host's board or the local list moved
        tag, body = fams.shared_state(key, self.jdir)
        self.assertIsNotNone(body)
        self.assertEqual(fams.shared_state(key, self.jdir, tag), (tag, None))
        self.assertEqual(self.j.get('/api/state' + q, headers={'If-None-Match': tag})[0], 304)
        self.board.post('request', 'scripts', 'user', 'a new host task')
        tag2, body = fams.shared_state(key, self.jdir, tag)
        self.assertNotEqual(tag2, tag)
        self.assertIn('a new host task', body.decode('utf-8'))
        from brickyard.board import Board
        Board(os.path.join(os.path.dirname(self.jdir), 'otherfam', '_board')).post('request', 'x', 'user', 'local')
        self.assertIsNotNone(fams.shared_state(key, self.jdir, tag2)[1])
        # owner routes are refused here, before anything is sent
        self.assertEqual(self.j.get('/api/settings' + q)[0], 403)
        self.assertEqual(self.j.post('/api/pause' + q, {})[0], 403)
        self.assertEqual(self.j.post('/api/cooperate' + q, {'op': 'regen'})[0], 403)
        # host gone: 502 with one plain sentence (R10564-4): nothing listens there = its console is not running;
        # every read says so (R15247: never answered from anything kept here)
        members.join(self.jdir, 'http://127.0.0.1:9', members.coordinator(self.jdir)['token'])
        for p in ('/api/state' + q, '/api/tasks' + q, '/api/waiting' + q):
            c, res, _ = self.j.get(p)
            self.assertEqual((c, res['reason']), (502, 'refused'), (p, res))
            self.assertEqual(res['error'], sharedproxy.MESSAGES['refused'])
            self.assertNotIn('abm_', json.dumps(res))
        # left the board: refused again
        self.joining(op='forget')
        self.assertEqual(self.j.get('/api/state' + q)[0], 409)

    def test_every_console_reads_from_the_board_service(self):
        # R15247 (R14993-B): the owner's console, a member's token on the host console and a member's own console
        # showing the shared board all read the board through the board service's views (boardview.FamilyViews.view,
        # here inproc); the member's two get memberview's whitelist only, the Model / Effort pickers' lists included,
        # and the shared board's reads never use the old forward
        from brickyard import boardview
        from brickyard.ui import memberview, sharedproxy
        tok = members.add(self.fdir, 'bob')
        members.join(self.jdir, self.host, tok)
        members._save_joining(self.jdir, {'state': 'joined', 'family': 'fam', 'name': 'bob', 'url': self.host})
        cid = self.board.post('request', 'scripts', 'user', 'a task on the host')['id']
        from brickyard.control.common import paths
        q = 'family=shared:' + paths(self.jdir)['name']
        H, J = (os.path.normcase(os.path.abspath(d)) for d in (self.fdir, self.jdir))
        seen = []
        real = boardview.FamilyViews.view

        def spy(views, member, body):
            seen.append((os.path.normcase(views.fdir), member, body.get('what')))
            return real(views, member, body)

        def took(call):     # (the picker's background counts ask summary views in between: not these reads)
            self.assertIn(call, seen)
            seen.clear()

        def allowed(st):
            self.assertLessEqual(set(st), set(memberview.STATE_KEYS) | {'sessions', 'family_dir', 'member', 'can_code'})
            self.assertEqual(set(st['sessions']), {'daemon'})
            self.assertEqual(set(st['sessions']['daemon']), set(memberview.PICKER_KEYS))
            self.assertEqual(st['member'], 'bob')
            self.assertIn(cid, [t['id'] for t in st['tasks']['tasks']])
        with mock.patch.object(boardview.FamilyViews, 'view', spy), \
                mock.patch.object(sharedproxy, 'forward', side_effect=AssertionError('a read is not forwarded')):
            self.assertEqual(self.c.get('/api/state')[0], 200)
            took((H, members.OWNER, 'state'))
            c, st, _ = self.c.get('/api/state?family=fam', headers=dict(FWD, Authorization='Bearer ' + tok))
            self.assertEqual(c, 200, st)
            allowed(st)
            took((H, 'bob', 'state'))
            c, st, _ = self.j.get('/api/state?' + q)
            self.assertEqual(c, 200, st)
            allowed(st)
            took((H, 'bob', 'state'))
            self.assertEqual(self.j.get('/api/state')[0], 200)   # the member's console on its own family: owner
            took((J, members.OWNER, 'state'))
            for path, what in (('/api/tasks?', 'tasks'), ('/api/waiting?', 'waiting'), ('/api/workloads?', 'workloads'),
                               (f'/api/card?id={cid}&', 'card'), (f'/api/titles?ids={cid}&', 'titles'),
                               ('/api/route?text=%40scripts+hi&', 'route')):
                c, res, _ = self.j.get(path + q)
                self.assertEqual(c, 200, (path, res))
                took((H, 'bob', what))
            self.assertEqual(self.j.get('/api/card?id=R99999&' + q)[0], 404)       # the view's own answer

    def test_shared_board_unreachable_reasons(self):
        # R10564-4: each way the host can be unreachable gets its own plain sentence
        import io
        import socket
        import urllib.error
        from brickyard.ui import sharedproxy
        members.join(self.jdir, 'https://host.example.ts.net', 'abm_x')
        members._save_joining(self.jdir, dict(members._joining(self.jdir) or {}, state='joined', family='fam'))

        def opener_raising(exc):
            def op(req, timeout=None):
                raise exc
            return op
        cases = [   # each a maker: an HTTPError is closed once read
            (lambda: urllib.error.URLError(socket.gaierror(11001, 'getaddrinfo failed')), 'funnel_off'),
            (lambda: urllib.error.URLError(ConnectionRefusedError(10061, 'refused')), 'refused'),
            (lambda: urllib.error.URLError(socket.timeout('timed out')), 'timeout'),
            (lambda: TimeoutError('timed out'), 'timeout'),
            (lambda: urllib.error.HTTPError('u', 502, 'Bad Gateway', {}, io.BytesIO(b'')), 'console_off'),
        ]
        from brickyard.ui.boardconn import ConnError, HostConn
        for make, want in cases:
            exc = make()
            c, raw, _ = sharedproxy.forward(self.jdir, 'POST', '/api/submit', '', {}, opener=opener_raising(exc))
            res = json.loads(raw)
            self.assertEqual((c, res['reason'], res['error']), (502, want, sharedproxy.MESSAGES[want]), exc)
            self.assertNotIn('abm_', raw.decode())
            # R15247: a read (the board connection's view) is told the same way
            with self.assertRaises(ConnError) as got:
                HostConn(self.jdir, opener=opener_raising(make())).view('state')
            res = got.exception.reply()
            self.assertEqual((got.exception.http, res['reason'], res['error']), (502, want, sharedproxy.MESSAGES[want]))
            self.assertNotIn('abm_', json.dumps(res))
        # the host console's own 503 ({"error": ...}) is passed on as is
        own = urllib.error.HTTPError('u', 503, 'x', {}, io.BytesIO(b'{"error": "busy"}'))
        c, raw, _ = sharedproxy.forward(self.jdir, 'POST', '/api/submit', '', {}, opener=opener_raising(own))
        self.assertEqual((c, json.loads(raw)), (503, {'error': 'busy'}))
        # R15247: on a read, the host's 503 = its board service is down (R14997's reason), the host's words kept
        own = urllib.error.HTTPError('u', 503, 'x', {}, io.BytesIO(b'{"error": "busy"}'))
        with self.assertRaises(ConnError) as got:
            HostConn(self.jdir, opener=opener_raising(own)).view('state')
        self.assertEqual(got.exception.reply(), {'error': sharedproxy.MESSAGES['service_off'], 'reason': 'service_off',
                                                 'detail': 'busy'})

    def test_rejected_and_bad_code(self):
        code = self.code()
        c, res = self.joining(op='apply', code='WRONG234', name='eve', url=self.host)
        self.assertEqual(c, 403)
        self.assertIn('wrong code', res['error'])
        self.assertEqual(self.j.get('/api/state')[1]['joining']['state'], 'none')
        self.assertEqual(self.joining(op='apply', code=code, name='', url=self.host)[0], 400)     # no device name
        self.assertEqual(self.joining(op='apply', code=code, name='eve', url=self.host)[0], 200)
        rid = self.c.get('/api/cooperate')[1]['pending'][0]['id']
        self.c.post('/api/cooperate', {'op': 'reject', 'id': rid})
        res = self.joining(op='check')[1]['joining']
        self.assertEqual(res['state'], 'rejected')
        self.assertIn('turned the request down', res['error'])
        self.assertEqual(members.coordinator(self.jdir)['mode'], 'local')
        # a refused request may be dismissed and sent again
        self.assertEqual(self.joining(op='apply', code=code, name='eve', url=self.host)[0], 200)

    def test_host_offline_and_guards(self):
        c, res = self.joining(op='apply', code='ABCD2345', name='bob', url='http://127.0.0.1:9')
        self.assertEqual(c, 502)
        self.assertIn('cannot reach', res['error'])
        self.assertEqual(self.joining(op='apply', code='ABCD2345', name='bob', url='http://host.example')[0], 400)
        # remote callers may not use the applicant's endpoint, even with a member token
        tok = members.add(self.jdir, 'alice')
        for h, want in ((FWD, 401), (dict(FWD, Authorization='Bearer ' + tok), 403)):
            self.assertIn(self.j.post('/api/joining', {'op': 'check'}, headers=h)[0], (401, 403))
        # a host that goes offline while pending: the request stays pending, with the error to show
        members._save_joining(self.jdir, {'url': 'http://127.0.0.1:9', 'name': 'bob', 'credential': 'x' * 24,
                                          'state': 'pending'})
        res = self.joining(op='check')[1]['joining']
        self.assertEqual(res['state'], 'pending')
        self.assertIn('cannot reach', res['error'])


if __name__ == '__main__':
    unittest.main()
