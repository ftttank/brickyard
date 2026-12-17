"""R17242 (R17209-1): the words for an instance are in text files, whole and sorted, and none is written in the program
again (R16904 kept a hand-made list of them instead)."""
import json
import os
import re
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, 'src'))
sys.path.insert(0, os.path.join(ROOT, 'tests'))

import program_texts as pt  # noqa: E402  (next to this file)
from brickyard import actionrules, codemap, promptclass, prompttext, promptscan as ps  # noqa: E402
from brickyard.control import memreview  # noqa: E402

HOW = ('\nAn instance reads it (a refusal, a card body, a brief or hook line): move it to the text file of its program '
       'file (brickyard/prompttext.py). Only the user, the log or nobody does: `# not-prompt: <who reads it>` on its '
       'line, or a row in tests/not_prompts.json with who reads it.')


class TextFiles(unittest.TestCase):
    maxDiff = None
    SCHEMA = 'src/brickyard/result_schema.json'

    def read(self, rel):
        with open(os.path.join(ROOT, *rel.split('/')), encoding='utf-8') as fh:
            return fh.read()

    def files(self):
        out = ps.files(ROOT, prompttext.EXT, ps.TEXTS)
        self.assertIn('prompts/brickyard/causegate.prompts.md', out)
        return out

    def bad_watch(self, values):
        """The `brickyard:<path>#<symbol>` values that name no file or Python symbol of this checkout."""
        out = []
        for v in values:
            repo, _, rest = v.partition(':')
            path, _, sym = rest.partition('#')
            if repo != memreview.ENGINE or not os.path.exists(os.path.join(ROOT, *path.split('/'))):
                out.append(v)
            elif sym and path.endswith('.py') and sym not in codemap.symbol_blocks(path, self.read(path)):
                out.append(v)
        return out

    def test_every_rule_names_the_code_it_depends_on(self):
        for k, r in actionrules.RULES.items():
            w = memreview.watch_of({'watch': r['watch']})
            self.assertIsNotNone(w, f'{k}/RULE.md has no `watch:` line (actionrules/__init__.py, front matter)')
            self.assertEqual(self.bad_watch(w), [], f'{k}/RULE.md: `watch:` names code that is not there')

    def test_every_section_says_its_class_and_its_code(self):
        units = ps.units(ROOT)
        for rel in self.files():
            for s in prompttext.parse(self.read(rel)).values():         # raises on one that cannot be read
                with self.subTest(f'{rel} @@ {s.name}'):
                    self.assertTrue(promptclass.parse(s.cls), 'no `class:`')
                    u = units.pop(f'{rel}#{s.name}')
                    self.assertTrue(u.own, 'its `watch:` names no function of the program file (`#<symbol>`)')
                    self.assertEqual(self.bad_watch([*u.own, *u.watch]), [], '`watch:` names code that is not there')
        self.assertEqual(list(units), ['.githooks/commit-msg#(module)'])            # reviewed, though in no text file
        for u in units.values():
            self.assertTrue(u.classes)
            self.assertEqual(self.bad_watch(u.watch), [])

    def test_program_and_text_file_fit(self):
        for rel in self.files():
            secs, used, program = prompttext.parse(self.read(rel)), set(), ps.program_of(ROOT, rel)
            for name, values, line in pt.calls(self.read(program)):
                with self.subTest(f'{program}:{line} TEXT({name!r})'):
                    self.assertIn(name, secs, 'no such section (its name is a plain string in the call)')
                    self.assertEqual(prompttext.names(secs[name].body) - values, set(), 'a value it names is not given')
                used.add(name)
            if rel == prompttext.rel_of(self.SCHEMA):
                # R17288: the result fields' words are named in the JSON file, result_schema.schema puts them in
                named = set(re.findall(r'"@@ ([^"]*)"', self.read(self.SCHEMA)))
                self.assertEqual(sorted(named - set(secs)), [], f'{self.SCHEMA} names no section of the text file')
                self.assertEqual([n for n in sorted(named) if prompttext.names(secs[n].body)], [], 'gets no values')
                used |= named
            self.assertEqual(sorted(set(secs) - used), [], f'{program} uses none of these sections')


