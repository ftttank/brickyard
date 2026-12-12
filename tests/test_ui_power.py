"""Local web console (brickyard.ui): the family power buttons and the Playbooks / Reflect pane. Split out of
test_ui.py (R3058) so parallel branches touch fewer shared lines; the fixtures (ServerBase, make_family) stay there.

Run: python -m pytest tests/test_ui_power.py   (from the repo root)
"""
import os
import sys
import tempfile
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(os.path.dirname(HERE), 'src'))

from test_ui import SPEC, ServerBase  # noqa: E402

from brickyard.board import Board  # noqa: E402
from brickyard.daemon import power, watchdog  # noqa: E402


class PowerTest(ServerBase):
    """R2267/R2286 (plan A): the family power buttons — pause / terminate / start — wired to the backend."""

    def power(self, family=None):
        q = ('?family=' + family) if family else ''
        return self.c.get('/api/state' + q)[1]['power']

    def desired(self):
        with open(os.path.join(self.fdir, 'task_plan.md'), encoding='utf-8') as fh:
            return fh.read()

    def test_state_never_ticked_then_running(self):
        p = self.power()                              # a fresh family: no tick, no daemon record
        self.assertEqual(p['state'], 'never_ticked')
        self.assertEqual((p['can_pause'], p['can_terminate'], p['can_start']), (False, False, True))
        self.assertEqual(p['start_label'], 'Start')
        self.start_scripts()                          # a daemon tick sets last_tick
        p = self.power()
        self.assertEqual(p['state'], 'running')
        self.assertEqual((p['can_pause'], p['can_terminate'], p['can_start']), (True, True, False))

    def test_all_paused_but_never_ticked_reads_never_ticked(self):
        # R4687: a family the + button made has every Desired paused and no daemon yet -> hollow "Not started",
        # not the yellow paused dot
        code, res, _ = self.c.post('/api/pause', {})
        self.assertEqual(code, 200)
        self.assertRegex(self.desired(), r'\|\s*scripts\s*\|[^\n]*\|\s*paused\s*\|')
        p = self.power()
        self.assertEqual(p['state'], 'never_ticked')
        self.assertEqual((p['can_pause'], p['can_terminate'], p['can_start']), (False, False, True))
        self.assertEqual(p['start_label'], 'Start')

    def test_pause_sets_every_desired_and_shows_resume(self):
        self.start_scripts()
        code, res, _ = self.c.post('/api/pause', {})
        self.assertEqual(code, 200)
        self.assertTrue(res['ok'])
        text = self.desired()
        for wl in ('scripts', 'female'):   # the two that were running are now paused
            self.assertRegex(text, rf'\|\s*{wl}\s*\|[^\n]*\|\s*paused\s*\|')
        p = self.power()                   # every non-human workload paused -> the family reads as paused
        self.assertEqual(p['state'], 'paused')
        self.assertEqual((p['can_pause'], p['can_terminate'], p['can_start']), (False, True, True))
        self.assertEqual(p['start_label'], 'Resume')

    def test_terminate_writes_marker_and_disables_all_but_start(self):
        self.assertFalse(power.is_shutdown(self.fdir))
        removed = []
        with mock.patch.object(watchdog, 'remove_task', lambda fdir: (removed.append(fdir), (True, 'removed'))[1]):
            code, res, _ = self.c.post('/api/terminate', {})
        self.assertEqual(code, 200)
        self.assertEqual(len(removed), 1)                          # R36: Terminate also removes the watchdog task
        self.assertTrue(power.is_shutdown(self.fdir))              # _runtime/shutdown.json written
        self.assertTrue(os.path.isfile(power.marker_path(self.fdir)))
        p = self.power()
        self.assertEqual(p['state'], 'terminated')
        self.assertEqual((p['can_pause'], p['can_terminate'], p['can_start']), (False, False, True))
        self.assertEqual(p['start_label'], 'Start')

    def test_start_removes_marker(self):
        with mock.patch.object(watchdog, 'remove_task', lambda fdir: (True, 'removed')):
            self.c.post('/api/terminate', {})
        self.assertTrue(power.is_shutdown(self.fdir))
        seen = {}

        def fake_ensure(fdir, first_argv=None, console_argv=None, with_console=True):   # no real daemon spawn
            seen['first_argv'] = first_argv
            return [{'proc': 'daemon', 'action': 'start', 'ok': True, 'message': 'daemon started: pid 7 (fake)'}]
        tasks = []
        with mock.patch.object(watchdog, 'ensure', fake_ensure), \
                mock.patch.object(watchdog, 'ensure_task', lambda fdir: (tasks.append(fdir), (True, 'ok'))[1]):
            code, res, _ = self.c.post('/api/start', {})
        self.assertEqual(code, 200)
        self.assertEqual(len(tasks), 1)                           # R10: Start also ensures the watchdog task
        self.assertFalse(power.is_shutdown(self.fdir))            # marker gone
        self.assertNotEqual(self.power()['state'], 'terminated')

    def test_start_passes_canonical_run_argv(self):
        # R2701: the console's Start always hands ensure a launch argv, so a never-ticked family (no daemon.json)
        # actually spawns instead of failing with 'no _runtime/daemon.json to start it from'.
        seen = {}

        def fake_ensure(fdir, first_argv=None, console_argv=None, with_console=True):
            seen['first_argv'] = first_argv
            return [{'proc': 'daemon', 'action': 'start', 'ok': True, 'message': 'daemon started: pid 7 (fake)'}]
        with mock.patch.object(watchdog, 'ensure', fake_ensure), \
                mock.patch.object(watchdog, 'ensure_task', lambda fdir: (True, 'ok')):
            code, res, _ = self.c.post('/api/start', {})
        self.assertEqual(code, 200)
        argv = seen['first_argv']
        self.assertEqual(argv[:3], [sys.executable, '-m', 'brickyard.daemon'])
        self.assertIn(os.path.abspath(self.fdir), argv)
        self.assertEqual(argv[-1], 'run')

    def test_start_with_resume_false_leaves_paused_workloads(self):   # a client that needs only the daemon up
        self.start_scripts()                          # ticked once: all paused then reads as paused (R4687)
        self.c.post('/api/pause', {})
        before = self.power()['state']
        fake = [{'proc': 'daemon', 'action': 'start', 'ok': True, 'message': 'daemon started: pid 7 (fake)'}]
        with mock.patch.object(watchdog, 'ensure', lambda fdir, **kw: fake), \
                mock.patch.object(watchdog, 'ensure_task', lambda fdir: (True, 'ok')):
            code, res, _ = self.c.post('/api/start', {'resume': False})
            self.assertEqual(code, 200)
            self.assertEqual((res['started'], res['resumed']), (True, False))
            self.assertEqual(self.power()['state'], before)            # still paused
            code, res, _ = self.c.post('/api/start', {})
            self.assertTrue(res['resumed'])
        self.assertEqual(before, 'paused')

    def test_power_post_needs_ui_header(self):
        for path in ('/api/pause', '/api/terminate', '/api/start'):
            self.assertEqual(self.c.post(path, {}, headers={'X-AB-UI': None})[0], 403, path)
        self.assertFalse(power.is_shutdown(self.fdir))

    def test_daemon_card_summary_line(self):
        # R11444: the shutdown sentence is in the Daemon card's summary line, not in the title row with the power
        # buttons (it squeezed the title to one letter a line); the title never wraps; the internal numbers are gone.
        js = self.c.get('/app.js')[1]
        power = js[js.index('function renderPower('):js.index('function render(force)')]
        self.assertNotIn('overview.shutdown', power)
        self.assertNotIn('class="shutdown', power)
        summ = js[js.index('function daemonSummary('):js.index('function daemonNow(')]
        for bit in ('o.shutdown', 'no merge running', ' · next ${', 'a train takes about', 'card(s) waiting'):
            self.assertIn(bit, summ)
        # R11462: the next round once (summary only, brief form), no instance count (the workload rows list them)
        for gone in ('instance(s) running', 'no instance running', 'next: '):
            self.assertNotIn(gone, summ)
        self.assertNotIn('merge round: ', js)
        self.assertNotIn('merge_round', js)
        sess = js[js.index('function renderSessions('):]
        sess = sess[:sess.index('daemonExtras(st) +')]
        self.assertIn('<span class="title nowrap">Daemon</span>', sess)
        self.assertIn('daemonSummary(st)', sess)
        for gone in ('interval <b>', 'run loop <b>', 'turns in flight', 'cap <b>', 'idle until'):
            self.assertNotIn(gone, js)
        self.assertIn('(starts sooner on a new card)', js)
        css = self.c.get('/app.css')[1]
        self.assertIn('.daemon-sum .shutdown.safe', css)
        self.assertIn('.card .title.nowrap', css)

    def test_power_buttons_render_as_icons_with_labels(self):
        # R2345/R2359: the three power controls are compact inline-SVG icons (pause / stop / play),
        # not text/unicode buttons; still carry the data-* hooks, still toggle enabled/disabled,
        # and keep aria-label text.
        js = self.c.get('/app.js')[1]
        for ch in ('‖', '●', '▶'):                      # R2359: no unicode-character icons any more
            self.assertNotIn(ch, js)
        self.assertIn('<svg class="pi"', js)            # proper inline SVG icons
        self.assertNotIn('>Pause</button>', js)         # no longer a text label
        self.assertNotIn('class="ghost small" data-pause', js)
        for hook in ('data-pause="1"', 'data-terminate="1"', 'data-start="1"'):
            self.assertIn(hook, js)
        self.assertIn('aria-label="Pause"', js)
        self.assertIn('aria-label="Terminate"', js)
        self.assertIn('${dis(p.can_pause)}', js)        # still disabled per state
        self.assertIn('class="power-btn"', js)
        # R2359: the #power container moved from the header to the Daemon card's title row,
        # so renderSessions (not index.html) emits it.
        html = self.c.get('/')[1]
        self.assertNotIn('id="power"', html)
        self.assertIn('class="head"><span class="title">Daemon</span>', js)
        self.assertIn('<span id="power" class="power"', js)

    def test_console_static_files_are_english_only(self):
        # R435: the console chrome is English only. R9109-4: no exception left (the KN_LINE regex, which hid an
        # old result's "知识：" receipt line, went with the page's result parsing; legacy_fields reads it now).
        import re
        cjk = re.compile('[぀-ヿ㐀-鿿＀-￯]')
        for name in ('/app.js', '/index.html', '/app.css'):
            text = self.c.get(name)[1]
            bad = [ln.strip()[:80] for ln in text.splitlines() if cjk.search(ln)]
            self.assertEqual(bad, [], name)

    def test_help_button_and_bilingual_help(self):
        # R14157: a ? button in the header opens a dialog whose text is help.html, the one static file with
        # Chinese (the user's call in R14153): the three controls that matter, in Chinese and in English
        html, js = self.c.get('/')[1], self.c.get('/app.js')[1]
        self.assertIn('id="btn-help"', html)
        self.assertIn('id="help-dlg"', html)
        self.assertIn("fetch('/help.html'", js)
        code, text = self.c.get('/help.html')[:2]
        self.assertEqual(code, 200)
        self.assertIn('data-help="zh"', text)
        self.assertIn('data-help="en"', text)
        for word in ('Default', 'Plan', 'Allow changes', 'Quote', '三档开关', '回答框'):
            self.assertIn(word, text)


