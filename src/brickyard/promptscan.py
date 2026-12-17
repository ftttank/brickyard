"""R16904 (R16888-8, R16888-9): the prompts in the program, one by one, for the review of the prompts
(control/memreview.py) and `ab plan prompts`.

A prompt is any text an instance reads: what a rule says (actionrules/, its own files), and, here, what the program
gives it: refusals, the bodies of cards the program posts, the brief's joined sentences, hook output, what the result
fields say of themselves. R17242 (R17209-8): those words are in text files (prompttext.py: `<file>.prompts.md` under
prompts/, R18242), none in the program. units() is therefore the sections of those files, `<text file>#<section>`, each with
the code it depends on (`watch:`) and its class.

STANDALONE is the one exception: a script that runs by itself and cannot read a text file.

That no text for an instance is written in the program again is a test's to say (tests/test_promptscan.py; what it
looks for: tests/program_texts.py)."""
import os
from collections import namedtuple

from . import knowledge as kn
from . import promptclass, promptpack, prompttext

SOURCES = ('src/brickyard', 'adapters', 'tools', '.githooks')
TEXTS = (promptpack.FOLDER, 'tools')
ENGINE = 'brickyard'         # this repository's name in a `watch:`, for every family
SKIP_DIRS = ('__pycache__', 'static', 'node_modules')
MODULE = '(module)'          # the symbol of a whole script
# file -> (the code its words depend on, its class)
STANDALONE = {'.githooks/commit-msg': (['brickyard:src/brickyard/rewind.py#collect',
                                        'brickyard:src/brickyard/gittrack.py'], 'interface')}

# own: the symbols of the program file that give the text; watch: the rest of the code it depends on; classes: promptclass
Unit = namedtuple('Unit', 'name text watch own classes', defaults=((), None))


def files(root, ext, tops=SOURCES):
    """-> the repo-relative paths under `tops` that end with `ext` (a string or a tuple), sorted."""
    out = []
    for top in tops:
        for d, dirs, names in os.walk(os.path.join(root, *top.split('/'))):
            dirs[:] = [x for x in dirs if x not in SKIP_DIRS]
            rel = os.path.relpath(d, root).replace('\\', '/')
            out += [f'{rel}/{n}' for n in names if n.endswith(ext)]
    return sorted(out)


def units(root):
    """-> {name: Unit}: the prompts in the program of this checkout."""
    out = {}
    for rel in files(root, prompttext.EXT, TEXTS):
        out.update(sections(root, rel))
    for rel, (watch, cls) in STANDALONE.items():
        try:
            with open(os.path.join(root, *rel.split('/')), encoding='utf-8') as fh:
                out[f'{rel}#{MODULE}'] = Unit(f'{rel}#{MODULE}', fh.read(), watch, (), promptclass.read(cls))
        except OSError:
            pass
    return out


def sections(root, rel):
    """-> {`<text file>#<section>`: Unit} of the text file `rel`; {} for one that cannot be read or parsed."""
    try:
        with open(os.path.join(root, *rel.split('/')), encoding='utf-8') as fh:
            secs = prompttext.parse(fh.read())
    except (OSError, ValueError):
        return {}
    out, program = {}, program_of(root, rel)
    for s in secs.values():
        watch = kn.as_list(s.watch)
        own = [f'{ENGINE}:{program}{w}' for w in watch if w.startswith('#')]
        out[f'{rel}#{s.name}'] = Unit(f'{rel}#{s.name}', s.body, [w for w in watch if not w.startswith('#')], own,
                                      promptclass.read(s.cls))
    return out


def program_of(root, rel):
    """The program file a text file belongs to (a .json file only where there is no .py)."""
    stem = prompttext.program_rel(rel)
    return stem + ('.py' if os.path.isfile(os.path.join(root, *(stem + '.py').split('/'))) else '.json')
