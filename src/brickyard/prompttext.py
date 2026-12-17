"""R17242 (R17209-8): the words the program gives an instance are in a text file of their own, not in the program file.

`src/brickyard/causegate.py` has `prompts/brickyard/causegate.prompts.md` (a .json file of the same stem shares it; an
adapter's is under prompts/adapters/). The running program reads it from the prompt pack made of that folder
(promptpack.py, R18242). It names a section and gives its values, nothing else:

    from .prompttext import texts
    TEXT = texts(__file__)
    ...
    return TEXT('refusal', i=i, path=path, hint=hint)

The text file: anything before the first section is for whoever edits it, then one section per text:

    @@ refusal
    class: interface
    watch: ["#refusal", "brickyard:src/brickyard/board.py#Board.record_cause"]

    [brickyard cause gate] {i} has no cause on record{if hint} ({hint}){end}, so ...

  class   what kind of text it is (promptclass.py): called up by a new model unless all of it is `interface`
  watch   the code it depends on, as in a RULE.md; `#<symbol>` is that symbol of the program file itself. At least
          the function that gives the text. A change there calls the text up for review (control/memreview.py)
  body    after the first blank line, as it is written: line breaks are line breaks (so a paragraph is one long
          line); blank lines at its two ends do not count
    {name}                    the value the program gives (`str()` of it)
    {if name}...{end}         kept when that value is true; `{if no name}` when it is not; may nest
    {{name}}                  the literal `{name}`; any other brace is itself (`{"a": 1}`)
    {_}  {nl}                 a space, a line break, where one would be lost at an end of the body

Words a shell script echoes go into it as "{shell_words(TEXT('name'), 'ref')}": see there.

What checks it: tests/test_promptscan.py (each section has a class, its watch names code that is there, the program
gives every value the text names, no section is unused) and that no text for an instance is written in the program: a
sentence there fails it unless tests/not_prompts.json or a `# not-prompt: <who reads it>` comment says who reads it.
Looked up at every call (R18242), so a new pack counts from the next text on: never keep what TEXT gave in a module-level
name."""
import os
import re
from collections import namedtuple

from .frontmatter import front_matter

EXT = '.prompts.md'
Section = namedtuple('Section', 'name cls watch body')      # cls, watch: as front_matter gives them (None: no line)

_HEAD_RE = re.compile(r'^@@ ([A-Za-z_][\w.-]*)[ \t]*$', re.M)
_IF_RE = re.compile(r'\{if (no )?([A-Za-z_]\w*)\}((?:(?!\{if (?:no )?[A-Za-z_]\w*\}).)*?)\{end\}', re.S)
_VALUE_RE = re.compile(r'\{(\{[A-Za-z_]\w*\})\}|\{([A-Za-z_]\w*)\}')
EDGES = {'_': ' ', 'nl': '\n'}


def rel_of(program):
    """The text file of a program file, both as paths in the repository: src/brickyard/x.py ->
    prompts/brickyard/x.prompts.md, adapters/v/y.py -> prompts/adapters/v/y.prompts.md; a tool that runs by itself
    (tools/) is no part of the program and has it next to it."""
    stem = os.path.splitext(program)[0] + EXT
    return 'prompts/' + stem.removeprefix('src/') if stem.startswith(('src/', 'adapters/')) else stem


def program_rel(rel):
    """The other way round, without its ending (.py or .json)."""
    stem = rel[:-len(EXT)]
    if not stem.startswith('prompts/'):
        return stem
    stem = stem.removeprefix('prompts/')
    return stem if stem.startswith('adapters/') else 'src/' + stem


def parse(source):
    """-> {name: Section} of a text file's content. ValueError: the same name twice, or a section without a head."""
    out, heads = {}, list(_HEAD_RE.finditer(source))
    for m, nxt in zip(heads, heads[1:] + [None]):
        name = m.group(1)
        head, _, body = source[m.end():nxt.start() if nxt else len(source)].lstrip('\n').partition('\n\n')
        fm = front_matter(f'---\n{head}\n---')
        if name in out or not fm:
            raise ValueError(f'prompt section `{name}`: ' + ('there twice' if name in out else 'no `class:` line'))
        out[name] = Section(name, fm.get('class'), fm.get('watch'), body.strip('\n'))
    return out


def fill(body, values):
    """The text of a section's body for these values."""
    while True:
        new = _IF_RE.sub(lambda m: m.group(3) if bool(values[m.group(2)]) is not bool(m.group(1)) else '', body)
        if new == body:
            break
        body = new

    def value(m):
        if m.group(1):
            return m.group(1)
        k = m.group(2)
        return EDGES[k] if k in EDGES else str(values[k])
    return _VALUE_RE.sub(value, body)


def names(body):
    """-> the names of the values a body asks for."""
    return {m.group(2) for m in _IF_RE.finditer(body)} | set(re.findall(r'\{if (?:no )?([A-Za-z_]\w*)\}', body)) \
        | {m.group(2) for m in _VALUE_RE.finditer(body) if m.group(2)} - set(EDGES) - {'end'}


def texts(program):
    """-> TEXT(name, **values), the sections of the text file of `program` (its `__file__`) as the prompt pack has them
    at the call; TEXT.sections() -> all of them. An adapter from outside this repository keeps its file next to it."""
    from . import promptpack
    at = os.path.abspath(program)
    own = os.path.splitext(at)[0] + EXT
    if os.path.isfile(own) or not promptpack.ROOT:
        def sections():
            with open(own, encoding='utf-8') as fh:
                return parse(fh.read())
    else:
        rel = rel_of(os.path.relpath(at, promptpack.ROOT).replace(os.sep, '/')).removeprefix('prompts/')

        def sections():
            return promptpack.current().sections(rel)

    def text(_name, **values):
        return fill(sections()[_name].body, values)
    text.sections = sections
    return text


def shell_words(text, *names):
    """`text` as it stands between double quotes in a shell script: `$<name>` of `names` is that variable of the script;
    any other `$`, a quote, a backtick or a backslash is itself, so no wording can become a command."""
    var = r'\$(?:%s)(?![A-Za-z0-9_])' % '|'.join(names) if names else r'(?!)'
    return re.sub(var + r'|["`$\\]', lambda m: m.group() if len(m.group()) > 1 else '\\' + m.group(), text)