class PlaybooksTest(ServerBase):
    """R4844 / R4893: the Playbooks menu and the page of one Playbook; R8245: the Wiki button, drawer and
    /api/wiki (R1690) are gone, so is a Playbook's `page:` file."""

    def test_no_wiki_left(self):
        st = self.c.get('/api/state')[1]
        self.assertNotIn('wiki', st)
        self.assertEqual([m['topic'] for m in st['manual']], ['reflect', 'audit'])  # R13232: audit on by default
        self.assertEqual(self.c.get('/api/wiki')[0], 404)
        self.assertEqual(self.c.post('/api/wiki', {})[0], 404)
        self.assertEqual(self.c.post('/api/manual', {'topic': 'wiki'})[0], 400)
        self.assertEqual(self.items(), {})

    def test_manual_page_one_for_every_skill(self):
        # R4893: a row of the Playbooks menu opens the skill's page: what it does and the card it posts
        st = self.c.get('/api/state')[1]
        self.assertNotIn('page', st['manual'][0])
        code, r, _ = self.c.get('/api/manual?topic=reflect')
        self.assertEqual((code, r['label']), (200, 'Reflect'))
        self.assertNotIn('text', r)
        self.assertIn('Reflection asked for', r['body'])
        self.assertEqual(r['input'], '')
        self.assertEqual(self.items(), {})                     # opening the page posts nothing
        self.assertEqual(self.c.get('/api/manual?topic=nope')[0], 404)
        self.assertEqual(self.c.get('/api/manual?topic=clarify')[0], 404)   # the Clarify Playbook is gone

    def test_page_has_playbooks_menu_and_drawer(self):
        html = self.c.get('/')[1]
        for el in ('id="manual-menu"', 'id="skill"', 'id="skill-body"', 'id="skill-act"'):
            self.assertIn(el, html)
        self.assertNotIn('id="btn-wiki"', html)
        self.assertNotIn('id="btn-reflect"', html)
        self.assertNotIn('id="manual-bar"', html)      # R4893: no buttons laid out in the header any more
        js = self.c.get('/app.js')[1]
        self.assertIn("api('/api/manual'", js)
        self.assertNotIn('wiki', (html + js).lower())  # R8245

    def test_reflect_posts_one_request_from_user(self):
        """R783: the Reflect button posts one `reflect` request; a second click while it is open posts nothing."""
        self.assertIsNone(self.c.get('/api/state')[1]['reflect']['request'])
        code, res, _ = self.c.post('/api/reflect', {})
        self.assertEqual(code, 200)
        it = self.items()[res['id']]
        self.assertEqual((it['type'], it['to'], it['from'], it['state']), ('manual:reflect', 'scripts', 'user', 'open'))
        self.assertIs(it['modify'], True)       # R3556: the click authorizes it (`ab plan reflect` states none)
        self.assertIn('--on after:<q1>', it['body'])
        self.assertNotIn('--on user', it['body'])       # R14066-1: wait on the question cards, not bare user
        # R2472: no principles (no [user] principles, no `## Principles`): every candidate is a Just-in-time skill
        for s in ('`[user]` principles', 'principles = [...]', 'START+GLOBAL', 'START+FAMILY', '## Principles'):
            self.assertNotIn(s, it['body'])
        fam = os.path.basename(self.fdir.rstrip('\\/'))
        # R3438: approved candidates go to this family's own workload, not to a family named in the code
        for s in ('Just-in-time skill', f'--to {fam} --parent', 'actionrules/<kind>/<topic>/RULE.md',
                  'actionrules/*/*/RULE.md', 'principle skill', '"delete"'):
            self.assertIn(s, it['body'])
        self.assertNotIn('--to brickyard', it['body'])
        # R2342: every existing skill's stale_if is listed to check against knowledge/; R6889: the card's order
        # is delete, merge, add (the stale check first, new skills last)
        steps = [it['body'].index(s) for s in ('Step 1, delete.', 'Step 2, merge.', 'Step 3, add,')]
        self.assertEqual(steps, sorted(steps))
        self.assertEqual(it['title'], 'Reflect: review the records, propose what to delete, merge, then add '
                                      '(needs your approval)')
        from brickyard import actionrules
        self.assertIn('- commit: ' + actionrules.RULES['commit']['stale_if'], it['body'])
        # R2937: every candidate names its scope; this family's own architecture / scripting signals become
        # family-scoped skills with evidence seen twice or more; R3438: those live in this plan folder's skills/
        mine = os.path.join(os.path.abspath(self.fdir), 'skills').replace('\\', '/')
        self.assertIn(f'`{mine}/<kind>/<topic>/RULE.md`', it['body'])
        self.assertIn(f'`{mine}/*/*/RULE.md`', it['body'])
        for s in ('names its scope', 'never in the brickyard repo', 'architecture signals',
                  'mechanically the same every time', 'commit hashes', 'fewer than two times'):
            self.assertIn(s, it['body'])
        self.assertNotIn('families:', it['body'])
        # R2488 -> R2937 -> R3081: a family's own Reflect direction (the brickyard family's whole-mechanism review)
        # is a skill with `trigger: ab-reflect card`; R3438: in that family's folder, so only it gets the text
        from brickyard.plan import manual_body
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        ab_dir = os.path.join(tmp.name, 'plans', 'brickyard')
        os.makedirs(os.path.join(ab_dir, 'skills', 'reflect-mechanisms'))
        with open(os.path.join(ab_dir, 'skills', 'reflect-mechanisms', 'RULE.md'), 'w', encoding='utf-8') as fh:
            fh.write('---\norder: 80\nbrief: b\nstale_if: the mechanisms stop\nwhen: w\ntrigger:\n'
                     '  - ab-reflect card\n---\nAlso in step 1, whole mechanisms:\nsay "no mechanism to remove".\n')
        ab_body = manual_body(ab_dir, 'reflect')
        self.assertIn('Also in step 1, whole mechanisms: say "no mechanism to remove".\n\n'    # R6889: part of
                      'Step 2, merge.', ab_body)                                             # the delete step
        self.assertIn('- reflect-mechanisms: the mechanisms stop', ab_body)
        self.assertIn('--to brickyard --parent', ab_body)
        other = manual_body(os.path.join(tmp.name, 'plans', 'brickyard-other'), 'reflect')
        # ... and a skill that is for another family only is not in this family's `stale_if:` list either
        self.assertNotIn('mechanism', other)
        self.assertNotIn('- reflect-mechanisms: ', other)
        self.assertIn('--to brickyard-other --parent', other)
        code, res2, _ = self.c.post('/api/reflect', {})
        self.assertEqual((code, res2['id'], len(self.items())), (200, res['id'], 1))
        self.assertEqual(self.c.get('/api/state')[1]['reflect']['request'], {'id': res['id'], 'state': 'open'})
        self.assertIn('id="manual-menu"', self.c.get('/')[1])

    def test_reflect_command_states_no_modify(self):
        """R3556: `ab plan reflect` (an instance can run it) states no `modify` of its own. R8894: the board then
        writes True, what no value always meant (board_base.may_modify), so the card carries the field."""
        from brickyard.plan import post_manual
        code, _, rid = post_manual(self.fdir, 'reflect')
        self.assertEqual(code, 0)
        self.assertIs(self.items()[rid].get('modify'), True)

    def test_no_acceptance_row_or_button(self):
        """R2449: acceptance.md and its discussion button are gone (nothing read the file, the button was never used)."""
        s = self.c.get('/api/settings')[1]
        self.assertNotIn('acceptance.md', [e['label'] for e in s['entries']])
        self.assertNotIn('acceptance', s)
        self.assertEqual(self.c.post('/api/acceptance', {})[0], 404)
        self.assertNotIn('/api/acceptance', self.c.get('/app.js')[1])

    def test_notice_in_thread_has_no_state_badge(self):
        js = self.c.get('/app.js')[1]
        self.assertIn("x.item_kind === 'notice' ? '' : ' ' + badge(x.state)", js)   # R2053: FYI, never closes

    def test_daemon_notice_in_thread_is_folded(self):
        js = self.c.get('/app.js')[1]   # R1389: only the head line shows; data-k keeps an opened one open
        # R1438: a daemon request ([merge] conflict) folds too; R1955: so does any item an instance posted, unless to you
        # R2002: a daemon notice to you (auto-restart, merged) folds too: R1955's condition alone had unfolded it
        self.assertIn("if ((x.by === 'daemon' || x.to !== 'user') && body) {", js)
        self.assertIn('<details class="msg agent ntc"${mid}${fold(`ntc-${t.id}-${x.id}`)}>', js)   # R8918
        self.assertIn('details.msg.ntc > summary', self.c.get('/app.css')[1])

    def test_sessions_titles_inside_cards(self):
        js = self.c.get('/app.js')[1]   # R2140: activity inside the daemon card; Queue / Cost & health are card titles
        # R3441: the daemon activity log and per-session "last daemon actions" are gone from the column
        self.assertNotIn('daemon-activity', js)
        self.assertNotIn('<h3>Daemon activity', js)
        self.assertNotIn('last daemon actions', js)
        # R2612: no Queue card; its counts sit in the Workload line, ready cards are Monitors rows
        self.assertNotIn('<span class="title">Queue</span>', js)
        self.assertNotIn('ready_items', js)             # R2665: views.monitors builds the ready rows
        self.assertIn('m.qline ? queueLine(m.qline)', js)
        self.assertIn("oneWl ? famSpans : null", js)
        # R2681: sessions line and cards line apart; kind · executor only when not the default long · ai
        self.assertIn("order = ['open', 'working', 'waiting', 'done', 'cancelled']", js)
        self.assertIn("!(w.kind === 'long' && w.executor === 'ai')", js)
        self.assertNotIn("${esc(w.kind || '?')} · ${esc(w.executor || '?')}", js)
        self.assertIn('<span class="title">Cost &amp; health</span>', js)
        self.assertNotIn('<h3>Queue</h3>', js)
        self.assertNotIn('<h3>Cost &amp; health</h3>', js)
