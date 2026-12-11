"""Local web console (brickyard.ui): the ⚙ settings drawer (files, policy panel, adapter / accounts, worktrees).
Split out of test_ui.py (R3058) so parallel branches touch fewer shared lines; the fixtures stay there.

Run: python -m pytest tests/test_ui_settings.py   (from the repo root)
"""
import json
import os
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(os.path.dirname(HERE), 'src'))

from test_ui import SPEC, UP, ServerBase  # noqa: E402

from brickyard.daemon.registry import Registry  # noqa: E402
from brickyard.ui import views  # noqa: E402
from polfile import read_policy  # noqa: E402


class SettingsTest(ServerBase):
    """R2766: the ⚙ settings drawer — a read-only roster of the files that control this board, each openable
    in the OS file explorer (reveal), with an allow-list so the client can't open an arbitrary path."""

    def test_goal_shown_and_saved(self):
        """R1891: GET /api/settings carries the Goal line; POST /api/goal replaces it (one line), refuses empty."""
        p = os.path.join(self.fdir, 'task_plan.md')
        with open(p, 'w', encoding='utf-8') as fh:
            fh.write('# fam\n## Goal\n<!-- one line -->\nOld goal.\n\n' + SPEC.split('\n', 1)[1])
        code, s, _ = self.c.get('/api/settings')
        self.assertEqual((code, s['goal']), (200, 'Old goal.'))
        # R13724: the Goal box sits on the Memory section's task_plan.md row
        self.assertEqual(next(m for m in s['memory'] if m['kind'] == 'plan').get('edit'), 'goal')
        code, r, _ = self.c.post('/api/goal', {'goal': 'New\n  goal.'})
        self.assertEqual((code, r['goal'], r['commit']), (200, 'New goal.', None))   # not a git repo here
        with open(p, encoding='utf-8') as fh:
            text = fh.read()
        self.assertIn('## Goal\n<!-- one line -->\nNew goal.\n\n## Workloads', text)
        it = self.items()[r['id']]
        self.assertEqual((it['from'], it['state']), ('user', 'done'))
        code, err, _ = self.c.post('/api/goal', {'goal': '  '})
        self.assertEqual(code, 400)
        with open(p, encoding='utf-8') as fh:
            self.assertEqual(fh.read(), text)

    def test_memory_add_edit_delete_every_kind(self):
        """R13384 (R13306-2): the drawer's Memory section lists every memory kind; POST /api/memory adds, edits and
        deletes through one path: the file's reader check refuses a bad save (file untouched), a stale base is 409,
        a delete needs a reason, a name cannot leave the kind's folder, and each change is a done item from the
        user and a commit citing it in the repository that holds the file."""
        import subprocess
        kinds = [m['kind'] for m in self.c.get('/api/settings')[1]['memory']]
        self.assertEqual(kinds, ['knowledge', 'skills', 'plan', 'guardrails', 'approval'])
        hd = os.path.join(self.fdir, '.brickyard')
        os.makedirs(os.path.join(hd, 'knowledge'))
        subprocess.run(['git', 'init', '-q', hd], check=True)
        entry = '---\ntitle: A finding\nanchor: brickyard:src/x.py\nevidence: R1\n---\nWhat holds.\n'
        post = lambda **b: self.c.post('/api/memory', b)    # noqa: E731
        # add (no file yet: base ''), then the reader check refuses a bad edit and leaves the file as it was
        code, r, _ = post(op='save', kind='knowledge', name='finding', text=entry, base='')
        self.assertEqual((code, r['changed']), (200, True), r)
        p = os.path.join(hd, 'knowledge', 'finding.md')
        it = self.items()[r['id']]
        self.assertEqual((it['from'], it['state']), ('user', 'done'))
        log = subprocess.run(['git', '-C', hd, 'log', '-1', '--format=%s'], capture_output=True, text=True).stdout
        self.assertTrue(log.startswith(f'{r["id"]}: console: user added knowledge/finding.md'), log)
        self.assertIn('finding', next(m for m in r['memory'] if m['kind'] == 'knowledge')['entries'])
        got = self.c.get('/api/memory?kind=knowledge&name=finding')[1]
        self.assertEqual((got['text'], got['base']), (entry, r['base']))
        self.assertEqual(post(op='save', kind='knowledge', name='finding', text=entry.replace('evidence: R1\n', ''),
                              base=r['base'])[0], 400)
        with open(p, encoding='utf-8') as fh:
            self.assertEqual(fh.read(), entry)
        # edit over a stale base -> 409; over the right one -> saved
        self.assertEqual(post(op='save', kind='knowledge', name='finding', text=entry + 'x\n', base='0')[0], 409)
        code, r2, _ = post(op='save', kind='knowledge', name='finding', text=entry + 'More.\n', base=r['base'])
        self.assertEqual((code, r2['changed']), (200, True))
        # a name may not leave the folder; a delete needs a reason; then it is gone and committed
        self.assertEqual(post(op='save', kind='knowledge', name='../escape', text=entry, base='')[0], 400)
        self.assertEqual(post(op='delete', kind='knowledge', name='finding', base=r2['base'])[0], 400)
        code, r3, _ = post(op='delete', kind='knowledge', name='finding', base=r2['base'], reason='superseded')
        self.assertEqual(code, 200)
        self.assertFalse(os.path.exists(p))
        self.assertIn('Why: superseded', self.items()[r3['id']]['body'])
        # a one-file kind: approval.json is created, checked by its reader, deleted
        self.assertEqual(post(op='save', kind='approval', text='{"require_approval": "x"}', base='')[0], 400)
        code, ra, _ = post(op='save', kind='approval', text='{"require_approval": ["install"]}\n', base='')
        self.assertEqual(code, 200)
        self.assertTrue(os.path.isfile(os.path.join(hd, 'approval.json')))
        self.assertEqual(post(op='delete', kind='approval', base=ra['base'], reason='not needed')[0], 200)
        # task_plan.md cannot be deleted; a skill with a bad front matter is refused
        plan = self.c.get('/api/memory?kind=plan')[1]
        self.assertEqual(post(op='delete', kind='plan', base=plan['base'], reason='x')[0], 400)
        self.assertEqual(post(op='save', kind='skills', name='jit/mine', text='no front matter\n', base='')[0], 400)
        self.assertFalse(os.path.exists(os.path.join(hd, 'skills', 'jit', 'mine')))

    def test_userprefs_shown_and_saved(self):
        """R2458/R13679: the User preferences row carries the [user] values as a form; POST /api/userprefs sets
        only language/explain_in/style (other lines kept), refuses ask_user_for / other keys / wrong types / a
        file changed since it was loaded, and records each save as a done item from the user."""
        cfg = os.path.join(self.tmp.name, 'user.toml')
        orig = '# mine\n[user]\nlanguage = "item"\nask_user_for = ["scope"]\nstyle = "a"\n'
        with open(cfg, 'w', encoding='utf-8', newline='') as fh:
            fh.write(orig)
        old = os.environ.get('AB_USER_CONFIG')
        os.environ['AB_USER_CONFIG'] = cfg
        try:
            s = self.c.get('/api/settings')[1]
            self.assertEqual(next(e for e in s['entries'] if e['label'] == UP).get('edit'), 'userprefs')
            up = s['userprefs']
            self.assertEqual((up['values'], up['ask_user_for']),
                             ({'language': 'item', 'explain_in': 'result', 'style': 'a'}, ['scope']))
            base = up['base']
            for bad in ({'ask_user_for': 'money'},                          # guard key: by hand only
                        {'instance_cmd': 'calc'},                           # runs a command: by hand only
                        {'style': ['a']},                                   # wrong type
                        {'explain_in': 'elsewhere'},                        # not a choice
                        'style'):                                           # not an object
                self.assertEqual(self.c.post('/api/userprefs', {'values': bad, 'base': base})[0], 400, bad)
            with open(cfg, encoding='utf-8') as fh:
                self.assertEqual(fh.read(), orig)
            same = {'language': 'item', 'explain_in': 'result', 'style': 'a'}
            self.assertFalse(self.c.post('/api/userprefs', {'values': same, 'base': base})[1]['changed'])
            code, r, _ = self.c.post('/api/userprefs', {'values': dict(same, language='zh', style='b'),
                                                        'base': base})
            self.assertEqual((code, r['changed'], r['keys']), (200, True, ['language', 'style']))
            with open(cfg, encoding='utf-8') as fh:
                self.assertEqual(fh.read(), orig.replace('"a"', '"b"').replace('"item"', '"zh"'))
            it = self.items()[r['id']]
            self.assertEqual((it['from'], it['state']), ('user', 'done'))
            # stale base (the file changed since the form was loaded) -> 409, nothing written
            self.assertEqual(self.c.post('/api/userprefs', {'values': same, 'base': base})[0], 409)
            self.assertEqual(r['form']['values']['language'], 'zh')
        finally:
            if old is None:
                os.environ.pop('AB_USER_CONFIG', None)
            else:
                os.environ['AB_USER_CONFIG'] = old

    def test_settings_lists_the_governing_files(self):
        code, s, _ = self.c.get('/api/settings')
        self.assertEqual(code, 200)
        by_path = {e['label']: e for e in s['entries']}
        # R13724: this plan's files are only the Memory section's rows (path, exists, is_dir for Open folder)
        mem = {m['kind']: m for m in s['memory']}
        self.assertEqual(mem['plan']['path'], os.path.join(self.fdir, 'task_plan.md').replace('\\', '/'))
        self.assertTrue(mem['plan']['exists'])
        self.assertEqual((mem['plan']['is_dir'], mem['knowledge']['is_dir']), (False, True))
        self.assertNotIn('task_plan.md', by_path)
        # R1398: no policy.json rows (make_family wrote the family one): the Policy panel covers both files
        self.assertFalse([k for k in by_path if k.startswith('policy.json')])
        self.assertNotIn('_board/', by_path)     # R870: queue data, not a document the user can check
        self.assertIn(UP, by_path)
        # R827: widest scope first (machine -> worker -> this plan); no entry nobody reads
        groups = list(dict.fromkeys(e['group'] for e in s['entries']))
        self.assertEqual(groups, ['Settings', 'All plans on this machine', 'Worker (current adapter)'])
        self.assertEqual(by_path[UP]['group'], 'Settings')     # R13678: preferences are not skills
        self.assertNotIn('daemon/briefs.py', by_path)
        # R13306-1/R13724: the two family config files are Memory rows, existing or not; reveal opens one once
        # it exists (the Memory rows are on reveal's allow-list)
        hd = os.path.join(self.fdir, '.brickyard')
        os.makedirs(hd, exist_ok=True)
        for n in ('guardrails.json', 'approval.json'):
            with open(os.path.join(hd, n), 'w', encoding='utf-8') as fh:
                fh.write('{}')
        mem = {m['kind']: m for m in self.c.get('/api/settings')[1]['memory']}
        import brickyard.ui.actions as A
        opened, orig = [], A._open_in_explorer
        A._open_in_explorer = lambda p: opened.append(p)
        try:
            for k, n in (('guardrails', 'guardrails.json'), ('approval', 'approval.json')):
                self.assertEqual(os.path.normcase(mem[k]['path']), os.path.normcase(os.path.join(hd, n).replace('\\', '/')))
                self.assertTrue(mem[k]['exists'])
                self.assertEqual(self.c.post('/api/reveal', {'path': mem[k]['path']})[0], 200)
        finally:
            A._open_in_explorer = orig
        self.assertEqual(len(opened), 2)

    def test_settings_lists_the_skills_source_folder(self):
        """R870: the rules given at the moment of an action are not in the brief; R2472: the roster lists their
        source folder (one <name>/RULE.md per skill, opened like knowledge/), no generated page, and reveal may
        open it. R1253: neither the adapter folder nor the latest start brief (generated per item) is a row."""
        from brickyard import actionrules
        bdir = os.path.join(self.fdir, '_runtime', 'briefs')
        os.makedirs(bdir, exist_ok=True)
        open(os.path.join(bdir, 'w-1.md'), 'w').close()
        entries = self.c.get('/api/settings')[1]['entries']
        labels = [e['label'] for e in entries]
        i = labels.index('Just-in-time skills')
        self.assertNotIn('Latest headless brief', labels)
        self.assertFalse([x for x in labels if 'adapter folder' in x])
        e = entries[i]
        self.assertEqual(e['group'], 'All plans on this machine')
        self.assertEqual([x['group'] for x in entries], sorted(
            (x['group'] for x in entries),
            key=['Settings', 'All plans on this machine', 'Worker (current adapter)'].index))
        src = os.path.join(os.path.dirname(os.path.abspath(actionrules.__file__)), 'jit')
        self.assertEqual(os.path.normcase(e['path']), os.path.normcase(src))
        self.assertTrue(e['exists'] and e['is_dir'])
        # R4844: one row per kind, each opening its folder
        self.assertEqual(labels[i:i + 3], ['Just-in-time skills', 'Principles', 'Playbooks'])   # R4979
        self.assertTrue(os.path.isfile(os.path.join(entries[i + 2]['path'], 'reflect', 'RULE.md')))
        self.assertTrue(os.path.isfile(os.path.join(e['path'], 'plan', 'RULE.md')))
        self.assertNotIn('Read-only page', e['what'])
        import brickyard.ui.actions as A
        opened, orig = [], A._open_in_explorer
        A._open_in_explorer = lambda p: opened.append(p)
        try:
            self.assertEqual(self.c.post('/api/reveal', {'path': e['path']})[0], 200)
        finally:
            A._open_in_explorer = orig
        self.assertEqual(len(opened), 1)

    def test_settings_user_config_ignores_ab_config(self):
        """R827: the user-preferences config.toml is userprefs.path(), never the adapter's $AB_CONFIG."""
        user_cfg = os.path.join(self.tmp.name, 'user.toml')
        shim = os.path.join(self.tmp.name, 'shim.toml')
        open(shim, 'w').close()
        old = {k: os.environ.get(k) for k in ('AB_USER_CONFIG', 'AB_CONFIG')}
        os.environ['AB_USER_CONFIG'], os.environ['AB_CONFIG'] = user_cfg, shim
        try:
            by = {e['label']: e for e in self.c.get('/api/settings')[1]['entries']}
            self.assertEqual(by[UP]['path'], user_cfg.replace('\\', '/'))
            self.assertEqual(by[UP]['group'], 'Settings')
            self.assertEqual(by['config.toml ($AB_CONFIG)']['path'], shim.replace('\\', '/'))
        finally:
            for k, v in old.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v

    def test_reveal_only_opens_allow_listed_paths(self):
        opened = []
        import brickyard.ui.actions as A
        orig = A._open_in_explorer
        A._open_in_explorer = lambda p: opened.append(p)
        try:
            good = os.path.join(self.fdir, 'task_plan.md')
            code, res, _ = self.c.post('/api/reveal', {'path': good})
            self.assertEqual(code, 200)
            self.assertEqual(len(opened), 1)
            self.assertEqual(os.path.normcase(os.path.abspath(opened[0])),
                             os.path.normcase(os.path.abspath(good)))
            code, err, _ = self.c.post('/api/reveal', {'path': self.fdir})   # family dir is not in the roster
            self.assertEqual(code, 404)
            self.assertIn('not one of the settings files', err['error'])
            self.assertEqual(len(opened), 1)                                  # nothing opened
            # R1398: policy.json left the roster, so reveal no longer opens it
            code, err, _ = self.c.post('/api/reveal', {'path': os.path.join(self.fdir, 'policy.json')})
            self.assertEqual(code, 404)
            self.assertEqual(len(opened), 1)
        finally:
            A._open_in_explorer = orig

    def test_reveal_rejects_missing_file(self):
        opened = []
        import brickyard.ui.actions as A
        orig = A._open_in_explorer
        A._open_in_explorer = lambda p: opened.append(p)
        try:
            os.remove(os.path.join(self.fdir, 'task_plan.md'))
            code, err, _ = self.c.post('/api/reveal', {'path': os.path.join(self.fdir, 'task_plan.md')})
            self.assertEqual(code, 404)
            self.assertIn('does not exist', err['error'])
            self.assertEqual(opened, [])
        finally:
            A._open_in_explorer = orig

    def test_page_has_settings_button_and_drawer(self):
        html = self.c.get('/')[1]
        for el in ('id="btn-settings"', 'id="settings"', 'id="settings-body"', 'id="settings-close"'):
            self.assertIn(el, html)
        js = self.c.get('/app.js')[1]
        self.assertIn("api('/api/settings')", js)
        self.assertIn("api('/api/reveal'", js)
        self.assertIn("api('/api/adapter'", js)        # R2861: the worker picker posts the selection

    # R2861: the 连接 agent panel is selectable — lists discovered adapters and writes the chosen one to policy.json.
    def test_settings_lists_selectable_adapters(self):
        s = self.c.get('/api/settings')[1]
        self.assertIn('adapters', s)
        self.assertTrue(s['adapters'])                 # the repo ships at least one adapter.json manifest
        for a in s['adapters']:
            for k in ('folder', 'name', 'adapter', 'options', 'credentials', 'install', 'error', 'selected'):
                self.assertIn(k, a)

    def _valid_adapter(self):
        good = [a for a in self.c.get('/api/settings')[1]['adapters'] if not a['error']]
        self.assertTrue(good, 'expected at least one valid discovered adapter')
        return good[0]

    def test_select_adapter_rewrites_only_runtime(self):
        before = read_policy(self.fdir)
        pick = self._valid_adapter()
        code, res, _ = self.c.post('/api/adapter', {'adapter': pick['folder']})
        self.assertEqual(code, 200)
        self.assertTrue(res['ok'] and res['restart'])
        pol = read_policy(self.fdir)
        self.assertEqual(pol['runtime'], {'adapter': pick['adapter'], 'options': pick['options']})
        for k in ('max_total', 'usd_per_day', 'scale_by_backlog'):   # other keys preserved
            self.assertEqual(pol[k], before[k])
        # and the next read marks it selected
        picked = next(a for a in self.c.get('/api/settings')[1]['adapters'] if a['folder'] == pick['folder'])
        self.assertTrue(picked['selected'])

    def test_select_adapter_option_override(self):
        pick = self._valid_adapter()
        code, _, _ = self.c.post('/api/adapter', {'adapter': pick['folder'], 'options': {'ab_test_knob': 7}})
        self.assertEqual(code, 200)
        pol = read_policy(self.fdir)
        self.assertEqual(pol['runtime']['options'].get('ab_test_knob'), 7)

    def test_select_adapter_writes_the_policy_file_never_a_family_file(self):
        """R752, R4805=A: the pick goes to the policy file's families.<name>.runtime; no <family>/policy.json."""
        from brickyard.daemon.policy import global_policy_path
        pick = self._valid_adapter()
        code, res, _ = self.c.post('/api/adapter', {'adapter': pick['folder']})
        self.assertEqual(code, 200, res)
        self.assertEqual(res['policy_path'], global_policy_path().replace('\\', '/'))
        self.assertEqual(read_policy(self.fdir)['runtime'], {'adapter': pick['adapter'], 'options': pick['options']})
        self.assertFalse(os.path.exists(os.path.join(self.fdir, 'policy.json')))

    def test_select_unknown_adapter_is_404(self):
        code, err, _ = self.c.post('/api/adapter', {'adapter': 'no-such-adapter-zzz'})
        self.assertEqual(code, 404)
        self.assertIn('no adapter', err['error'])

    # R478: the account picker — stored accounts by name, the selected one, and the plan figures follow it.
    def test_worktrees_setting(self):
        """R730: the settings drawer's Worktrees entry writes families.<family>.worktrees in the global policy."""
        self.assertIn("api('/api/worktrees'", self.c.get('/app.js')[1])
        gpath = os.path.join(self.tmp.name, 'global_policy.json')
        repo = os.path.join(self.tmp.name, 'repo')
        os.makedirs(os.path.join(repo, '.git'))
        os.environ['AB_GLOBAL_POLICY'] = gpath
        try:
            s = self.c.get('/api/settings')[1]['worktrees']
            self.assertEqual(s['rows'], [])
            self.assertEqual(s['path'], gpath.replace('\\', '/'))
            code, err, _ = self.c.post('/api/worktrees', {'rows': [{'workload': 'w', 'repo': self.tmp.name + '/nope'}]})
            self.assertEqual(code, 400)
            code, res, _ = self.c.post('/api/worktrees', {'rows': [{'workload': 'w', 'repo': repo, 'base': ''},
                                                                   {'workload': '', 'repo': ''}]})
            self.assertEqual((code, res['restart']), (200, True))
            g = json.load(open(gpath, encoding='utf-8'))
            name = os.path.basename(os.path.normpath(self.fdir))
            self.assertEqual(g['families'][name]['worktrees'],
                             {'w': {'repo': repo.replace('\\', '/'), 'base': 'master'}})
            # R7391: 'w' is no workload of this family (scripts, female, ...): the row gets a warning
            w = self.c.get('/api/settings')[1]['worktrees']
            self.assertEqual(w['stray_keys']['keys'], ['w'])
            self.assertEqual(w['rows'][0]['origin'], '')     # R9095-1: read from git; none -> '' (red on the page)
            self.assertIn('${wtRemoteHtml(r)}', self.c.get('/app.js')[1])
            self.assertIn('scripts', w['stray_keys']['workloads'])
            self.assertIn('${strayKeysWarn(w.stray_keys)}', self.c.get('/app.js')[1])
            # R1398: the global policy file is not a roster row; the Policy panel names it
            s = self.c.get('/api/settings')[1]
            self.assertNotIn('policy.json (global)', [e['label'] for e in s['entries']])
            self.assertEqual(s['policy']['path'], gpath.replace('\\', '/'))
        finally:
            os.environ['AB_GLOBAL_POLICY'] = 'off'

    def test_code_repos_setting(self):
        """R1109: the Repos (read-only) entry writes families.<family>.code_repos ({name: checkout}) in the global
        policy, which kn.repos maps (not AB_REPOS); knowledge anchors naming an unmapped repo are listed."""
        from brickyard import knowledge as kn
        self.assertIn("api('/api/code_repos'", self.c.get('/app.js')[1])
        gpath = os.path.join(self.tmp.name, 'global_policy.json')
        repo = os.path.join(self.tmp.name, 'triage-repo')
        os.makedirs(os.path.join(repo, '.git'))
        kd = os.path.join(self.fdir, 'knowledge')
        os.makedirs(kd, exist_ok=True)
        with open(os.path.join(kd, 'x.md'), 'w', encoding='utf-8') as fh:
            fh.write('---\ntitle: x\nanchor: triage-repo:run.py\nwatch: [other:a/, tool:git, env:x]\n---\nbody\n')
        os.environ['AB_GLOBAL_POLICY'] = gpath
        try:
            s = self.c.get('/api/settings')[1]['code_repos']
            self.assertEqual((s['rows'], s['unmapped']), ([], ['other', 'triage-repo']))
            self.assertEqual(self.c.post('/api/code_repos', {'rows': [{'repo': self.tmp.name + '/nope'}]})[0], 400)
            self.assertEqual(self.c.post('/api/code_repos', {'rows': [{'name': 'env', 'repo': repo}]})[0], 400)
            code, res, _ = self.c.post('/api/code_repos', {'rows': [{'name': '', 'repo': repo}, {'repo': ''}]})
            self.assertEqual((code, res['restart']), (200, False))
            name = os.path.basename(os.path.normpath(self.fdir))
            g = json.load(open(gpath, encoding='utf-8'))
            self.assertEqual(g['families'][name]['code_repos'], {'triage-repo': repo.replace('\\', '/')})
            self.assertEqual(kn.repos(self.fdir), {'triage-repo': os.path.abspath(repo)})
            s = self.c.get('/api/settings')[1]['code_repos']
            self.assertEqual((len(s['rows']), s['unmapped']), (1, ['other']))
            self.c.post('/api/code_repos', {'rows': []})
            self.assertNotIn('code_repos', json.load(open(gpath, encoding='utf-8')).get('families', {}).get(name, {}))
        finally:
            os.environ['AB_GLOBAL_POLICY'] = 'off'

    def test_a_family_policy_file_is_never_read(self):
        """R4738 (R4759=A), R4805 (R4822=A): a `<family>/policy.json` left in the folder is not read at all (Code,
        Reference or any other key, with the policy file on or off), so a row cleared and saved in the drawer
        stays gone and nothing overrides the policy file."""
        from brickyard.daemon.policy import read_policy_raw
        fp = os.path.join(self.fdir, 'policy.json')
        with open(fp, 'w', encoding='utf-8') as fh:
            json.dump({'max_total': 1, 'code_repos': {'old': self.tmp.name + '/old'},
                       'worktrees': {'w': {'repo': self.tmp.name + '/old', 'base': 'main'}}}, fh)
        raw = read_policy_raw(self.fdir)
        self.assertEqual(raw['max_total'], 4)                   # the policy file's families.<name>, not the stray 1
        os.environ['AB_GLOBAL_POLICY'] = 'off'
        self.assertEqual(read_policy_raw(self.fdir), {})        # off: built-in defaults only, still not the stray
        gpath = os.path.join(self.tmp.name, 'global_policy.json')
        repo = os.path.join(self.tmp.name, 'ref')
        os.makedirs(os.path.join(repo, '.git'))
        os.environ['AB_GLOBAL_POLICY'] = gpath
        try:
            raw = read_policy_raw(self.fdir)
            self.assertNotIn('code_repos', raw)
            self.assertNotIn('worktrees', raw)
            s = self.c.get('/api/settings')[1]
            self.assertEqual((s['code_repos']['rows'], s['worktrees']['rows']), ([], []))
            self.assertNotIn('family_file_overrides', s['worktrees'])
            self.assertEqual(self.c.post('/api/code_repos', {'rows': [{'name': 'ref', 'repo': repo}]})[0], 200)
            self.assertEqual(len(self.c.get('/api/settings')[1]['code_repos']['rows']), 1)
            self.assertEqual(self.c.post('/api/code_repos', {'rows': [{'name': 'ref', 'repo': ''}]})[0], 200)
            self.assertEqual(self.c.get('/api/settings')[1]['code_repos']['rows'], [])
        finally:
            os.environ['AB_GLOBAL_POLICY'] = 'off'

    def test_no_data_section_and_same_repo_warning(self):
        """R3905: the Data section is gone (Code blocklist only); the Code section warns when an output place of
        the family (here a workdir) sits inside one of its Code repos."""
        js = self.c.get('/app.js')[1]
        for s in ('/api/data_dirs', 'data-dirs', 'dataDirsHtml'):
            self.assertNotIn(s, js)
        self.assertIn('${sameRepoWarn(w.same_repo)}', js)
        gpath = os.path.join(self.tmp.name, 'global_policy.json')
        name = os.path.basename(os.path.normpath(self.fdir))
        repo = os.path.join(self.tmp.name, 'proj').replace('\\', '/')
        os.makedirs(repo + '/out')
        with open(gpath, 'w', encoding='utf-8') as fh:
            json.dump({'families': {name: {'worktrees': {'w': {'repo': repo}}, 'workdirs': {'w': repo + '/out'}}}},
                      fh)
        os.environ['AB_GLOBAL_POLICY'] = gpath
        try:
            s = self.c.get('/api/settings')[1]
            self.assertNotIn('data_dirs', s)
            self.assertEqual(s['worktrees']['same_repo'], [{'path': repo + '/out', 'repo': repo, 'what': 'workdirs.w'}])
            self.assertEqual(self.c.post('/api/data_dirs', {'rows': []})[0], 404)
        finally:
            os.environ['AB_GLOBAL_POLICY'] = 'off'

    # R1311: the policy panel — rows read from the layers, saved through POST /api/policy after validation.
    def _global_policy(self, content):
        """The test's policy file := `content`, this family's section (ServerBase: max_total 4, usd_per_day 10,
        ...) kept under the section `content` gives it."""
        from brickyard.daemon.policy import global_policy_path
        gpath = global_policy_path()
        name = os.path.basename(os.path.normpath(self.fdir))
        content = json.loads(json.dumps(content))
        fams = content.setdefault('families', {})
        fams[name] = {**self._own_section, **fams.get(name, {})}
        with open(gpath, 'w', encoding='utf-8') as fh:
            json.dump(content, fh)
        return gpath, name

    @property
    def _own_section(self):
        if not hasattr(self, '_own0'):
            self._own0 = read_policy(self.fdir)
        return self._own0

    def _policy_rows(self):
        return {r['key']: r for r in self.c.get('/api/settings')[1]['policy']['rows']}

    def test_policy_panel_covers_every_default_key(self):
        """A new DEFAULT_POLICY key must be given a panel row or be named in PANEL_HIDDEN."""
        from brickyard.daemon import policy as P
        shown = set()
        for key, meta in P.POLICY_PANEL.items():
            top, _, sub = key.partition('.')
            self.assertIn(top, P.DEFAULT_POLICY, key)
            if sub:
                self.assertIn(sub, P.DEFAULT_POLICY[top], key)
            shown.add(top)
            self.assertIn(meta['type'], ('int', 'number', 'bool', 'duration', 'enum', 'text', 'list'), key)
            self.assertIn(meta['applies'], ('tick', 'restart'), key)
        self.assertEqual(shown & set(P.PANEL_HIDDEN), set())
        self.assertEqual(set(P.DEFAULT_POLICY) - shown - set(P.PANEL_HIDDEN), set())
        for top, v in P.DEFAULT_POLICY.items():       # a nested key that is shown is shown whole
            if isinstance(v, dict) and top in shown:
                self.assertEqual({f'{top}.{k}' for k in v}, {k for k in P.POLICY_PANEL if k.startswith(top + '.')})
        # the permission surface stays out of the panel's reach
        self.assertIn('runtime', P.PANEL_HIDDEN)
        self.assertFalse(P.POLICY_PANEL['require_approval']['editable'])
        self.assertEqual({k for k, m in P.POLICY_PANEL.items() if m['applies'] == 'restart'},
                         {'interval', 'poke_poll'})

    def test_policy_panel_is_in_the_drawer(self):
        """R1313: the drawer draws the panel from `policy`, saves through /api/policy with the chosen scope and
        resets a key with {"reset": true}."""
        js = self.c.get('/app.js')[1]
        for s in ("api('/api/policy', { scope: S.policyScope || 'family', changes })", '{ reset: true }',
                  'worktreesHtml(s.worktrees) + codeReposHtml(s.code_repos) + policyHtml(S.policy) + '
                  'memoryHtml(s.memory, s.goal) + groups.map(',
                  '<option value="global"', 'Saved; applies after the daemon restarts',
                  'Saved; applies on the next tick', 'applies after daemon restart',
                  'Stored in <span class="mono">${esc(p.path)}'):
            self.assertIn(s, js)
        self.assertNotIn('family_path', js)       # R4805: no per-family policy file to name

    def test_policy_panel_rows_and_sources(self):
        gpath, name = self._global_policy({
            'max_total': 9, 'merge_cadence': '5m', 'usd_per_day': 5,
            'families': {name_: {'eta_quiet': '7m', 'wake': {'reply': False}, 'worker_one_task': False}
                         for name_ in [os.path.basename(os.path.normpath(self.fdir))]}})
        pol = self.c.get('/api/settings')[1]['policy']
        self.assertEqual(pol['path'], gpath.replace('\\', '/'))
        self.assertNotIn('family_file', pol)
        rows = {r['key']: r for r in pol['rows']}
        self.assertNotIn('runtime', rows)
        self.assertNotIn('wake', rows)
        r = rows['max_total']                     # the family's section wins over the global default
        self.assertEqual((r['value'], r['source'], r['global_value'], r['default'], r['type']),
                         (4, 'family', 9, 6, 'int'))
        r = rows['merge_cadence']                 # as written, not seconds
        self.assertEqual((r['value'], r['source'], r['default'], r['applies']), ('5m', 'global', '3m', 'tick'))
        r = rows['usd_per_day']                   # the family asks 10, the global ceiling 5 is in effect
        self.assertEqual((r['value'], r['source'], r['ceiling'], r['family_value'], r['nullable']),
                         (5, 'global', 5, 10, True))
        self.assertEqual((rows['eta_quiet']['value'], rows['eta_quiet']['source']), ('7m', 'family'))
        # R5216: the wake.* switches are gone; a `wake` left in the file shows no row and is ignored
        self.assertFalse([k for k in rows if k.startswith('wake')])
        self.assertNotIn('worker_one_task', rows)              # R5253: left in the file, no row, ignored
        from brickyard.daemon import policy as P
        self.assertNotIn('worker_one_task', P.load_policy(self.fdir))
        self.assertEqual(rows['interval']['applies'], 'restart')
        self.assertNotIn('stop_handoff', rows)                 # R7214: removed, no row
        self.assertFalse(rows['require_approval']['editable'])
        self.assertTrue(all(r['what'] and r['group'] for r in pol['rows']))
        self.assertIsNone(rows['max_total']['ceiling'])

    def test_policy_panel_leaves_out_rows_without_effect(self):
        """R2785: a key that does nothing in this family now is listed under `idle` with why, not as a row."""
        from brickyard.daemon import policy as P
        self._global_policy({})
        pol = self.c.get('/api/settings')[1]['policy']
        rows, idle = {r['key'] for r in pol['rows']}, {r['key']: r['why'] for r in pol['idle']}
        # defaults: merge_cadence on
        self.assertIn('restart_quiet', idle)
        self.assertEqual(rows & set(idle), set())
        self.assertEqual(rows | set(idle), set(P.POLICY_PANEL))
        self.assertIn('Not shown, no effect in this plan now', self.c.get('/app.js')[1])
        keys = lambda: {r['key'] for r in P.panel(self.fdir)['rows']}
        self.assertFalse([k for k in P.POLICY_PANEL if k.startswith('router_classifier')])   # R2837: removed
        # R3732: one workload per family made these repeat the plan's Max column / name the only workload
        # R5168: pr_watch_every went with the PR review feature
        # R5216: the four wake.* switches went with the `work` wake (the rest are always on)
        # R5253: worker_one_task went: one task per instance is fixed
        # R13880: cold_wake_idle_s / cold_wake_tokens went with the cold wake
        for gone in ('max_per_workload', 'pr_watch_to', 'pr_watch_every', 'wake', 'wake.reply', 'wake.work',
                     'wake.reconcile', 'wake.note', 'worker_one_task', 'cold_wake_idle_s', 'cold_wake_tokens'):
            self.assertNotIn(gone, P.POLICY_PANEL)
            self.assertNotIn(gone, P.DEFAULT_POLICY)
            self.assertNotIn(gone, P.TEMPLATE)
        self._global_policy({'merge_cadence': 0, 'cold_wake_tokens': None})   # an old key left in the file: ignored
        k = keys()
        self.assertIn('restart_quiet', k)
        self.assertNotIn('cold_wake_tokens', k)

    def test_policy_groups_are_folded_drawers(self):
        """R3732: each policy group (Capacity, Approval, ...) is its own drawer, folded unless the user opened it."""
        js = self.c.get('/app.js')[1]
        self.assertIn('class="pol-grp-d" data-polgrp=', js)
        self.assertIn('S.polGrpOpen', js)

    def test_policy_save_family_scope_and_reset(self):
        gpath, name = self._global_policy({'_note': 'keep me', 'max_total': 9, 'families': {'other': {'x': 1}}})
        own = {'usd_per_day': 10, 'scale_by_backlog': False}   # ServerBase's, kept
        code, res, _ = self.c.post('/api/policy', {'changes': {
            'merge_cadence': '10m', 'auto_restart': False, 'max_total': 3, 'interval': '30s', 'approval_ttl': None}})
        self.assertEqual(code, 200, res)
        self.assertEqual(sorted(res['changed']),
                         ['approval_ttl', 'auto_restart', 'interval', 'max_total', 'merge_cadence'])
        self.assertTrue(res['restart'])           # interval is read once at daemon start
        g = json.load(open(gpath, encoding='utf-8'))
        self.assertEqual(g['families'][name], {**own, 'max_total': 3, 'merge_cadence': '10m', 'auto_restart': False,
                                               'interval': '30s', 'approval_ttl': None})
        self.assertEqual((g['_note'], g['max_total'], g['families']['other']), ('keep me', 9, {'x': 1}))
        self.assertFalse(os.path.exists(os.path.join(self.fdir, 'policy.json')))   # R4805: never a family file
        rows = {r['key']: r for r in res['policy']['rows']}
        self.assertEqual((rows['max_total']['value'], rows['auto_restart']['value'], rows['auto_restart']['source']),
                         (3, False, 'family'))
        self.assertEqual((rows['approval_ttl']['value'], rows['approval_ttl']['source']), (None, 'family'))
        from brickyard.daemon.policy import load_policy
        self.assertEqual((load_policy(self.fdir)['merge_cadence'], load_policy(self.fdir)['auto_restart']), (600.0, False))
        # reset: the key leaves the family's section and the value is inherited again
        code, res, _ = self.c.post('/api/policy', {'scope': 'family', 'changes': {
            'merge_cadence': {'reset': True}, 'max_total': {'reset': True}, 'auto_restart': {'reset': True}}})
        self.assertEqual((code, res['restart']), (200, False))
        g = json.load(open(gpath, encoding='utf-8'))
        self.assertEqual(g['families'][name], {**own, 'interval': '30s', 'approval_ttl': None})
        rows = self._policy_rows()
        self.assertEqual((rows['max_total']['value'], rows['max_total']['source']), (9, 'global'))
        self.assertEqual((rows['merge_cadence']['value'], rows['merge_cadence']['source']), ('3m', 'default'))
        # saving the same value again changes nothing
        code, res, _ = self.c.post('/api/policy', {'changes': {'interval': '30s'}})
        self.assertEqual((code, res['changed'], res['paths']), (200, [], []))

    def test_policy_save_global_scope(self):
        gpath, name = self._global_policy({'_note': 'n', 'families': {name_: {'eta_quiet': '7m'} for name_ in
                                                                      [os.path.basename(os.path.normpath(self.fdir))]}})
        code, res, _ = self.c.post('/api/policy', {'scope': 'global', 'changes': {
            'eta_default': '45m', 'auto_restart': False, 'usd_per_day': 4}})
        self.assertEqual(code, 200, res)
        g = json.load(open(gpath, encoding='utf-8'))
        self.assertEqual((g['eta_default'], g['auto_restart'], g['usd_per_day'], g['_note']),
                         ('45m', False, 4, 'n'))
        self.assertEqual(g['families'][name], {**self._own_section, 'eta_quiet': '7m'})
        rows = {r['key']: r for r in res['policy']['rows']}
        self.assertEqual((rows['eta_default']['value'], rows['eta_default']['source']), ('45m', 'global'))
        self.assertEqual((rows['usd_per_day']['value'], rows['usd_per_day']['ceiling']), (4, 4))
        code, res, _ = self.c.post('/api/policy', {'scope': 'global', 'changes': {
            'eta_default': {'reset': True}, 'auto_restart': {'reset': True}}})
        self.assertEqual(code, 200, res)
        g = json.load(open(gpath, encoding='utf-8'))
        self.assertNotIn('eta_default', g)
        self.assertNotIn('auto_restart', g)

    def test_policy_save_refuses_bad_values_and_writes_nothing(self):
        gpath, name = self._global_policy({'usd_per_day': 5, 'max_concurrent_turns': 2})
        before = open(gpath, encoding='utf-8').read()
        bad = [({'max_total': 0}, 'max_total'), ({'max_total': 2.5}, 'whole number'),
               ({'rotate_at_tokens': 0}, '1 or more'), ({'interval': 'soon'}, 'bad duration'),
               ({'rotate_at_pct': 85}, 'rotate_at_pct'),          # R4530: removed, refused by name
               ({'interval': 0}, 'above 0'), ({'interval': None}, 'cannot be empty'),
               ({'stop_handoff': 'claims'}, 'stop_handoff'),        # R7214: removed
               ({'eta_check': False}, 'eta_check'),                 # R11095-6: removed
               ({'auto_restart': 'yes'}, 'true or false'),
               ({'turn_usd_cap': 'all'}, 'remaining'), ({'merge_cadence': {'drop': 1}}, 'reset'),
               # not editable: the permission surface and keys with their own editor
               ({'require_approval': []}, 'read-only'), ({'runtime': {'adapter': 'x'}}, 'runtime is not'),
               ({'worktrees': {}}, 'worktrees is not'), ({'wake': {'reply': False}}, 'wake is not'), ({'wake.note': False}, 'wake.note is not'),
               ({'worker_one_task': False}, 'worker_one_task is not'),
               ({'no_such_key': 1}, 'no_such_key'),
               # above the global ceiling: merge_layers would silently keep the ceiling
               ({'usd_per_day': 6}, 'global ceiling is 5'), ({'usd_per_day': None}, 'global ceiling is 5'),
               ({'max_concurrent_turns': 3}, 'global ceiling is 2'),
               ({'eta_default': '20m', 'max_total': -1}, 'max_total')]       # one bad key: none is saved
        for changes, word in bad:
            code, err, _ = self.c.post('/api/policy', {'changes': changes})
            self.assertEqual(code, 400, (changes, err))
            self.assertIn(word, err['error'], changes)
        self.assertEqual(self.c.post('/api/policy', {'scope': 'all', 'changes': {'max_total': 2}})[0], 400)
        self.assertEqual(self.c.post('/api/policy', {'changes': {}})[0], 400)
        self.assertEqual(before, open(gpath, encoding='utf-8').read())
        # at or under the ceiling is fine
        code, res, _ = self.c.post('/api/policy', {'changes': {'usd_per_day': 5, 'max_concurrent_turns': 1,
                                                               'turn_usd_cap': 'remaining'}})
        self.assertEqual(code, 200, res)

    def test_policy_save_needs_the_global_layer(self):
        os.environ['AB_GLOBAL_POLICY'] = 'off'   # conftest's fixture restores it
        code, err, _ = self.c.post('/api/policy', {'changes': {'max_total': 2}})
        self.assertEqual(code, 400)
        self.assertIn('policy file is off', err['error'])
        pol = self.c.get('/api/settings')[1]['policy']
        self.assertIsNone(pol['path'])
        self.assertEqual(next(r for r in pol['rows'] if r['key'] == 'max_total')['value'], 6)   # built-in default

    def test_shared_checkout_warning(self):
        """R1088: no worktree + a `git -C <dir> commit` grant outside the plan root -> that dir is listed;
        plan-repo grants, non-commit grants and a family with worktrees are not."""
        plans = os.path.join(self.tmp.name, 'plans')
        fdir = os.path.join(plans, 'fam')
        code = self.tmp.name.replace('\\', '/') + '/code'
        pol = {'runtime': {'options': {'extra_allowed_tools': [
            f'Bash(git -C {code} commit *)', f'Bash(git -C {code} add *)', f'Bash(git -C {code} commit -m*)',
            f'Bash(git -C {plans}/other commit *)', 'Bash(python -m pytest *)']}}}
        self.assertEqual(views.shared_checkouts(pol, fdir), [code])
        self.assertEqual(views.shared_checkouts({}, fdir), [])
        self.assertIn('sharedCheckoutsWarn', self.c.get('/app.js')[1])
        self.assertEqual(self.c.get('/api/settings')[1]['worktrees']['shared_checkouts'], [])

    def test_account_picker_add_use_remove(self):
        self.assertFalse(self.c.get('/api/settings')[1]['accounts']['supported'])   # accounts off (conftest)
        self.assertIn("api('/api/account'", self.c.get('/app.js')[1])
        path = os.path.join(self.tmp.name, 'accounts.json')
        os.environ['AB_ACCOUNTS'] = path
        try:
            s = self.c.get('/api/settings')[1]
            self.assertTrue(s['accounts'].pop('help'))        # the adapter manifest's own words, not the page's
            self.assertEqual(s['accounts'], {'supported': True, 'current': None, 'names': [], 'model': None,
                                             'models': ['claude-opus-5-5', 'claude-opus-4-8', 'claude-opus-4-6', 'claude-fable-5-2'],
                                             'path': path.replace('\\', '/')})
            code, res, _ = self.c.post('/api/account', {'op': 'model', 'name': 'claude-opus-5-5'})   # R687
            self.assertEqual((code, res['model']), (200, 'claude-opus-5-5'))
            self.assertEqual(self.c.post('/api/account', {'op': 'model', 'name': 'gpt'})[0], 400)
            self.c.post('/api/account', {'op': 'add', 'name': 'keep', 'token': 'tk'})
            self.assertEqual(self.c.get('/api/settings')[1]['accounts']['model'], 'claude-opus-5-5')  # kept
            self.c.post('/api/account', {'op': 'remove', 'name': 'keep'})
            self.c.post('/api/account', {'op': 'model', 'name': ''})
            # R1282: the roster does not list the token file (the Account section covers it), so reveal refuses it
            self.assertNotIn('accounts.json', [e['label'] for e in s['entries']])
            self.assertNotIn(path.replace('\\', '/'), [(e['path'] or '').replace('\\', '/') for e in s['entries']])
            code, res, _ = self.c.post('/api/account', {'op': 'add', 'name': 'second', 'token': 'tok-2'})
            self.assertEqual(code, 200)
            self.assertEqual((res['current'], res['names']), ('second', ['second']))
            self.assertNotIn('tok-2', json.dumps(self.c.get('/api/settings')[1]))    # the token never leaves
            reg = Registry(self.fdir)
            now = time.time()
            reg.data['plan_usage'] = {'pct': 7.0, 't': now, 'account': 'second', 'windows': {   # R661
                'seven_day_overage_included': {'pct': 7.0, 't': now}, 'seven_day': {'pct': 3.0, 't': now}}}
            reg.data['plan_usage_by'] = {'': {'pct': 88.0, 't': now}, 'second': reg.data['plan_usage']}
            reg.data['plan_limit'] = {'since': now, 'until': now + 600}               # the CLI login's hold
            reg.save()
            d = self.c.get('/api/state')[1]['sessions']['daemon']
            self.assertEqual((d['account'], d['plan_usage']['pct'], d['plan_limit']), ('second', 7.0, None))
            self.assertEqual(d['plan_windows'], [['week', 3.0], ['week overage included', 7.0]])   # R661: both
            # R13901: a switch wakes every family's daemon (turn-end token changes); a never-run family gets no folder
            parent = os.path.dirname(os.path.abspath(self.fdir))
            sib, cold = os.path.join(parent, 'zz_sib'), os.path.join(parent, 'zz_cold')
            for d in (sib, cold):
                os.makedirs(os.path.join(d, '_board'), exist_ok=True)
            os.makedirs(os.path.join(sib, '_runtime'), exist_ok=True)
            tokens = [os.path.join(d, '_runtime', 'turn_poke') for d in (self.fdir, sib)]
            for p in tokens:
                os.makedirs(os.path.dirname(p), exist_ok=True)
                with open(p, 'w', encoding='utf-8') as fh:
                    fh.write('old')
            code, res, _ = self.c.post('/api/account', {'op': 'use', 'name': ''})
            self.assertEqual((code, res['current']), (200, None))
            for p in tokens:
                with open(p, encoding='utf-8') as fh:
                    self.assertNotEqual(fh.read().strip(), 'old', p)
            self.assertFalse(os.path.exists(os.path.join(cold, '_runtime')))
            d = self.c.get('/api/state')[1]['sessions']['daemon']
            self.assertEqual((d['account'], d['plan_usage']['pct'], d['plan_windows']), (None, 88.0, []))
            self.assertIsNotNone(d['plan_limit'])
            self.assertEqual(self.c.post('/api/account', {'op': 'use', 'name': 'nobody'})[0], 400)
            self.assertEqual(self.c.post('/api/account', {'op': 'add', 'name': 'x y', 'token': 't'})[0], 400)
            code, res, _ = self.c.post('/api/account', {'op': 'remove', 'name': 'second'})
            self.assertEqual((code, res['names']), (200, []))
        finally:
            os.environ['AB_ACCOUNTS'] = 'off'