class NotInTheProgram(unittest.TestCase):
    maxDiff = None          # every sentence that is there, not the first one

    def test_no_text_for_an_instance_is_written_in_the_program(self):
        found, no = pt.written(ROOT), pt.not_prompts()
        # the one exception: git runs .githooks/commit-msg by itself, where it cannot read a text file
        self.assertEqual(list(ps.STANDALONE), ['.githooks/commit-msg'])
        self.assertEqual(pt.left_in(found, no, ps.STANDALONE), [], HOW)
        self.assertEqual(pt.gone(found, no), [], '\nThese rows of tests/not_prompts.json name nothing any more: delete '
                                                 'or rename them.')

    def test_a_new_one_is_found(self):
        """However it is put together, in a file with a text file or without one, in JSON and in a hook."""
        src = {'src/brickyard/x.py':
               '"""A docstring that is long enough to be a sentence."""\n'
               'import os  # a comment that is long enough to be a sentence\n'
               'def new(i):\n    return f"{i}: hand the result in as one file of fields first"\n'
               'class C:\n    HINT = "wait for the user to answer " "this question first"\n'
               '    def glued(self, a):\n        return "you hold " + a + ", go on with " + "that card"\n'
               'def quiet():\n    """Says nothing to anybody at all, this function."""\n    return "git", "a b"\n'
               'def label():\n    return "the console shows this line to the user"\n'
               'def both():\n    log("this line goes to the log of the daemon")  # not-prompt: the log\n'
               '    raise ValueError("do not close this card before its children are done")\n',
               'prompts/brickyard/x.prompts.md': '@@ no\nclass: wish\nwatch: [#new]\n\nwait\n',
               'src/brickyard/f.json': json.dumps({'a': {'x-brief': 'what you did and what you saw', 'type': 'object'}}),
               'src/brickyard/page.py': 'A = "the settings page shows this to the user"\n',
               'adapters/v/hook.py': 'print("先把这一步的结果写在看板上再继续")\n',
               '.githooks/pre-x': 'echo "name the card of this commit in its subject"\n'}
        no = {'src/brickyard/x.py#label': 'the user', 'src/brickyard/page.py': 'the user', 'src/brickyard/x.py#away': 'x'}
        with tempfile.TemporaryDirectory() as tmp:
            for rel, text in src.items():
                p = os.path.join(tmp, *rel.split('/'))
                os.makedirs(os.path.dirname(p), exist_ok=True)
                with open(p, 'w', encoding='utf-8') as fh:
                    fh.write(text)
            found = pt.written(tmp)
            self.assertEqual([x.partition(': ')[0] for x in pt.left_in(found, no)],
                             ['.githooks/pre-x:1 (module)', 'adapters/v/hook.py:1 (module)', 'src/brickyard/f.json:0 a',
                              'src/brickyard/x.py:4 new', 'src/brickyard/x.py:6 C.HINT', 'src/brickyard/x.py:8 C.glued',
                              'src/brickyard/x.py:16 both'])
            self.assertEqual(pt.gone(found, no), ['src/brickyard/x.py#away'])


class ReadWhenUsed(unittest.TestCase):
    maxDiff = None
    # they load the words themselves and read them again when the package changes
    LOADERS = ('src/brickyard/actionrules/__init__.py', 'src/brickyard/result_schema.py')

    def test_no_text_is_taken_at_import(self):
        src = {}
        for rel in ps.files(ROOT, '.py'):
            if rel.startswith(('src/brickyard/', 'adapters/')):
                with open(os.path.join(ROOT, *rel.split('/')), encoding='utf-8') as fh:
                    src[rel] = fh.read()
        self.assertIn('src/brickyard/daemon/briefs.py', src)
        self.assertEqual(pt.fixed_at_import(src, self.LOADERS), [], '\nThe daemon and the console would keep these words after they '
                         'change: call TEXT(...) where they are used, or make the constant a function.')

    def test_a_new_one_is_found(self):
        a = ('TEXT = texts(__file__)\n'
             'A = TEXT("a")\n'
             'B = {"k": ("x", TEXT("b"))}\n'
             'class C:\n    D = TEXT("d")\n    def m(self, x=TEXT("m")):\n        return TEXT("in")\n'
             'def fine():\n    return TEXT("f")\n'
             'def through():\n    return fine()\n'
             'E = through()\n'
             'F = lambda: TEXT("later")\n'
             'if __name__ == "__main__":\n    fine()\n')
        b = 'from . import a, actionrules\nG = a.fine()\nH = actionrules.RULES["x"]["body"]\nI = a.fine\n'
        self.assertEqual([x.partition(' ')[0] for x in pt.fixed_at_import({'p/a.py': a, 'p/b.py': b})],
                         ['p/a.py:2', 'p/a.py:3', 'p/a.py:5', 'p/a.py:6', 'p/a.py:12', 'p/b.py:2', 'p/b.py:3'])


if __name__ == '__main__':
    unittest.main()
