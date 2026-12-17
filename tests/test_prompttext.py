"""R17242 (R17209-8): the text files that hold the words the program gives an instance (prompttext.py)."""
import os
import subprocess
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, 'src'))

from brickyard import promptscan as ps, prompttext as pt  # noqa: E402

FILE = """For whoever edits this.

@@ no
class: interface
watch: [#f]

{i}: wait for the user{if why} ({why}){end}

@@ two.parts
class:
  - wish: never push
  - interface: the rest
watch: [#f, brickyard:src/brickyard/y.py]

Never push.

  {"a": {"b": 1}} and {{i}}{_}
"""


class Reader(unittest.TestCase):
    def test_sections(self):
        s = pt.parse(FILE)
        self.assertEqual(list(s), ['no', 'two.parts'])
        self.assertEqual(s['two.parts'].cls, ['wish: never push', 'interface: the rest'])
        self.assertEqual(s['no'].body, '{i}: wait for the user{if why} ({why}){end}')
        self.assertEqual(pt.fill(s['two.parts'].body, {}), 'Never push.\n\n  {"a": {"b": 1}} and {i} ')
        self.assertEqual(pt.names(s['no'].body), {'i', 'why'})
        self.assertEqual(pt.names(s['two.parts'].body), set())
        for bad in (FILE + '@@ no\nclass: wish\n\nagain\n', '@@ x\n\nno head\n'):
            self.assertRaises(ValueError, pt.parse, bad)

    def test_fill(self):
        def f(body, **v):
            return pt.fill(body, v)
        self.assertEqual(f('{a}{if b} and {b}{end}', a=1, b=''), '1')
        self.assertEqual(f('{a}{if b} and {b}{end}', a=None, b='{a}'), 'None and {a}')      # a value is never read
        self.assertEqual(f('{if a}x{if no b}y{end}z{end}{if no a}-{end}', a=1, b=0), 'xyz')
        self.assertEqual(f('{if a}x{if no b}y{end}z{end}{if no a}-{end}', a=0, b=0), '-')
        self.assertEqual(f('{nl}a{_}'), '\na ')
        self.assertRaises(KeyError, f, '{gone}')

    def test_shell_words(self):
        """Any wording stays words in a hook script (gitserve.hook_text, memberhome.pre_push); only the named variable is
        one."""
        self.assertEqual(pt.shell_words('not $ref, or ab/<id> (x)', 'ref'), 'not $ref, or ab/<id> (x)')
        self.assertEqual(pt.shell_words('$refs ${ref} $(a) `b` "c" \\', 'ref'),
                         '\\$refs \\${ref} \\$(a) \\`b\\` \\"c\\" \\\\')
        self.assertEqual(pt.shell_words('$ref'), '\\$ref')
        with tempfile.TemporaryDirectory() as tmp:
            text = '''it's "; touch a; echo " $(touch b) `touch c` $HOME ${ref} $refs & | > d; $ref'''
            hook = os.path.join(tmp, 'hook')
            with open(hook, 'w', encoding='utf-8', newline='\n') as fh:
                fh.write(f'ref=\'$(touch e)"\'\nprintf %s "{pt.shell_words(text, "ref")}"\n')
            # git runs a hook with its own sh, on Windows too: `git -c alias` finds that one
            p = subprocess.run(['git', '-c', 'alias.run=!sh ./hook', 'run'], cwd=tmp, capture_output=True, text=True,
                               env=dict(os.environ, GIT_CEILING_DIRECTORIES=os.path.dirname(tmp)))
            self.assertEqual((p.stdout, p.stderr), (text[:-4] + '$(touch e)"', ''))
            self.assertEqual(os.listdir(tmp), ['hook'])

    def test_units(self):
        """The review of the prompts sees each section, with its class, its function and the rest it depends on."""
        with tempfile.TemporaryDirectory() as tmp:
            d = {'x.py': os.path.join(tmp, 'src', 'brickyard'), 'x.prompts.md': os.path.join(tmp, 'prompts', 'brickyard')}
            for n, t in (('x.py', 'def f(i, why):\n    return TEXT("no", i=i, why=why)\n'), ('x.prompts.md', FILE)):
                os.makedirs(d[n])
                with open(os.path.join(d[n], n), 'w', encoding='utf-8') as fh:
                    fh.write(t)
            rel = 'src/brickyard/x.py'
            u = ps.units(tmp)['prompts/brickyard/x.prompts.md#two.parts']
            self.assertEqual((u.own, u.watch), ([f'brickyard:{rel}#f'], ['brickyard:src/brickyard/y.py']))
            self.assertEqual(u.classes, [('wish', 'never push'), ('interface', 'the rest')])


if __name__ == '__main__':
    unittest.main()
