"""R3406: reading / editing a code file names the knowledge entries anchored on (or watching) it, once per instance
and entry (adapters/claude_code/file_knowledge.py, called from action_rules_hook). Temp dirs only."""
import json
import os
import sys
import tempfile
import time
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
ADAPTER = os.path.join(os.path.dirname(HERE), 'adapters', 'claude_code')
sys.path.insert(0, os.path.join(os.path.dirname(HERE), 'src'))
sys.path.insert(0, ADAPTER)

import action_rules_hook as h  # noqa: E402
import file_knowledge as fk  # noqa: E402


def entry(title, anchor=None, watch=None):
    s = f'---\ntitle: {title}\nevidence: R1\n'
    if anchor:
        s += f'anchor: {anchor}\n'
    if watch:
        s += f'watch: [{", ".join(watch)}]\n'
    return s + '---\nbody\n'


class FileKnowledge(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        t = self.tmp.name
        self.plan = os.path.join(t, 'plans', 'fam')
        self.kd = os.path.join(self.plan, 'knowledge')
        os.makedirs(self.kd)
        self.repo = os.path.join(t, 'code', 'proj')
        self.wt = os.path.join(t, 'code', 'proj-wt-abc')
        for r in (self.repo, self.wt):
            os.makedirs(os.path.join(r, 'src'))
        self.write('a-anchor.md', entry('About x', 'proj:src/x.py#f'))
        self.write('b-dir.md', entry('About src', 'proj:src'))
        self.write('c-watch.md', entry('Watches x', 'proj:src/y.py', ['proj:src/x.py']))
        self.write('d-other.md', entry('About y', 'proj:src/y.py'))
        self.state = os.path.join(t, 'state')
        self.env = {'AB_PLAN_DIR': self.plan, 'AB_INSTANCE': 'i1'}
        self.repos = mock.patch('brickyard.knowledge.repos', return_value={'proj': self.repo})
        self.repos.start()

    def tearDown(self):
        self.repos.stop()
        self.tmp.cleanup()

    def write(self, name, text):
        with open(os.path.join(self.kd, name), 'w', encoding='utf-8') as fh:
            fh.write(text)

    def ctx(self, path, tool='Read', env=None, event='PostToolUse'):
        return fk.context({'tool_name': tool, 'tool_input': {'file_path': path}, 'hook_event_name': event},
                          self.env if env is None else env, self.state)

    def scores(self, inst, scores):     # what the daemon writes at the start (knowhints.save_scores)
        os.makedirs(self.state, exist_ok=True)
        with open(os.path.join(self.state, f'{inst}.scores.json'), 'w', encoding='utf-8') as fh:
            json.dump({'item': 'R1', 'scores': scores}, fh)

    def test_names_anchored_and_matching_entries_once(self):
        self.scores('i1', {'a-anchor.md': fk.HOOK_MIN, 'c-watch.md': 0.5})
        t = self.ctx(os.path.join(self.wt, 'src', 'x.py'))      # a worktree of the repo counts as the repo
        self.assertIn('proj:src/x.py', t)
        self.assertIn('- a-anchor.md — About x', t)             # `#symbol` fragment: the file matches, over the bar
        self.assertIn('- b-dir.md — About src', t)              # a directory anchor covers its files
        self.assertIn('- c-watch.md (watches it) — Watches x', t)
        self.assertNotIn('d-other.md', t)
        self.assertNotIn('more on parts', t)
        self.assertIsNone(self.ctx(os.path.join(self.repo, 'src', 'x.py'), tool='Edit'))   # once per instance
        t = self.ctx(os.path.join(self.repo, 'src', 'y.py'))     # b, c already named; d is new
        self.assertIn('d-other.md', t)
        self.assertNotIn('b-dir.md', t)
        self.assertNotIn('c-watch.md', t)

    def test_r4423_symbol_and_watch_entries_need_the_task_match(self):
        self.scores('i1', {'a-anchor.md': fk.HOOK_MIN - 0.01})   # below the bar; c-watch.md has no score
        t = self.ctx(os.path.join(self.repo, 'src', 'x.py'))
        self.assertIn('b-dir.md', t)                              # whole-file / directory anchors: always
        self.assertNotIn('a-anchor.md', t)
        self.assertNotIn('c-watch.md', t)
        self.assertIn('- 2 more on parts of it or watching it, not matching your task: `ab plan knowledge find', t)
        self.assertIsNone(self.ctx(os.path.join(self.repo, 'src', 'x.py')))   # the count line once per file
        t = self.ctx(os.path.join(self.repo, 'src', 'x.py'), env=dict(self.env, AB_INSTANCE='i2'))
        self.assertIn('b-dir.md', t)                              # no scores file: only whole-file anchors named
        self.assertNotIn('a-anchor.md', t)
        self.assertIn('2 more on parts', t)

    def test_stale_entry_tagged_with_the_check_on_use_note(self):
        # R13998-1: a stale mark that still holds (entry as_of unchanged) is tagged; the note follows once
        from brickyard import knowledge as kn
        kn.write_marks(self.plan, {'stale': {'b-dir.md': {'why': 'x', 'since': '2026-12-01', 'as_of': ''},
                                             'd-other.md': {'why': 'x', 'since': '2026-12-01', 'as_of': 'old'}},
                                   'stamp': {}})
        t = self.ctx(os.path.join(self.repo, 'src', 'x.py'))
        self.assertIn('- b-dir.md — About src  (stale)', t)
        self.assertIn(fk.TEXT('stale-note'), t)
        t = self.ctx(os.path.join(self.repo, 'src', 'y.py'))      # d-other was re-stamped since its mark
        self.assertIn('- d-other.md — About y\n', t + '\n')
        self.assertNotIn(fk.TEXT('stale-note'), t)

    def test_nothing_to_say(self):
        self.assertIsNone(self.ctx(os.path.join(self.tmp.name, 'elsewhere.py')))   # in no mapped repo
        self.assertIsNone(self.ctx(os.path.join(self.kd, 'a-anchor.md')))          # the plan's own files
        self.assertIsNone(self.ctx(os.path.join(self.repo, 'README.md')))          # no entry on it
        self.assertIsNone(self.ctx(os.path.join(self.repo, 'src', 'x.py'), tool='Bash'))
        self.assertIsNone(self.ctx(os.path.join(self.repo, 'src', 'x.py'), event='PreToolUse'))
        self.assertIsNone(self.ctx(os.path.join(self.repo, 'src', 'x.py'), env={'AB_INSTANCE': 'i1'}))  # no plan

    def test_watchers_capped(self):
        for i in range(fk.WATCH_MAX + 2):
            self.write(f'w{i}.md', entry(f'W{i}', f'proj:other{i}.py', ['proj:lib/z.py']))
        self.scores('i1', {f'w{i}.md': 1.0 for i in range(fk.WATCH_MAX + 2)})
        t = self.ctx(os.path.join(self.repo, 'lib', 'z.py'))
        self.assertEqual(t.count('(watches it)'), fk.WATCH_MAX)
        self.assertIn('2 more on parts of it or watching it', t)
        t = self.ctx(os.path.join(self.repo, 'lib', 'z.py'))     # the rest come next time
        self.assertEqual(t.count('(watches it)'), 2)

    def test_hook_bar_matches_knowhints(self):
        from brickyard import knowhints
        self.assertEqual(fk.HOOK_MIN, knowhints.HOOK_MIN)
        self.assertEqual(os.path.basename(os.path.dirname(knowhints.scores_path('rt', 'i1'))), 'knowledge-hook')
        self.assertEqual(fk.state_dir({'AB_RUNTIME_DIR': 'rt'}), os.path.dirname(knowhints.scores_path('rt', 'i1')))
        p = knowhints.scores_path(os.path.join(self.tmp.name, 'rt'), 'i/9')
        knowhints.save_scores(p, self.plan, {'id': 'R1', 'title': 'About src', 'body': 'src'})
        with open(p, encoding='utf-8') as fh:
            d = json.load(fh)
        self.assertEqual(d['item'], 'R1')
        self.assertTrue(p.endswith('i_9.scores.json'))

    def test_entries_the_brief_listed_are_not_named_again(self):
        # R6275 (#15): the daemon writes the brief's listed entries as already seen
        from brickyard import knowhints
        rt = os.path.join(self.tmp.name, 'rt')
        knowhints.save_listed(rt, 'i/3', ['b-dir.md'])
        sd = os.path.dirname(knowhints.scores_path(rt, 'i/3'))
        t = fk.context({'tool_name': 'Read', 'tool_input': {'file_path': os.path.join(self.repo, 'src', 'y.py')},
                        'hook_event_name': 'PostToolUse'}, dict(self.env, AB_INSTANCE='i/3'), sd)
        self.assertIn('d-other.md', t)
        self.assertNotIn('b-dir.md', t)

    def test_index_cached_and_rebuilt_on_change(self):
        p = os.path.join(self.repo, 'lib', 'q.py')
        self.assertIsNone(fk.context({'tool_name': 'Read', 'tool_input': {'file_path': p},
                                      'hook_event_name': 'PostToolUse'}, dict(self.env, AB_INSTANCE='z'),
                                     self.state))
        with mock.patch.object(fk, '_build', side_effect=AssertionError('rebuilt')):
            fk.index(self.plan, self.state)                       # unchanged: read from index.json
        self.write('e-new.md', entry('About q', 'proj:lib/q.py'))
        st = os.stat(os.path.join(self.kd, 'e-new.md'))
        os.utime(os.path.join(self.kd, 'e-new.md'), ns=(st.st_atime_ns, st.st_mtime_ns + 10**9))
        self.assertIn('e-new.md', self.ctx(p, env=dict(self.env, AB_INSTANCE='z')))
        with open(os.path.join(self.state, 'index.json'), encoding='utf-8') as fh:
            ix = json.load(fh)
        ix['at'] = time.time() - fk.REPO_TTL - 1                  # an old cache is rebuilt (repo map may change)
        with open(os.path.join(self.state, 'index.json'), 'w', encoding='utf-8') as fh:
            json.dump(ix, fh)
        with mock.patch.object(fk, '_build', wraps=fk._build) as b:
            fk.index(self.plan, self.state)
            self.assertEqual(b.call_count, 1)

    def test_through_the_action_rules_hook(self):
        out = h.decide({'tool_name': 'Read', 'tool_input': {'file_path': os.path.join(self.repo, 'src', 'x.py')},
                        'hook_event_name': 'PostToolUse'}, self.env, self.state)
        self.assertIn('b-dir.md', out['hookSpecificOutput']['additionalContext'])
        self.assertEqual(out['hookSpecificOutput']['hookEventName'], 'PostToolUse')
        with mock.patch.object(fk, 'context', side_effect=RuntimeError('boom')):   # an error says nothing
            self.assertIsNone(h.decide({'tool_name': 'Read', 'tool_input': {'file_path': 'x'},
                                        'hook_event_name': 'PostToolUse'}, self.env, self.state))


def done_card(iid, commits, recheck='merges:5 之后 hook_slow 次数降到 0', fired=None, seq=1):
    return {'id': iid, 'seq': seq, 'state': 'done', 'title': f'title {iid}', 'commits': commits,
            'recheck': {'on': ['merges:5'], 't': 0, 'fired': fired},
            'fields': {'conclusion': 'c', 'recheck': recheck}}


class PendingRechecks(unittest.TestCase):
    """R9911 (R9902 step 2): a file a pending recheck's commits touched names that recheck in the file hook."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        t = self.tmp.name
        self.repo = os.path.join(t, 'code', 'proj')
        self.wt = os.path.join(t, 'code', 'proj-wt-abc')
        self.rt = os.path.join(t, 'rt')
        self.state = os.path.join(self.rt, 'knowledge-hook')
        self.env = {'AB_INSTANCE': 'i1'}       # no plan: the recheck part does not need knowledge/

    def tearDown(self):
        self.tmp.cleanup()

    def save(self, items, item_id='R9', show=None):
        from brickyard import recheckfiles as rf
        show = show or (lambda root, sha: {'s1': ['src/x.py', 'README.md'], 's2': ['src/y.py']}.get(sha))
        with mock.patch('brickyard.knowledge.repos', return_value={'proj': self.repo}), \
                mock.patch.object(rf, '_show', side_effect=show) as m:
            rf.save(self.rt, 'i1', 'plan', items, item_id)
        return m

    def ctx(self, path):
        return fk.context({'tool_name': 'Edit', 'tool_input': {'file_path': path}, 'hook_event_name': 'PostToolUse'},
                          self.env, self.state)

    def test_named_once_with_what_it_counts(self):
        items = {'R1': done_card('R1', {self.wt: [['s1', 'R1: x']]}),
                 'R2': done_card('R2', {self.repo: [['s2', 'R2: y']]}, fired={'why': 'met'}),     # fired: gone
                 'R3': done_card('R3', {self.repo: [['s1', 'R3']]}, recheck='none (no later effect)'),
                 'R9': {'id': 'R9', 'state': 'claimed'}}
        self.save(items)
        out = self.ctx(os.path.join(self.wt, 'src', 'x.py'))
        self.assertIn('Pending recheck on proj:src/x.py', out)
        self.assertIn('R1 (title R1) [merges:5]: counts "merges:5 之后 hook_slow 次数降到 0"', out)
        self.assertIn('ab recheck cancel', out)
        self.assertNotIn('R3', out)
        self.assertIsNone(self.ctx(os.path.join(self.repo, 'src', 'x.py')))          # once per instance
        self.assertIsNone(self.ctx(os.path.join(self.repo, 'src', 'y.py')))          # R2's recheck has fired
        self.assertIsNone(self.ctx(os.path.join(self.tmp.name, 'elsewhere.py')))

    def test_no_pending_no_file_and_sha_cache(self):
        from brickyard import recheckfiles as rf
        m = self.save({'R1': done_card('R1', {self.repo: [['s1', 'R1']]}), 'R4': done_card('R4', {self.repo: [['s1', 'R4']]}, seq=2)})
        self.assertEqual(m.call_count, 1)                    # one git call per sha
        self.assertTrue(os.path.exists(rf.path(self.rt, 'i1')))
        m = self.save({'R1': done_card('R1', {self.repo: [['s1', 'R1']]})})
        self.assertEqual(m.call_count, 0)                    # cached across starts
        self.save({'R1': done_card('R1', {self.repo: [['s1', 'R1']]}, fired={'why': 'cancelled'})})
        self.assertFalse(os.path.exists(rf.path(self.rt, 'i1')))                     # stale map removed
        self.assertIsNone(self.ctx(os.path.join(self.repo, 'src', 'x.py')))

    def test_own_card_and_unknown_sha_left_out(self):
        self.save({'R9': done_card('R9', {self.repo: [['s1', 'R9']]}),
                   'R5': done_card('R5', {self.repo: [['zz', 'R5']]})})
        self.assertIsNone(self.ctx(os.path.join(self.repo, 'src', 'x.py')))

    def test_real_git_show(self):
        import subprocess
        from brickyard import recheckfiles as rf
        os.makedirs(os.path.join(self.repo, 'src'))
        run = lambda *a: subprocess.run(['git', '-C', self.repo, *a], check=True, capture_output=True)  # noqa: E731
        run('init', '-q')
        with open(os.path.join(self.repo, 'src', 'x.py'), 'w') as fh:
            fh.write('x\n')
        run('add', '.')
        run('-c', 'user.name=t', '-c', 'user.email=t@t', 'commit', '-qm', 'R1: x')
        sha = subprocess.run(['git', '-C', self.repo, 'rev-parse', 'HEAD'], capture_output=True, text=True).stdout.strip()
        self.assertEqual(rf._show(self.repo, sha), ['src/x.py'])
        self.assertIsNone(rf._show(self.repo, '0' * 40))


if __name__ == '__main__':
    unittest.main()
