"""R574: the rules that left the start brief show up at the moment they are needed: the action hook (plan edit,
background process, refused step, first code change / commit), `ab post --to user` (ask) and `ab rules <topic>`
(any runtime). Zero tokens, temp dirs only."""
import contextlib
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
ADAPTER = os.path.join(os.path.dirname(HERE), 'adapters', 'claude_code')
sys.path.insert(0, os.path.join(os.path.dirname(HERE), 'src'))
sys.path.insert(0, ADAPTER)

import action_rules_hook as h  # noqa: E402
import plan_write_guard as g  # noqa: E402
from brickyard import actionrules as ar  # noqa: E402
from brickyard import cli  # noqa: E402
from brickyard.daemon import briefs, worktrees  # noqa: E402


class ActionRulesHook(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.plan = os.path.join(self.tmp.name, 'plans', 'fam')
        self.code = os.path.join(self.tmp.name, 'code')
        self.home = os.path.join(self.tmp.name, 'home')
        os.makedirs(os.path.join(self.plan, 'knowledge'))
        os.makedirs(self.code)
        self.state = os.path.join(self.tmp.name, 'state')
        self.env = {'AB_PLAN_DIR': self.plan, 'AB_INSTANCE': 'i1', 'USERPROFILE': self.home, 'HOME': self.home}

    def tearDown(self):
        self.tmp.cleanup()

    def call(self, tool, event='PostToolUse', env=None, **ti):
        out = h.decide({'tool_name': tool, 'tool_input': ti, 'hook_event_name': event},
                       self.env if env is None else env, self.state)
        if out is None:
            return None
        self.assertEqual(out['hookSpecificOutput']['hookEventName'], event)
        self.assertNotIn('permissionDecision', out['hookSpecificOutput'])   # context only: rights do not change
        return out['hookSpecificOutput']['additionalContext']

    def test_plan_rule_on_the_first_task_plan_edit(self):
        t = self.call('Edit', file_path=os.path.join(self.plan, 'task_plan.md'))
        self.assertIn('task_plan.md changes only on a user decision', t)
        self.assertIn(f'git -C {self.plan.replace(os.sep, "/")} commit -m "R<id>: <what>" -- task_plan.md', t)
        self.assertIn('progress.md and dashboard.md are generated', t)
        # R11567=A: one sentence; no Direction / Goal Ledger, no list of where other things go
        for gone in ('Direction', 'Goal Ledger', 'policy.json'):
            self.assertNotIn(gone, t)
        self.assertNotIn('SKILL.md', t)                                   # the rules themselves, no pointer
        self.assertIsNone(self.call('Edit', file_path=os.path.join(self.plan, 'progress.md')))   # once
        self.assertIsNotNone(self.call('Write', file_path=os.path.join(self.plan, 'progress.md'),
                                       env=dict(self.env, AB_INSTANCE='i2')))

    def test_knowledge_edit_in_the_main_checkout_is_sent_to_the_card_home(self):
        """R11131-1: with a card knowledge worktree as home, an edit in the knowledge repository's main checkout
        is the wrong copy (the daemon is its one writer); the hook says where it belongs. The card's own copy gets
        the writing rules. Without a card worktree nothing is said (R11095-2: no code checkout holds knowledge)."""
        card = os.path.join(self.tmp.name, 'plan', '_runtime', 'kwt', 'R1')
        main = os.path.join(self.tmp.name, 'plan', '.brickyard', 'knowledge')
        os.makedirs(os.path.join(card, 'knowledge'))
        os.makedirs(main)
        env = dict(self.env, AB_KNOWLEDGE_HOME=card)
        with mock.patch('brickyard.knowledge.home', return_value=card):
            t = self.call('Edit', env=env, file_path=os.path.join(main, 'e.md'))
            self.assertIn('wrong copy', t)
            self.assertIn(f'{card}/knowledge/<file>', t)
            self.assertIn('plan knowledge commit', t)
            self.assertNotIn('Writing a knowledge entry', t)
            t = self.call('Edit', env=env, file_path=os.path.join(card, 'knowledge', 'e.md'))
            self.assertIn('Writing a knowledge entry', t)
            self.assertNotIn('wrong copy', t)
            self.assertIsNone(h.worktree_knowledge(h._full(os.path.join(main, 'e.txt'), None), [self.plan], env))
        self.assertIsNone(h.worktree_knowledge(h._full(os.path.join(main, 'e.md'), None), [self.plan], {}))

    def test_proc_rule_when_a_background_process_starts(self):
        self.assertIsNone(self.call('Bash', command='python -m pytest tests/test_x.py -q'))
        self.assertIsNone(self.call('Bash', command='ls 2>&1'))
        self.assertIsNone(self.call('Bash', command='make a && make b'))
        t = self.call('Bash', command='python serve.py', run_in_background=True)
        self.assertIn(ar.PROC_RULE, t)
        self.assertIsNone(self.call('Bash', command='python serve.py', run_in_background=True))
        for n, cmd in enumerate(('nohup python serve.py > log', 'python serve.py &',
                                 'Start-Process python -ArgumentList serve.py')):
            env = dict(self.env, AB_INSTANCE=f'p{n}')
            self.assertIn('ab proc add --pid', self.call('PowerShell' if 'Start-' in cmd else 'Bash', env=env,
                                                         command=cmd), cmd)

    def test_commit_rules_on_the_first_code_change_or_commit(self):
        t = self.call('Edit', file_path=os.path.join(self.plan, 'knowledge', 'a.md'))   # not code: the knowledge
        self.assertIn('Writing a knowledge entry', t)                                   # rules (R1252), no commit
        self.assertNotIn(ar.COMMIT_RULE, t)
        self.assertIsNone(self.call('Write', file_path=os.path.join(self.plan, '_scratch', 'body.md')))
        t = self.call('Edit', file_path=os.path.join(self.code, 'x.py'))
        for want in (ar.COMMIT_RULE, 'never run the other related tests', 'precheck', 'rebases the branch',
                     '--on restart:daemon|restart:console --commit <your sha>'):
            self.assertIn(want, t)
        # R12144: the recheck rule is the brickyard family's own skill (set-recheck), not the product's: the commit
        # rules were shown at the edit, so a commit gives nothing more
        self.assertIsNone(self.call('Bash', command='git -C /wt commit -m "R1: x"'))
        # R4511: a git command that only has `commit` in a path or option is no commit, so it does not use the
        # topic up early. R6275 (#1): a commit of the plan folder (knowledge/) is no code commit, and a text that
        # only names `git commit` (an `ab post --body`) is no git command: neither uses the topic up
        env = dict(self.env, AB_INSTANCE='i2')
        p = self.plan.replace(os.sep, '/')
        for cmd in ('git -C /wt status', 'git -C /wt/commit-notes log', 'git -C /wt log --grep commit',
                    'git -C /wt show HEAD:commit.py', f'git -C {p} commit -m "R1: k" -- knowledge/a.md',
                    f'git -C "{p}" -c x=y commit -m k', 'python abx.py ab post --body "then git -C /wt commit it"'):
            self.assertIsNone(self.call('Bash', env=env, command=cmd), cmd)
        t = self.call('Bash', env=env, command='git -C /wt commit -m "R1: x"')          # not shown yet: now
        self.assertIn(ar.TEST_RULE, t)
        self.assertEqual(t.count('(shown once):'), 1)

    def test_commit_rules_on_a_commit_that_does_not_start_the_command(self):
        """R13893: a git commit after `&&`, `;`, `|` or a newline is a commit too (it was matched only at the
        command's start); `cd <dir>` before it is the commit's dir, so a plan-folder commit still gives nothing."""
        p = self.plan.replace(os.sep, '/')
        for n, cmd in enumerate(('git -C /wt add a && git -C /wt commit -m "R1: x"', 'cd /wt && git commit -m x',
                                 'cd "/wt"; git commit -m x', 'git add a\ngit commit -m x')):
            env = dict(self.env, AB_INSTANCE=f'c{n}')
            self.assertIn(ar.TEST_RULE, self.call('Bash', env=env, command=cmd) or '', cmd)
        env = dict(self.env, AB_INSTANCE='c9')
        for cmd in (f'cd {p} && git commit -m k', f'cd "{p}"; git add k && git commit -m k',
                    'echo x && python abx.py ab post --body "then git commit it"', 'cd /wt && git log --grep commit'):
            self.assertIsNone(self.call('Bash', env=env, command=cmd), cmd)

    def test_refused_rule_before_a_call_that_is_refused_for_good(self):
        pre = 'PreToolUse'
        self.assertIsNone(self.call('Bash', pre, command='git -C /wt status'))
        self.assertIsNone(self.call('Bash', pre, command='python serve.py', run_in_background=True))
        # R12148: the first code edit is told to find the root cause before it runs, not after; the plan folder is not
        self.assertIsNone(self.call('Edit', pre, file_path=os.path.join(self.plan, 'knowledge', 'a.md')))
        t = self.call('Edit', pre, file_path=os.path.join(self.code, 'x.py'))
        self.assertIn('Root cause first', t)
        self.assertNotIn(ar.UNBLOCK_RULE, t)
        self.assertIsNone(self.call('Edit', pre, file_path=os.path.join(self.code, 'y.py')))   # once per instance
        t = self.call('Bash', pre, command='git -C /repo worktree remove /wt')
        self.assertIn(ar.UNBLOCK_RULE, t)
        self.assertIn('refused for good', t)
        self.assertIsNone(self.call('Bash', pre, command='rm -rf build'))               # once per instance
        cases = [('Bash', {'command': 'rm -rf build'}), ('Bash', {'command': 'git -C /r branch -D old'}),
                 ('Bash', {'command': 'git -C /r tag v1'}),
                 ('PowerShell', {'command': 'Remove-Item -Recurse -Force build'}),
                 ('Write', {'file_path': os.path.join(self.home, '.claude', 'settings.json')})]
        for n, (tool, ti) in enumerate(cases):
            env = dict(self.env, AB_INSTANCE=f'r{n}')
            self.assertIn('--type unblock', self.call(tool, pre, env=env, **ti), ti)
        # the refused step is said before the call only: after it nothing more
        self.assertIsNone(self.call('Bash', env=dict(self.env, AB_INSTANCE='r9'), command='rm -rf build'))

    def test_refused_rule_on_a_tag_made_or_deleted_not_on_tags_listed(self):
        """R16902: only making, moving or deleting a tag is refused; listing or verifying tags, or a git command that
        only has the word `tag` in it, is not, and does not use the topic up early."""
        pre = 'PreToolUse'
        env = dict(self.env, AB_INSTANCE='t')
        for cmd in ('git -C x tag -l', 'git tag', 'git tag --list "v1*"', 'git -C x tag | head', 'git tag 2>/dev/null',
                    'git tag > out.txt', 'echo $(git tag)', 'git tag && git status', 'git tag\ngit status',
                    'git tag -n', 'git tag -n5', 'git tag --contains HEAD', 'git tag --no-contains HEAD',
                    'git tag --merged main', 'git tag --sort=-creatordate', 'git tag --sort -v:refname -l',
                    'git tag --points-at HEAD', 'git tag --format="%(refname)"', 'git tag --column', 'git tag -v v1',
                    'git log --grep tag', 'git -C x log --grep "tag v1"', 'git show tag', 'git -C x/tag status',
                    'git -C "x tag y" status', 'git grep tag src', 'git describe --tags', 'git for-each-ref refs/tags'):
            self.assertIsNone(self.call('Bash', pre, env=env, command=cmd), cmd)
        for n, cmd in enumerate(('git tag v1', 'git -C x tag v1 HEAD', 'git -C "x y" -c a.b=c tag "v1"',
                                 'git --no-pager tag v1', 'git --git-dir x/.git tag v1', 'git tag -a v1 -m "x -l"',
                                 'git tag -am x v1', 'git tag -s v1', 'git tag -u key v1', 'git tag -f v1',
                                 'git tag -m x v1', 'git tag -F msg v1', 'git tag -d v1', 'git tag --delete v1',
                                 'git tag --annotate v1', 'git tag --force v1', 'git tag --message=x v1', 'git tag $v',
                                 'git status && git tag v1', 'git push origin v1', 'git -C x push --tags')):
            t = self.call('Bash', pre, env=dict(self.env, AB_INSTANCE=f't{n}'), command=cmd)
            self.assertIn('refused for good', t or '', cmd)

    def test_refused_rule_on_rm_run_as_a_command_not_as_a_search_word(self):
        """R17526: `rm -r` counts where rm is the command being run, not as a word in a search pattern or a message."""
        pre = 'PreToolUse'
        env = dict(self.env, AB_INSTANCE='m')
        for cmd in ('grep -n -i "deny\\|rm -rf\\|Remove-Item" a.py', 'grep -rn "rm -rf" src', "rg 'rm -r' .",
                    'git commit -m "R1: no rm -rf here"', 'rm a.txt', 'rm -f a.txt', 'git -C x rm -q a.md'):
            self.assertIsNone(self.call('Bash', pre, env=env, command=cmd), cmd)
        for n, cmd in enumerate(('rm -rf x', 'rm -r x', 'cd a && rm -rf x', 'ls; rm -fr x', 'ls | xargs rm -rf',
                                 'ls | xargs -0 rm -rf', 'ls\nrm -rf x', 'sudo rm -rf x', '/bin/rm -rf x',
                                 'find . -name a -exec rm -rf {} +', 'bash -c "rm -rf x"', 'A=1 rm -rf x', '(rm -rf x)',
                                 'for d in a b; do rm -rf $d; done', 'if [ -d x ]; then rm -rf x; fi')):
            t = self.call('Bash', pre, env=dict(self.env, AB_INSTANCE=f'm{n}'), command=cmd)
            self.assertIn('refused for good', t or '', cmd)

    def test_refused_rule_on_the_git_subcommand_not_on_its_words_elsewhere(self):
        """R17373: `push`, `worktree remove` and `branch -D` count as the git command itself, not in a search word or a
        path; but after `git -C <dir>` the deny rules (`git -C * push*`) match those words anywhere, so there the
        reminder comes for a commit message too."""
        pre = 'PreToolUse'
        env = dict(self.env, AB_INSTANCE='g')
        for cmd in ('git -C x log --grep=push', 'git log --grep push', 'git -C x show HEAD:src/push.py',
                    'git commit -m "R1: the push thread waits"', 'git stash push -m x', 'git -C x/push status',
                    'git log --grep "worktree remove"', 'git worktree list', 'git branch --show-current',
                    'git -C x log -S "branch -D"'):
            self.assertIsNone(self.call('Bash', pre, env=env, command=cmd), cmd)
        for n, cmd in enumerate(('git push', 'git -C x push origin master', 'git -C "x y" -c a.b=c push',
                                 'git status && git push', 'git worktree remove x', 'git -C x worktree remove --force y',
                                 'git branch -D x', 'git -C x branch -d y', 'git branch -r -D origin/x',
                                 'git -C x commit -m "R1: the push thread waits"', 'git -C x log --grep push')):
            t = self.call('Bash', pre, env=dict(self.env, AB_INSTANCE=f'g{n}'), command=cmd)
            self.assertIn('refused for good', t or '', cmd)

    def test_a_sub_agent_call_is_never_held_back(self):
        # R7212: the `subagent` gate (R2007) held back the first sub-agent call once; it never turned one into a
        # card, so it is gone: no topic answers an Agent/Task call, before or after it
        for tool in ('Agent', 'Task'):
            data = {'tool_name': tool, 'tool_input': {'prompt': 'find x', 'description': 'd'},
                    'hook_event_name': 'PreToolUse'}
            self.assertIsNone(h.decide(data, dict(self.env, AB_INSTANCE=f's-{tool}'), self.state))
        self.assertIsNone(self.call('Agent', prompt='x'))

    def test_as_a_hook(self):
        env = dict(os.environ, AB_PLAN_DIR=self.plan, AB_INSTANCE='')
        env.pop('AB_FAMILY_DIR', None)
        data = {'tool_name': 'Bash', 'tool_input': {'command': 'x', 'run_in_background': True},
                'hook_event_name': 'PostToolUse'}
        r = subprocess.run([sys.executable, os.path.join(ADAPTER, 'action_rules_hook.py')], capture_output=True,
                           input=json.dumps(data).encode(), env=env)
        self.assertEqual(r.returncode, 0)
        self.assertIn('ab proc add', json.loads(r.stdout)['hookSpecificOutput']['additionalContext'])
        r = subprocess.run([sys.executable, os.path.join(ADAPTER, 'action_rules_hook.py')], capture_output=True,
                           input=b'not json', env=env)
        self.assertEqual((r.returncode, r.stdout), (0, b''))

    def test_write_guard_refusal_carries_the_plan_rules(self):
        # a plan outside `.planning` (the instance's $AB_PLAN_DIR) is guarded too, and the refusal has the rules
        p = os.path.join(self.plan, 'task_plan.md')
        with open(p, 'w', encoding='utf-8') as fh:
            fh.write('x')
        data = {'tool_name': 'Write', 'tool_input': {'file_path': p}}
        self.assertIsNone(g.decide(data, {}))                                # not this instance's plan
        why = g.decide(data, self.env)['hookSpecificOutput']['permissionDecisionReason']
        self.assertIn('Change it with Edit instead', why)
        self.assertIn('task_plan.md changes only on a user decision', why)
        # R2187: the reason is the sent skill `hook-plan-guard`, then the skill `plan`
        opening = ar.RULES['hook-plan-guard']['body'].split('{if plan-rules}')[0].replace('{file}', 'task_plan.md')
        self.assertTrue(why.startswith(opening + ' ' + ar.RULES['plan']['body'][:40]), why)
        with mock.patch.object(ar, 'render', side_effect=OSError):           # unreadable skill: refused all the same
            self.assertIn('change it with Edit, not Write', g.guarded(p, None, self.env))
        k = os.path.join(self.plan, 'knowledge', 'a.md')
        with open(k, 'w', encoding='utf-8') as fh:
            fh.write('x')
        why = g.decide({'tool_name': 'Write', 'tool_input': {'file_path': k}}, self.env)
        self.assertNotIn('changes only on a user decision', why['hookSpecificOutput']['permissionDecisionReason'])


class TopicFolders(unittest.TestCase):
    """R1250: one folder per topic holds the brief words, the moment and the text; nothing of a topic is left
    out when one is added."""

    def test_every_topic_folder_is_complete(self):
        import re
        root = ar.folder()
        # R4844: the package holds the three kind folders and nothing else; each topic sits in its kind's folder
        self.assertEqual(sorted(n for n in os.listdir(root) if os.path.isdir(os.path.join(root, n))
                                and not n.startswith('_')), sorted(ar.KINDS))
        kinds = {n: k for k in ar.KINDS for n in os.listdir(os.path.join(root, k))
                 if os.path.isdir(os.path.join(root, k, n)) and not n.startswith('_')}
        folders = sorted(kinds)
        self.assertEqual(sorted(ar.RULES), folders)                  # every folder is a skill: none without RULE.md
        self.assertEqual({k: r['kind'] for k, r in ar.RULES.items()}, kinds)
        self.assertEqual(sorted(n for n, k in kinds.items() if k == 'principle'), sorted(ar.START))
        manual = [k for k, r in ar.RULES.items() if r['manual']]
        # R8245: the Wiki playbook went; R13016: audit came; R18885: autoresearch came, off by default
        self.assertEqual(manual, ['reflect', 'audit', 'autoresearch'])
        self.assertEqual([ar.RULES[k]['default'] for k in manual], [True, True, False])  # R13232: audit on for all
        folders = [n for n in folders if n not in manual]
        self.assertEqual(list(ar.TOPICS), ['plan', 'proc', 'refused', 'root-cause', 'commit',
                                           'ask', 'split', 'knowledge', 'knowledge-worktree', 'autoresearch-launch'])
        # R2049: the other folders are the pieces of the start brief, and only they are named `start-…`
        self.assertEqual(sorted(ar.START), [n for n in folders if n.startswith('start-')])
        # R2084: ... and the messages sent to a running instance, named after who sends them
        # R2187: ... the plan guard's refusal, and the long values other skills name (`value-…`)
        self.assertEqual(list(ar.SENT), ['daemon-wake', 'daemon-rotate', 'daemon-flush',
                                         'hook-checkpoint', 'hook-plan-guard', 'value-knowledge'])
        self.assertEqual(sorted([*ar.START, *ar.SENT, *ar.TOPICS]), folders)
        for k in ar.SENT:
            r = ar.RULES[k]
            for part in ('brief', 'when', 'triggers', 'body'):
                self.assertTrue(r[part], f'{k}/RULE.md has no {part}')
            self.assertEqual({ev for ev, *_ in r['triggers']}, {k.split('-')[0]}, k)
            self.assertFalse(r['pointer'] or r['head'] or r['if'] or r['part'], k)
            self.assertIsNone(r['families'], k)
        # R2342: every skill says when it goes stale (Reflect checks each against knowledge/)
        for k, r in ar.RULES.items():
            self.assertGreater(len(r['stale_if']), 20, f'{k}/RULE.md has no stale_if')
            # R17239: ... and which class of text it is (promptclass.py), for the review
            self.assertTrue(r['class'], f'{k}/RULE.md has no `class:` line')
        orders = [r['order'] for r in ar.RULES.values()]
        self.assertEqual(len(set(orders)), len(orders))
        for k in ar.START:
            r = ar.RULES[k]
            for part in ('brief', 'body'):
                self.assertTrue(r[part], f'{k}/RULE.md has no {part}')
            self.assertIn(r['part'], ar.PARTS, k)
            self.assertEqual(r['triggers'], [(ar.START_EVENT, (), '', '')], k)
            self.assertFalse(r['pointer'] or r['head'], k)
        for k in ar.TOPICS:
            r = ar.RULES[k]
            for part in ('brief', 'when', 'triggers', 'body'):
                self.assertTrue(r[part], f'{k}/RULE.md has no {part}')
            self.assertNotIn('\n---', r['body'])
            for ev, tools, kind, arg in r['triggers']:
                if ev == ar.POST_EVENT:
                    self.assertIn(kind, ('question', 'task', 'part'), k)     # what `ab post` itself prints (cli.py)
                    continue
                if ev == ar.DONE_EVENT:
                    self.assertIn(kind, ('delete',), k)   # what `ab done` / `ab wait` print (cli._done_gate)
                    continue
                if ev == ar.REFLECT_EVENT:      # R3081: part of a Reflect card's body (plan.manual_body of `reflect`)
                    self.assertEqual((kind, r['head']), ('card', ''), k)
                    continue
                self.assertTrue(r['head'], f'{k}/RULE.md: a hook topic needs `head`')
                self.assertTrue(set(tools) <= {'Edit', 'Write', 'MultiEdit', 'Bash', 'PowerShell'}, (k, tools))
                if kind == 'path':
                    self.assertIn(arg, h.PATH_CLASSES, k)            # a class the hook cannot check never fires
                elif kind == 'command':
                    re.compile(arg)
        self.assertEqual(sorted(ar.HEADS), sorted(k for k in ar.TOPICS if ar.by_hook(k)))
        self.assertEqual(sorted(k for k in ar.TOPICS if ar.by_hook(k)),
                         ['autoresearch-launch', 'commit', 'knowledge', 'knowledge-worktree', 'plan', 'proc',
                          'refused', 'root-cause'])
        # the brief names a topic in its one line, or says its words elsewhere (knowledge: the recording step);
        # R1853: `ab post` prints ask / split on every runtime, so the brief does not name them; R18887: a playbook's
        # reminder is given only where the playbook is on, so the brief of every family does not name it
        self.assertEqual([k for k in ar.TOPICS if not ar.RULES[k]['pointer']],
                         ['ask', 'split', 'knowledge', 'knowledge-worktree', 'autoresearch-launch'])
        # R18887: only the package's jit skills may belong to a playbook (`playbook:`)
        self.assertEqual({k: r['playbook'] for k, r in ar.RULES.items() if r['playbook']},
                         {'autoresearch-launch': 'autoresearch'})
        self.assertEqual([k for k, r in ar.RULES.items() if r['pointer']],
                         ['plan', 'proc', 'refused', 'root-cause', 'commit'])
        self.assertEqual({k for k, *_ in ar.hook_triggers()}, set(ar.HEADS))

    def test_a_trigger_line_that_is_not_understood_is_an_error(self):
        for bad in ('PostToolUse Bash', 'SomeEvent Bash command x', 'PostToolUse Bash wish x', 'ab-post',
                    'ab-reflect', 'ab-reflect page'):
            with self.assertRaises(ValueError):
                ar.parse_trigger(bad)

    def test_a_class_line_that_is_not_understood_is_an_error(self):
        """R17239: one class for the whole text, or each class with the part it is for."""
        from brickyard import promptclass as pc
        self.assertEqual(pc.parse('habit'), [('habit', '')])
        mixed = pc.parse(['wish: never push: not once', 'interface: the rest'])
        self.assertEqual(mixed, [('wish', 'never push: not once'), ('interface', 'the rest')])
        self.assertIsNone(pc.parse(None))
        for bad in ('rule', ['wish: a', 'b: c'], ['wish', 'interface: the rest']):
            with self.assertRaises(ValueError):
                pc.parse(bad)
        self.assertEqual([pc.needs_review(x) for x in (None, mixed, pc.parse('interface'))], [True, True, False])

    def test_a_new_folder_is_a_new_topic(self):
        with tempfile.TemporaryDirectory() as d:
            os.makedirs(os.path.join(d, 'deploy'))
            os.makedirs(os.path.join(d, '__pycache__'))
            with open(os.path.join(d, 'deploy', 'RULE.md'), 'w', encoding='utf-8') as fh:
                fh.write('---\norder: 5\nbrief: you deploy\nwhen: After a deploy.\nhead: You deployed\n'
                         'trigger:\n  - PostToolUse Bash command \\bdeploy\\b\n---\nCheck {plan}.\nTwice.\n')
            rules = ar.load(d)
            self.assertEqual(list(rules), ['deploy'])
            self.assertEqual(rules['deploy']['triggers'], [('PostToolUse', ('Bash',), 'command', r'\bdeploy\b')])
            self.assertEqual(rules['deploy']['body'], 'Check {plan}.\nTwice.')

    def test_a_skill_in_the_wrong_kind_folder_is_an_error(self):
        # R4844: start only in principle/, button only in manual/, the rest in jit/; a misplaced one is refused
        start = '---\norder: 5\nbrief: b\nstale_if: never, this is a test skill only\npart: step\ntrigger: start\n---\nx\n'
        button = ('---\norder: 6\nbrief: Deploy it\nbutton: Deploy\nstale_if: never, a test skill\n'
                  'trigger: button\n---\nDeploy {plan}.\n')
        hook = ('---\norder: 7\nbrief: b\nwhen: w\nhead: h\nstale_if: never, a test skill\n'
                'trigger:\n  - PostToolUse Bash command x\n---\nx\n')
        for text, good in ((start, 'principle'), (button, 'playbooks'), (hook, 'jit')):
            for kind in ar.KINDS:
                with tempfile.TemporaryDirectory() as d:
                    os.makedirs(os.path.join(d, kind, 't'))
                    with open(os.path.join(d, kind, 't', 'RULE.md'), 'w', encoding='utf-8') as fh:
                        fh.write(text)
                    if kind == good:
                        self.assertEqual(ar.load(d)['t']['kind'], good)
                    else:
                        with self.assertRaises(ValueError, msg=(good, kind)):
                            ar.load(d)
        with tempfile.TemporaryDirectory() as d:      # a manual skill needs its label; default: only on / off
            for bad in (button.replace('button: Deploy\n', ''), button.replace('trigger: button', 'trigger:\n  - button\n  - start'),
                        button.replace('order: 6\n', 'order: 6\ndefault: maybe\n'), hook.replace('order: 7\n', 'order: 7\nbutton: X\n'),
                        # R8245: `page:` (R4893) went with the Wiki playbook: an unknown key now
                        button.replace('order: 6\n', 'order: 6\npage: x.md\n'),
                        hook.replace('order: 7\n', 'order: 7\ninput: Topic\n')):   # R5103: input: is a playbook's
                os.makedirs(os.path.join(d, 'playbooks', 't'), exist_ok=True)
                with open(os.path.join(d, 'playbooks', 't', 'RULE.md'), 'w', encoding='utf-8') as fh:
                    fh.write(bad)
                with self.assertRaises(ValueError, msg=bad):
                    ar.load(d)

    def test_manual_skills_of_a_family(self):
        # R4844: the package's on by default, the default-off ones only when the policy names them, a family's own
        self.assertEqual(list(ar.manual_of(None)), ['reflect', 'audit'])   # R13232: audit on by default
        self.assertEqual(list(ar.manual_of(None, ['wiki'])), ['reflect', 'audit'])   # R8245: a name of no skill: nothing
        self.assertEqual(list(ar.manual_of(None, ['audit'])), ['reflect', 'audit'])  # naming an on one: no change
        # R18885: autoresearch is off until the policy names it
        self.assertEqual(list(ar.manual_of(None, ['autoresearch'])), ['reflect', 'audit', 'autoresearch'])
        self.assertNotIn('reflect', ar.TOPICS)
        with tempfile.TemporaryDirectory() as d:      # R4979: the folder is playbooks/ now
            fam = os.path.join(d, 'pfam')
            os.makedirs(os.path.join(fam, 'skills', 'playbooks', 'ship'))
            with open(os.path.join(fam, 'skills', 'playbooks', 'ship', 'RULE.md'), 'w', encoding='utf-8') as fh:
                fh.write('---\norder: 900\nbrief: Ship it\nbutton: Ship\nstale_if: never, a test skill\n'
                         'trigger: button\n---\nShip {plan}.\n')
            self.assertEqual(list(ar.manual_of(fam)), ['reflect', 'audit', 'ship'])
            self.assertEqual(ar.manual_of(fam)['ship']['kind'], 'playbooks')
        with tempfile.TemporaryDirectory() as d:      # the old folder name manual/ is still read as playbooks/
            fam = os.path.join(d, 'fam')
            os.makedirs(os.path.join(fam, 'skills', 'manual', 'deploy'))
            with open(os.path.join(fam, 'skills', 'manual', 'deploy', 'RULE.md'), 'w', encoding='utf-8') as fh:
                fh.write('---\norder: 900\nbrief: Deploy it\nbutton: Deploy\nstale_if: never, a test skill\n'
                         'trigger: button\n---\nDeploy {plan}.\n')
            self.assertEqual(list(ar.manual_of(fam)), ['reflect', 'audit', 'deploy'])
            self.assertEqual(ar.manual_of(fam)['deploy']['families'], ('fam',))
            self.assertEqual(list(ar.manual_of(os.path.join(d, 'other'))), ['reflect', 'audit'])
            with open(os.path.join(fam, 'skills', 'manual', 'deploy', 'RULE.md'), 'a', encoding='utf-8') as fh:
                pass
            os.replace(os.path.join(fam, 'skills', 'manual', 'deploy', 'RULE.md'),
                       os.path.join(fam, 'skills', 'manual', 'deploy', 'x'))
            with open(os.path.join(fam, 'skills', 'manual', 'deploy', 'RULE.md'), 'w', encoding='utf-8') as fh:
                fh.write('---\norder: 900\nbrief: Deploy it\nbutton: Deploy\ndefault: off\nstale_if: never, a test\n'
                         'trigger: button\n---\nDeploy {plan}.\n')
            with self.assertRaises(ValueError):        # `default:` is the package's only
                ar.rules_of(fam)

    def test_the_brief_names_exactly_the_pointer_topics(self):
        for k, brief in ar.TOPICS.items():
            self.assertEqual(f'`{k}` ({brief})' in ar.pointer(), ar.RULES[k]['pointer'])


def run_cli(*argv):
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        rc = cli.main(list(argv))
    return rc, out.getvalue(), err.getvalue()


DEPLOY = 'order: 5\nbrief: you deploy\nwhen: After a deploy.\nhead: You deployed\n'


def family_skill(family_dir, topic, front, body='Check {plan}.',
                 trigger='trigger:\n  - PostToolUse Bash command \\bdeploy\\b\n'):
    """R3438: a skill of this plan family only, in its own folder (<family dir>/skills/<topic>/RULE.md)."""
    d = os.path.join(family_dir, 'skills', topic)
    os.makedirs(d, exist_ok=True)
    with open(os.path.join(d, 'RULE.md'), 'w', encoding='utf-8') as fh:
        fh.write(f'---\n{front}{trigger}---\n{body}\n')


class FamilyScope(unittest.TestCase):
    """R2047 -> R3438: the skills in the package are for every family; a family's own skills live in its folder
    (<family dir>/skills/) and are for it only. One function decides (ar.applies); the hook, `ab post` / `ab done`,
    the brief's pointer line, the Reflect card and `ab rules` ask it, with the family given as its folder."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.fam = os.path.join(self.tmp.name, 'plans', 'fam')
        self.other = os.path.join(self.tmp.name, 'plans', 'other')
        self.state = os.path.join(self.tmp.name, 'state')
        self.n = 0

    def tearDown(self):
        self.tmp.cleanup()

    def hook(self, family_dir, event='PostToolUse', tool='Bash', **ti):
        self.n += 1
        env = {'AB_FAMILY_DIR': family_dir, 'AB_PLAN_DIR': family_dir, 'AB_INSTANCE': f'f{self.n}'}
        return h.decide({'tool_name': tool, 'tool_input': ti, 'hook_event_name': event}, env, self.state)

    def rule(self, front):
        d = os.path.join(self.tmp.name, f'rules{self.n}')
        self.n += 1
        os.makedirs(os.path.join(d, 'deploy'))
        with open(os.path.join(d, 'deploy', 'RULE.md'), 'w', encoding='utf-8') as fh:
            fh.write(f'---\norder: 5\nbrief: you deploy\nwhen: After a deploy.\nhead: You deployed\n{front}'
                     'trigger:\n  - PostToolUse Bash command \\bdeploy\\b\n---\nCheck {plan}.\n')
        return ar.load(d)

    def test_the_families_key_is_refused(self):
        # R3438: where a skill sits is its scope; the key is gone, in the package and in a family's folder
        self.assertIsNone(self.rule('')['deploy']['families'])
        self.assertTrue(ar.applies('deploy', None, self.rule('')))       # the package's: every family
        for bad in ('families: [fam]\n', 'families:\n  - fam\n', 'families:\n', 'family: [fam]\n', 'scope: fam\n'):
            with self.assertRaises(ValueError, msg=bad):
                self.rule(bad)
        family_skill(self.fam, 'deploy', DEPLOY + 'families: [fam]\n')
        with self.assertRaises(ValueError):
            ar.rules_of(self.fam)

    def test_no_shipped_topic_is_narrowed(self):
        # R3438 (R3436): the package is for every family: no skill in it is narrowed and no RULE.md in it names a
        # family (each family's project must stand without ab; a family's own skills live in its plan folder)
        self.assertEqual([k for k, r in ar.RULES.items() if r['families'] is not None], [])
        root = ar.folder()
        for _k, n, p in ar._rule_files(root):
            if os.path.isfile(p):
                with open(p, encoding='utf-8') as fh:
                    self.assertNotRegex(fh.read(), r'(?m)^families:', n)

    def test_a_family_skill_is_for_that_family_only(self):
        family_skill(self.fam, 'deploy', DEPLOY)
        rs = ar.rules_of(self.fam)
        self.assertEqual(rs['deploy']['families'], ('fam',))
        self.assertLessEqual(set(ar.RULES), set(rs))
        self.assertTrue(ar.applies('deploy', self.fam))
        self.assertTrue(ar.applies('deploy', self.fam + os.sep))
        self.assertIn('deploy', ar.topics_of(self.fam))
        for fam in (self.other, 'fam', None):      # another family, a bare name, the family unknown
            self.assertNotIn('deploy', ar.rules_of(fam))
            self.assertFalse(ar.applies('deploy', fam))
        self.assertIs(ar.rules_of(self.other), ar.RULES)
        self.assertNotIn('deploy', ar.TOPICS)
        family_skill(self.other, 'proc', DEPLOY)    # named like a skill of the package: which one would count?
        with self.assertRaises(ValueError):
            ar.rules_of(self.other)
        third = os.path.join(self.tmp.name, 'plans', 'third')
        family_skill(third, 'daemon-x', 'order: 5\nbrief: b\nwhen: w\n', body='x', trigger='trigger: daemon wake\n')
        with self.assertRaises(ValueError):         # the sender, not a family, decides what is sent
            ar.rules_of(third)

    def test_a_playbooks_skill_is_given_only_where_the_playbook_is_on(self):
        # R18887: a product jit skill with `playbook: <topic>` is for a family only while that Playbook has a
        # button there (policy `manual_skills` for a default-off one); a playbook that is not there counts as off
        d = os.path.join(self.tmp.name, 'pkg')
        for kind, topic, text in (
                ('jit', 'remind', '---\norder: 901\nbrief: you hand in\nplaybook: pb\nstale_if: never, a test\n'
                                  'when: w\nhead: You hand in\ntrigger:\n  - PreToolUse Bash command \\bship\\b\n'
                                  '---\nStart pb.\n'),
                ('playbooks', 'pb', '---\norder: 902\nbrief: Run pb\nbutton: PB\ndefault: off\n'
                                    'stale_if: never, a test\ntrigger: button\n---\nDo pb.\n')):
            os.makedirs(os.path.join(d, kind, topic))
            with open(os.path.join(d, kind, topic, 'RULE.md'), 'w', encoding='utf-8') as fh:
                fh.write(text)
        pkg = {**ar.product(), **ar.load(d)}
        on = []
        from brickyard import plan as plan_mod
        with mock.patch.object(ar, 'product', return_value=pkg), \
                mock.patch.object(plan_mod, 'manual_enabled', side_effect=lambda _d: list(on)):
            self.assertFalse(ar.applies('remind', self.fam))
            self.assertIsNone(self.hook(self.fam, 'PreToolUse', command='ship it'))
            on.append('pb')
            self.assertTrue(ar.applies('remind', self.fam))
            self.assertIn('You hand in (shown once):\nStart pb.',
                          self.hook(self.fam, 'PreToolUse', command='ship it')['hookSpecificOutput']['additionalContext'])
            for fam in ('fam', None):           # a bare name or no family: its policy cannot be read
                self.assertFalse(ar.applies('remind', fam))
            self.assertTrue(ar.applies('proc', self.fam))       # a skill of no playbook: as before
            del pkg['pb']                       # the playbook is gone (or not merged yet): off
            self.assertFalse(ar.applies('remind', self.fam))
        for bad in ('playbook:\n', 'playbook: pb\nbutton: B\n'):    # empty; on a button skill
            with self.assertRaises(ValueError, msg=bad):
                self.rule(bad)
        family_skill(self.fam, 'deploy', DEPLOY + 'playbook: pb\n')    # a family's own: its folder is its scope
        with self.assertRaises(ValueError):
            ar.rules_of(self.fam)

    def test_the_autoresearch_reminder_fires_on_ab_done_only(self):
        # R18887: the moment is the worker's `ab done` (the full form too), not `ab wait` nor a body that says "done"
        import re
        arg = ar.RULES['autoresearch-launch']['triggers'][0][3]
        full = ('python C:/x/adapters/claude_code/abx.py ab --board "C:/p/fam/_board" --as fam done R12 '
                '--fields-file C:/p/_scratch/r.json')
        for cmd in (full, 'ab done R12', 'ab --as w done R12 --after-merge "x"'):
            self.assertRegex(cmd, arg, cmd)
        for cmd in (full.replace(' done ', ' wait '), 'ab post --to user --title "done" --body "all done here"',
                    'ab show R12', 'git commit -m "R1: done ab"'):
            self.assertIsNone(re.search(arg, cmd), cmd)

    def test_the_autoresearch_reminder_names_the_card_that_started_the_round(self):
        # R19649: the round reads the card(s) in its text first; the reminder is what an instance starts it from
        self.assertIn('autoresearch --text "<this card\'s id>"`', ar.RULES["autoresearch-launch"]["body"])

    def test_each_trigger_needs_one_paragraph_per_line(self):
        # R6087: `each: trigger` gives the paragraph of the matched line only; the counts must agree
        two = 'trigger:\n  - PreToolUse Bash command \\bdeploy\\b\n  - PreToolUse Bash command \\bship\\b\n'
        family_skill(self.fam, 'deploy', DEPLOY + 'each: trigger\n', body='One.\n\nTwo.', trigger=two)
        r = ar.rules_of(self.fam)['deploy']
        self.assertEqual(r['blocks'], ['One.', 'Two.'])
        self.assertEqual(ar.text('deploy', family=self.fam, part=1), 'Two.')
        family_skill(self.fam, 'deploy', DEPLOY + 'each: trigger\n', body='Only one.', trigger=two)
        with self.assertRaises(ValueError):
            ar.rules_of(self.fam)

    def test_reflect_card_skills_are_added_only_for_their_families(self):
        # R3081/R3438: a family's own direction of reflection is a skill in its folder (`trigger: ab-reflect card`)
        self.assertEqual(ar.reflect_text(self.fam), '')                 # the package has none
        for name, order in (('b', 2), ('a', 9)):
            family_skill(self.fam, name, f'order: {order}\nbrief: you reflect\nwhen: In the Reflect card.\n',
                         body=f'Look at {name}.\nTwice.', trigger='trigger:\n  - ab-reflect card\n')
        self.assertEqual(ar.reflect_text(self.fam), 'Look at b. Twice. Look at a. Twice. ')   # in `order`
        for fam in (self.other, 'fam', None):
            self.assertEqual(ar.reflect_text(fam), '')

    def test_family_name_is_the_family_folder(self):
        self.assertEqual(ar.family_of({'AB_FAMILY_DIR': self.fam + os.sep}), 'fam')
        self.assertEqual(ar.family_of({'AB_BOARD': os.path.join(self.other, '_board')}), 'other')
        self.assertEqual(ar.family_of({'AB_FAMILY_DIR': self.fam}, os.path.join(self.other, '_board')), 'other')
        self.assertIsNone(ar.family_of({}))
        self.assertEqual(ar.family_dir_of({'AB_FAMILY_DIR': self.fam + os.sep}), os.path.normpath(self.fam))
        self.assertEqual(ar.family_dir_of({}, os.path.join(self.other, '_board')), os.path.normpath(self.other))
        self.assertIsNone(ar.family_dir_of({}))
        self.assertEqual((ar.family_name(self.fam), ar.family_name('fam'), ar.family_name(None)), ('fam', 'fam', None))

    def test_hook_gives_a_family_skill_only_in_its_family(self):
        family_skill(self.fam, 'deploy', DEPLOY)
        family_skill(self.fam, 'hold', 'order: 6\nbrief: you ship\nwhen: Before a ship.\nhead: You ship\n',
                     body='Wait.', trigger='trigger:\n  - PreToolUse Bash command \\bship\\b\n')
        out = self.hook(self.fam, command='./deploy now')['hookSpecificOutput']['additionalContext']
        self.assertIn('You deployed (shown once):\nCheck ', out)
        self.assertIsNone(self.hook(self.other, command='./deploy now'))
        self.assertIn('You ship (shown once):\nWait.', self.hook(self.fam, 'PreToolUse', command='ship it')
                      ['hookSpecificOutput']['additionalContext'])
        self.assertIsNone(self.hook(self.other, 'PreToolUse', command='ship it'))
        commit = {'command': 'git -C /wt commit -m "R1: x"'}       # the package's topics are given all the same
        self.assertIn(ar.COMMIT_RULE, self.hook(self.fam, **commit)['hookSpecificOutput']['additionalContext'])

    def test_brief_names_a_family_skill_only_in_its_family(self):
        family_skill(self.fam, 'deploy', DEPLOY)
        pol, cmds = {'require_approval': ['irreversible']}, {'ab': 'ab', 'handoff': 'hb'}
        self.assertIn('`deploy` (you deploy)', ar.pointer(family=self.fam))
        self.assertIn('`plan` (', ar.pointer(family=self.fam))
        self.assertEqual(ar.pointer(family=self.other), ar.pointer())
        for hand in (False, True):
            self.assertIn('`deploy` (', briefs.start_brief(pol, cmds, [], self.fam, 'w', '/b', '/plan', hand))
            self.assertNotIn('`deploy` (', briefs.start_brief(pol, cmds, [], self.other, 'w', '/b', '/plan', hand))
        self.assertIn('`deploy` (', briefs.peer_brief(pol, cmds, [], self.fam, 'w', '/b', '/plan'))
        # the folder or the name: the brief says the same (`{family}` is the name)
        self.assertEqual(briefs.peer_brief(pol, cmds, [], self.other, 'w', '/b', '/plan'),
                         briefs.peer_brief(pol, cmds, [], 'other', 'w', '/b', '/plan'))

    def test_ab_rules_lists_and_prints_a_family_skill_with_its_scope(self):
        family_skill(self.fam, 'deploy', DEPLOY)
        with mock.patch.dict(os.environ, {'AB_FAMILY_DIR': self.fam}):
            rc, out, _ = run_cli('rules', 'deploy', 'plan')
            self.assertEqual(rc, 0)
            self.assertTrue(out.startswith('[`deploy` is for only plan family fam, from '), out[:200])
            self.assertIn('Check ', out)
            self.assertEqual(out.count('[`'), 1)                     # `plan` (every family) has no note
            self.assertIn('deploy: you deploy [only plan family fam]', run_cli('rules')[1])
        with mock.patch.dict(os.environ, {'AB_FAMILY_DIR': self.other}):
            self.assertEqual(run_cli('rules', 'deploy')[0], 2)
            self.assertNotIn('deploy', run_cli('rules')[1])

    def test_a_topic_without_families_reads_the_same_in_every_family(self):
        self.assertEqual(ar.pointer(family='fam'), ar.pointer())
        # R18887: but a playbook's skill, which only a family with the playbook on is given
        self.assertEqual(ar.hook_triggers('fam', scoped=True),
                         [t for t in ar.hook_triggers() if not ar.RULES[t[0]]['playbook']])
        bg ={'command': 'python serve.py', 'run_in_background': True}
        want = h.decide({'tool_name': 'Bash', 'tool_input': bg, 'hook_event_name': 'PostToolUse'},
                        {'AB_PLAN_DIR': self.fam, 'AB_INSTANCE': 'nofam'}, self.state)      # no family known
        self.assertEqual(self.hook(self.fam, **bg), want)
        pol, cmds = {}, {'ab': 'ab', 'handoff': 'hb'}
        self.assertEqual(briefs.peer_brief(pol, cmds, [], 'fam', 'w', '/b', '/plan').replace('`fam`', '`other`'),
                         briefs.peer_brief(pol, cmds, [], 'other', 'w', '/b', '/plan'))
        with mock.patch.dict(os.environ, {'AB_FAMILY_DIR': self.fam}):
            for topic in (t for t in ar.TOPICS if ar.RULES[t]['families'] is None):
                self.assertEqual(run_cli('rules', topic, '--plan-dir', '/plan')[1].rstrip('\n'),
                                 ar.text(topic, '/plan', os.environ.get('AB_PLAN_LINT') or None))


class StartSkills(unittest.TestCase):
    """R2049: the start brief is the skills with `trigger: start` and nothing else (the texts word for word:
    tests/test_briefs.py, Baseline)."""
    POL, CMDS = {'require_approval': ['irreversible']}, {'ab': 'ab', 'handoff': 'hb'}

    def skill(self, front='part: step\n', body='Say {workload}.', trigger='trigger: start\n'):
        d = tempfile.mkdtemp(dir=self.tmp.name)
        os.makedirs(os.path.join(d, 'start-x'))
        with open(os.path.join(d, 'start-x', 'RULE.md'), 'w', encoding='utf-8') as fh:
            fh.write(f'---\norder: 5\nbrief: a piece\n{front}{trigger}---\n{body}\n')
        return ar.load(d)['start-x']

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        cfg = os.path.join(self.tmp.name, 'config.toml')        # not this machine's principles and ask list
        open(cfg, 'w').close()
        self.cfg = mock.patch.dict(os.environ, {'AB_USER_CONFIG': cfg})
        self.cfg.start()

    def tearDown(self):
        self.cfg.stop()
        self.tmp.cleanup()

    def test_a_start_skill_that_asks_or_names_something_unknown_is_an_error(self):
        r = self.skill('part: step\nif:\n  - no handoff\n  - modify yes|none\n',
                       'Say {workload}{if plan} in {plan}{end}.')
        self.assertTrue(r['start'])
        self.assertEqual(r['if'], (('handoff', False), ('modify', ('yes', 'none'))))
        for front, body in (('part: step\nif:\n  - sunny\n', 'x'),             # not a fact
                            ('part: step\nif:\n  - not handoff\n', 'x'),
                            ('part: step\n', 'Say {wrkload}.'),               # not a value
                            ('part: step\n', 'Say {if sunny}x{end}.'),
                            ('part: step\n', 'Say {if plan}x.'),              # not closed
                            ('part: footer\n', 'x'), ('', 'x')):              # not a part, none
            with self.assertRaises(ValueError, msg=(front, body)):
                self.skill(front, body)
        with self.assertRaises(ValueError):                                   # `start` stands alone
            self.skill(trigger='trigger:\n  - start\n  - ab-post part\n')
        d = tempfile.mkdtemp(dir=self.tmp.name)                               # `if:` / `part:` on a moment's skill
        os.makedirs(os.path.join(d, 'deploy'))
        with open(os.path.join(d, 'deploy', 'RULE.md'), 'w', encoding='utf-8') as fh:
            fh.write('---\norder: 5\nbrief: b\nwhen: w\nhead: h\npart: step\n'
                     'trigger:\n  - PostToolUse Bash command x\n---\nText.\n')
        with self.assertRaises(ValueError):
            ar.load(d)

    def test_a_sent_skill_is_checked_like_a_start_skill_and_cannot_be_narrowed(self):
        # R2084: a message of the daemon / a hook: same body rules; no families (a rotation without its text)
        def sent(front='when: w\n', body='Say {workload}{if plan} in {plan}{end}.', trigger='trigger: daemon wake\n'):
            return self.skill(front, body, trigger=trigger)
        r = sent()
        self.assertTrue(r['sent'] and not r['start'])
        self.assertEqual(r['triggers'], [('daemon', (), 'wake', '')])
        self.assertEqual(sent(trigger='trigger:\n  - daemon rotate\n  - hook x\n')['triggers'],
                         [('daemon', (), 'rotate', ''), ('hook', (), 'x', '')])
        for kw in ({'body': 'Say {wrkload}.'}, {'body': 'Say {if sunny}x{end}.'}, {'front': ''},
                   {'front': 'when: w\nfamilies: [a]\n'}, {'front': 'when: w\npart: step\n'},
                   {'front': 'when: w\nif:\n  - plan\n'}, {'trigger': 'trigger:\n  - daemon wake\n  - ab-post part\n'},
                   {'trigger': 'trigger: daemon\n'}):
            with self.assertRaises(ValueError, msg=kw):
                sent(**kw)

    def test_conditions(self):
        conds = [ar.parse_cond(c) for c in ('preclaim', 'no handoff', 'modify yes|none')]
        self.assertTrue(ar.holds(conds, {'preclaim': True, 'modify': 'none'}))       # a fact not given = no
        self.assertFalse(ar.holds(conds, {'preclaim': True, 'modify': 'no'}))
        self.assertFalse(ar.holds(conds, {'preclaim': True, 'modify': 'yes', 'handoff': True}))
        self.assertFalse(ar.holds(conds, {'modify': 'yes'}))

    def test_a_value_is_filled_in_once_and_an_items_text_is_never_read_as_one(self):
        item = ['id: R1', '---', 'Text with {plan}, {ab} and {if plan}x{end} in it.']
        b = briefs.start_brief(self.POL, self.CMDS, [], 'fam', 'w', '/b', '/plan', False,
                               preclaim={'id': 'R1', 'lines': item, 'hints': []})
        self.assertIn('\n'.join(item) + '\n\n## Handing in the result\n', b)    # R6802: start-fields comes last
        self.assertNotIn('{', b.split('## Your item')[0])                     # every value was given
        # R9109-2: the section shows JSON (`{"fact", "from"}`), so only a `{name}` left unfilled counts
        self.assertNotRegex(b.split('## Handing in the result')[1], r'\{[a-z][a-z-]*\}|\{if |\{end\}')

    def test_the_brief_is_the_start_skills_in_order(self):
        wt = {'info': {'repo': '/r', 'path': '/r-wt', 'branch': 'b', 'base': 'master'}, 'merge_queue': True,
              'fix': 'R7'}
        b = briefs.start_brief(self.POL, self.CMDS, ['Set up.'], 'fam', 'w', '/b', '/plan', False, worktree=wt,
                               preclaim={'id': 'R1', 'lines': ['id: R1', 'modify: yes (…)'],
                                         'hints': [('a.md', 't')]})
        facts, values = briefs._start(self.POL, self.CMDS, ['Set up.'], 'fam', 'w', '/b', '/plan', modify='yes',
                                      preclaim={'id': 'R1', 'lines': ['id: R1', 'modify: yes (…)'],
                                                'hints': [('a.md', 't')]}, answer=None, worktree=wt)
        self.assertLessEqual(set(facts), set(ar.FACTS))
        self.assertLessEqual(set(values), set(ar.VALUES))
        used = [k for k in ar.START if ar.holds(ar.RULES[k]['if'], facts)]
        self.assertEqual(used, ['start-head', 'start-setup', 'start-claim', 'start-split',
                                'start-code', 'start-sort-change', 'start-done', 'start-live', 'start-answer',
                                'start-skills',
                                'start-end-turn', 'start-headless', 'start-item', 'start-item-knowledge',
                                'start-worktree', 'start-worktree-fix', 'start-fields'])
        at = 0
        for k in used:                                   # each one's text, one after the other, nothing between
            for t in ar.render(k, facts, values):
                self.assertIn(t, b[at:], k)
                at = b.index(t, at) + len(t)
                self.assertLessEqual(len(b[at:]) - len(b[at:].lstrip('\n')), 2)
        self.assertEqual(at, len(b))
        left = b
        for k in used:
            for t in ar.render(k, facts, values):
                left = left.replace(t, '', 1)
        self.assertEqual(left.replace('\n', '').replace('. ', ''), '12345678910')   # only the step numbers

    def test_a_familys_own_start_skill_is_in_its_brief_only(self):
        # R3438: a start skill in <family dir>/skills/ is a piece of that family's brief, nobody else's
        fam, other = (os.path.join(self.tmp.name, 'plans', n) for n in ('fam', 'other'))
        family_skill(fam, 'start-zz', 'order: 999\nbrief: a piece\npart: step\n', body='Say {family} things.',
                     trigger='trigger: start\n')
        self.assertIn('Say fam things.', briefs.start_brief(self.POL, self.CMDS, [], fam, 'w', '/b', None, False))
        self.assertIn('Say fam things.', briefs.peer_brief(self.POL, self.CMDS, [], fam, 'w', '/b', None))
        self.assertNotIn('Say fam', briefs.start_brief(self.POL, self.CMDS, [], other, 'w', '/b', None, False))

    def test_ab_rules_is_for_a_moments_skill_not_a_start_skill(self):
        rc, out, err = run_cli('rules', 'start-head')               # `ab rules` is for a moment's skill
        self.assertEqual(rc, 2)
        self.assertNotIn('start-', run_cli('rules')[1])


ASK_DEP = 'post every task that needs this answer with `--after'      # R242, in ask/RULE.md
SPLIT = 'Independent parts go out together as siblings (R2642)'         # R585, in split/RULE.md


class RulesCommandAndBrief(unittest.TestCase):
    def setUp(self):    # R3438: not the family of the shell the tests run in (its own skills would be topics)
        env = mock.patch.dict(os.environ, {k: v for k, v in os.environ.items()
                                           if k not in ('AB_FAMILY_DIR', 'AB_BOARD')}, clear=True)
        env.start()
        self.addCleanup(env.stop)

    def run_cli(self, *argv):
        return run_cli(*argv)

    def line_of(self, topic, case):
        """The line of an `ab-post` topic's RULE.md for one case, without that case's `{if …}` and `{end}`."""
        line, = [ln for ln in ar.RULES[topic]['body'].split('\n') if ln.startswith(f'{{if {case}}}')]
        head, _, rest = line[len(f'{{if {case}}}'):].partition('{end}')
        return head + rest

    def test_ab_rules_prints_every_topic(self):
        # the way to the rules for a runtime without hooks
        rc, out, _ = self.run_cli('rules')
        self.assertEqual(rc, 0)
        self.assertEqual([ln.split(':')[0] for ln in out.splitlines()], list(ar.TOPICS))
        for topic, want in (('plan', '-- task_plan.md'), ('proc', ar.PROC_RULE), ('refused', ar.UNBLOCK_RULE),
                            ('commit', ar.COMMIT_RULE), ('commit', ar.TEST_RULE), ('ask', ASK_DEP)):
            rc, out, _ = self.run_cli('--board', '/nowhere', '--as', 'fam', 'rules', topic, '--plan-dir', '/plan')
            self.assertEqual(rc, 0)
            self.assertIn(want, out)
        self.assertIn('git -C /plan commit', self.run_cli('rules', 'plan', '--plan-dir', '/plan')[1])
        rc, _, err = self.run_cli('rules', 'nope')
        self.assertEqual(rc, 2)
        self.assertIn('topics: plan, proc, refused, root-cause, commit, ask, split, knowledge', err)
        # R12148: one root-cause rule, given before the first code change; the "No patches" slogans are gone
        self.assertEqual(ar.RULES['root-cause']['triggers'],
                         [('PreToolUse', ('Edit', 'Write', 'MultiEdit'), 'path', 'outside-plan')])
        self.assertIn('fails now', self.run_cli('rules', 'root-cause')[1])
        # R17955: the form of a result's checklist, for a card whose brief does not list that field
        out = self.run_cli('rules', 'checklist')[1]
        self.assertIn('"not_a_fix": why', out)
        self.assertIn('`"dropped"`', out)
        self.assertNotIn('No patches', ar.RULES['commit']['body'])
        # R1252: the knowledge writing rules are a topic too; `ab plan knowledge rules` prints the same text
        from brickyard import knowledge as kn
        self.assertEqual(self.run_cli('rules', 'knowledge', '--plan-dir', '/plan')[1].strip(),
                         kn.write_rules('/plan', os.environ.get('AB_PLAN_LINT') or None))
        self.assertIn(SPLIT, self.run_cli('rules', 'split')[1])          # R585

    def test_brief_names_every_topic_and_no_longer_carries_the_texts(self):
        pol, cmds = {'require_approval': ['irreversible']}, {'ab': 'ab', 'handoff': 'hb'}
        for b in (briefs.peer_brief(pol, cmds, [], 'fam', 'fam', '/b', '/plan'),
                  briefs.start_brief(pol, cmds, [], 'fam', 'fam', '/b', '/plan', False),
                  briefs.start_brief(pol, cmds, [], 'fam', 'fam', '/b', '/plan', True)):
            self.assertIn('`ab rules <topic>`', b)
            for topic in ar.TOPICS:
                self.assertEqual(f'`{topic}` (' in b, ar.RULES[topic]['pointer'], topic)
            for gone in (ar.PROC_RULE, ar.UNBLOCK_RULE, ar.COMMIT_RULE, ar.TEST_RULE, ASK_DEP,
                         'do not rewrite task_plan.md', 'SKILL.md', 'none for a free-text question'):
                self.assertNotIn(gone, b)

    def test_worktree_note_keeps_where_to_work_and_drops_the_queue_details(self):
        info = {'repo': '/code/repo', 'path': '/code/repo-wt-1', 'branch': 'fam/1', 'base': 'master'}
        n = worktrees.brief_note(info, merge_queue=True)
        for keep in ('/code/repo-wt-1', 'Make every code change and commit there, never in /code/repo',
                     'Do not merge'):
            self.assertIn(keep, n)
        for gone in ('ff-only', 'restart:daemon', 'rebases', 'never run the other related tests'):    # R6275 (#10)
            self.assertNotIn(gone, n)
            self.assertIn(gone, ar.text('commit'))

    def test_post_to_user_prints_how_to_go_on(self):
        with tempfile.TemporaryDirectory() as d:
            bdir = os.path.join(d, '_board')
            base = ['--board', bdir, '--as', 'fam', '--instance', 'i1']
            self.run_cli(*base, 'init')
            ask = ('post', '--to', 'user', '--title', 'which one?', '--option', 'A|one|cheap', '--option',
                   'B|two|fast', '--recommend', 'A')
            # R5556 (R5567 A): a card whose options are alternatives is posted at the first call, also as the
            # first question of its instance (R5442 refused that one once, whatever it said)
            rc, out, err = self.run_cli(*base, *ask)
            qid = out.strip()
            self.assertTrue(qid)
            self.assertEqual(rc, 0)
            for want in (f'--after {qid}', f'--on after:{qid}`', '`--on user` with no card is refused', 'end your turn'):   # R14066-1
                self.assertIn(want, err)
            self.assertNotIn('has no --option', err)
            # R2187: what is printed is a line of ask/RULE.md (the page shows the same file), nothing of cli.py's
            # R7652: a plain card's question carries `{if grant}` (Allow changes), not `{if discuss}`
            import re
            line = re.sub(r'\{if discuss\}.*?\{end\}', '', self.line_of('ask', 'question'))
            line = re.sub(r'\{if grant-unmarked\}.*?\{end\}', '', line)   # R14079: i1 holds no unauthorized card
            line = re.sub(r'\{if grant\}(.*?)\{end\}', lambda m: m.group(1), line)
            self.assertIn('ticking Allow changes', line)
            self.assertEqual(err.strip(), 'ab: ' + line[:line.index('{if no-option}')].replace('{new-id}', qid))
            self.assertNotIn('is a Plan', err)
            rc, out, err = self.run_cli(*base, 'post', '--to', 'user', '--title', 'what name?')
            self.assertIn('has no --option', err)
            self.assertIn('--recommend KEY', err)
            self.assertEqual(err.strip(), 'ab: ' + line.replace('{if no-option}', '').replace('{end}', '')
                             .replace('{new-id}', out.strip()))
            # R5556: an option that names another option of the card as something to do on top is not posted;
            # the reason is the `{if gate}` line of ask/RULE.md, naming the option and the words found. The same
            # options again are posted (it may not be a bundle); other bundled options are checked afresh
            bundle = ('post', '--to', 'user', '--title', 'which one?', '--option', 'A|one|cheap', '--option',
                      'B|A 全部，加上 two|fast')
            rc, out, err = self.run_cli(*base, *bundle)
            self.assertNotEqual(rc, 0)
            self.assertEqual(out.strip(), '')
            self.assertEqual(err.strip(), 'ab: ' + self.line_of('ask', 'gate').replace('{bundled}', 'B ("A 全部")'))
            for want in ('one card asks one question', 'never "A plus something else"', 'a card each',
                         'send the same command again'):
                self.assertIn(want, err)
            rc, out, err = self.run_cli(*base, *bundle)
            self.assertEqual(rc, 0)
            self.assertIn(f'--after {out.strip()}', err)
            again = bundle[:-1] + ('B|same as A, plus two|fast',)
            self.assertNotEqual(self.run_cli(*base, *again)[0], 0)
            self.assertEqual(self.run_cli(*base, *again)[0], 0)
            # a card with a --type has a shape of its own: never held back
            other = ['--board', bdir, '--as', 'fam', '--instance', 'i2']
            rc, out, err = self.run_cli(*other, 'post', '--to', 'user', '--type', 'unblock', '--title', 'rm it',
                                        '--option', 'A|one', '--option', 'B|A 和 C 都做', '--option', 'C|three')
            self.assertEqual(rc, 0)
            self.assertIn('--on children` on the item you hold', err)
            self.assertIn('do not retry', err)
            self.assertEqual(err.strip(), 'ab: ' + self.line_of('ask', 'unblock').replace('{new-id}', out.strip()))
            rc, out, err = self.run_cli(*base, 'post', '--to', 'user', '--kind', 'notice', '--title', 'fyi')
            self.assertEqual(err, '')

    def test_post_of_a_part_prints_the_split_rules(self):
        # R585: the brief keeps one sentence on splitting; the rest arrives when a part is posted
        with tempfile.TemporaryDirectory() as d:
            base = ['--board', os.path.join(d, '_board'), '--as', 'fam', '--instance', 'i1']
            self.run_cli(*base, 'init')
            rc, out, err = self.run_cli(*base, 'post', '--to', 'fam', '--title', 'the task')
            task = out.strip()
            self.assertEqual(err, '')                         # holds nothing: no reminder
            self.run_cli(*base, 'claim', task)
            rc, out, err = self.run_cli(*base, 'post', '--to', 'other', '--title', 'a fix it needs')
            self.assertIn(f'{out.strip()} has no --parent, and you hold {task}', err)
            rc, out, err = self.run_cli(*base, 'post', '--to', 'fam', '--parent', task, '--title', 'part one')
            self.assertEqual(rc, 0)
            self.assertIn(f'{out.strip()} is a part of {task}', err)
            self.assertIn(SPLIT, err)
            self.assertEqual(err.strip(), 'ab: ' + self.line_of('split', 'first-part')    # the file's own line
                             .replace('{new-id}', out.strip()).replace('{parent-id}', task))
            rc, out, err = self.run_cli(*base, 'post', '--to', 'fam', '--parent', task, '--title', 'part two')
            self.assertIn(f'part 2 of {task}', err)
            self.assertIn(f'ab wait {task} --on children`', err)
            self.assertNotIn('--settle', err)                 # R601: gone
            self.assertNotIn(SPLIT, err)
            q = ('post', '--to', 'user', '--parent', task, '--title', 'q?', '--option', 'A|a|x', '--option', 'B|b|y')
            rc, out, err = self.run_cli(*base, *q)
            self.assertEqual(rc, 0)
            self.assertNotIn('is a part of', err)


if __name__ == '__main__':
    unittest.main()
