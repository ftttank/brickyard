"""What tests/test_promptscan.py looks for (R17242): text written in the program. Nobody can tell from the source who
reads a sentence, so every one found is taken as an instance's, which belongs in a text file (brickyard/prompttext.py),
unless someone wrote down that the user, the log or nobody reads it:

    not_prompts.json            {`<file>#<symbol>` or a whole `<file>`: who reads it}
    # not-prompt: <who>         on a line of the sentence, where an instance reads others of the same function

A sentence is MIN_WORDS words (is_prose): a shorter phrase is not found. Nor is one for an instance added to a symbol
or file not_prompts.json names."""
import ast
import io
import json
import os
import re
import tokenize

from brickyard.promptscan import MODULE, files

MIN_WORDS = 5
MIN_CJK = 8
_WORD_RE = re.compile(r"(?<![\w/.\\-])[A-Za-z][a-z']*(?![\w/\\(=-])")
_CJK_RE = re.compile(r'[一-鿿]')
_DEFS = (ast.FunctionDef, ast.AsyncFunctionDef)
NOT_PROMPT_RE = re.compile(r'#\s*not-prompt:\s*\S')
LIST = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'not_prompts.json')


def not_prompts():
    with open(LIST, encoding='utf-8') as fh:
        return json.load(fh)


def is_prose(s):
    """A sentence or a good part of one: MIN_WORDS plain words (no paths, flags, calls), or MIN_CJK CJK characters."""
    return len(_WORD_RE.findall(s)) >= MIN_WORDS and ' ' in s.strip() or len(_CJK_RE.findall(s)) >= MIN_CJK


def _is_literal(n):
    """Is `n` a string literal node (an f-string too)?"""
    return isinstance(n, ast.JoinedStr) or isinstance(n, ast.Constant) and isinstance(n.value, str)


def _joined(node):
    """The text of a string literal node, `{}` where an f-string puts a value in."""
    if isinstance(node, ast.Constant):
        return node.value
    return ''.join(v.value if isinstance(v, ast.Constant) else '{}' for v in node.values)


def _doc_ids(tree):
    """ids of the nodes that are docstrings (any bare string statement: it does nothing)."""
    return {id(n.value) for n in ast.walk(tree) if isinstance(n, ast.Expr) and isinstance(n.value, ast.Constant)}


def _glued(n):
    """The text of an `a + b + ...`: its literals in source order."""
    if isinstance(n, ast.BinOp) and isinstance(n.op, ast.Add):
        return _glued(n.left) + _glued(n.right)
    return _joined(n) if _is_literal(n) else ''.join(_glued(c) for c in ast.iter_child_nodes(n))


def _symbols(body, prefix=''):
    """-> [(symbol, node)] of a module's or class's statements."""
    for st in body:
        if isinstance(st, _DEFS):
            yield prefix + st.name, st
        elif isinstance(st, ast.ClassDef):
            yield from _symbols(st.body, f'{prefix}{st.name}.')
        else:
            targets = st.targets if isinstance(st, ast.Assign) else \
                [st.target] if isinstance(st, (ast.AnnAssign, ast.AugAssign)) else []
            names = [t.id for t in targets if isinstance(t, ast.Name)]
            yield (prefix + names[0] if names else prefix.rstrip('.') or MODULE), st


def _python(source):
    """-> [(symbol, line, text)] of the prose of a Python file that no `# not-prompt:` comment is on."""
    tree = ast.parse(source)
    skip, out = _doc_ids(tree), []
    marked = {t.start[0] for t in tokenize.generate_tokens(io.StringIO(source).readline)
              if t.type == tokenize.COMMENT and NOT_PROMPT_RE.search(t.string)}
    for sym, top in _symbols(tree.body):
        inner = {id(v) for n in ast.walk(top) if isinstance(n, ast.JoinedStr) for v in n.values}
        for n in ast.walk(top):
            if id(n) in skip or id(n) in inner:
                continue
            # a sentence put together with `+` from pieces too short to tell by themselves
            said = _joined(n) if _is_literal(n) else _glued(n) if isinstance(n, ast.BinOp) else ''
            if is_prose(said):
                inner |= {id(c) for c in ast.walk(n)}           # its pieces are said with it
                if not marked & set(range(n.lineno, n.end_lineno + 1)):
                    out.append((sym, n.lineno, said))
    return out


def _json(source):
    """-> [(dotted key of the object it is in, 0, text)] of the prose of a JSON file."""
    out = []

    def walk(v, path, own):
        if isinstance(v, str) and is_prose(v):
            out.append(('.'.join(own) or MODULE, 0, v))
        for k, x in v.items() if isinstance(v, dict) else enumerate(v) if isinstance(v, list) else ():
            walk(x, path + [str(k)], path)
    walk(json.loads(source), [], [])
    return out


def written(root):
    """-> {file: [(symbol, line, text)]} of all prose in the program files of this checkout: every Python and JSON file
    and git hook under promptscan.SOURCES. (A file that does not parse raises.)"""
    out = {}
    for rel in files(root, ''):
        hook = rel.startswith('.githooks/')
        if hook or rel.endswith(('.py', '.json')):
            with open(os.path.join(root, *rel.split('/')), encoding='utf-8') as fh:
                src = fh.read()
            got = ([(MODULE, 1, src)] if is_prose(src) else []) if hook else \
                _json(src) if rel.endswith('.json') else _python(src)
            if got:
                out[rel] = got
    return out


def left_in(found, no, standalone=()):
    """-> [`<file>:<line> <symbol>: <text>`] of what `written` found that is neither in `no` (not_prompts) nor in a file
    of `standalone`."""
    return [f'{rel}:{line} {sym}: {said[:60]!r}' for rel, rows in found.items() if rel not in no and rel not in standalone
            for sym, line, said in rows if f'{rel}#{sym}' not in no]


def gone(found, no):
    """-> the rows of `no` that name nothing any more."""
    return sorted(set(no) - set(found) - {f'{rel}#{sym}' for rel, rows in found.items() for sym, _, _ in rows})


def calls(source, name='TEXT'):
    """-> [(section or None when it is no plain string, the values' names, line)] of the TEXT(...) calls of a program
    file."""
    out = []
    for n in ast.walk(ast.parse(source)):
        if isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and n.func.id == name:
            a = n.args[0] if len(n.args) == 1 else None
            sec = a.value if isinstance(a, ast.Constant) and isinstance(a.value, str) else None
            out.append((sec, {k.arg for k in n.keywords}, n.lineno))
    return out


_RULE_TEXT = ('RULES', 'TOPICS', 'HEADS')          # actionrules: the rules' words, read again when the package changes


def _run_on_import(node):
    """The nodes under `node` that run when the module is imported: not a function's or lambda's body (its defaults and
    decorators do), nor what is under `if __name__ == '__main__'`."""
    if isinstance(node, ast.If) and '__name__' in ast.dump(node.test):
        return
    yield node
    if isinstance(node, _DEFS + (ast.Lambda,)):
        below = [*node.args.defaults, *(d for d in node.args.kw_defaults if d), *getattr(node, 'decorator_list', ())]
    else:
        below = ast.iter_child_nodes(node)
    for c in below:
        yield from _run_on_import(c)


def _called(node):
    """-> (module or None, function) of a call of `f(...)` or `module.f(...)`, else None."""
    f = node.func if isinstance(node, ast.Call) else None
    if isinstance(f, ast.Name):
        return None, f.id
    return (f.value.id, f.attr) if isinstance(f, ast.Attribute) and isinstance(f.value, ast.Name) else None


def _givers(tree):
    """The module's functions that call TEXT or read the rules, themselves or through another one of the module."""
    uses = {st.name: {n.id for n in ast.walk(st) if isinstance(n, ast.Name)}
            for st in tree.body if isinstance(st, _DEFS)}
    out = {'TEXT', *_RULE_TEXT}
    while True:
        new = {f for f, names in uses.items() if names & out} - out
        if not new:
            return out
        out |= new


def fixed_at_import(sources, loaders=()):
    """-> [`<file>:<line> <code>`] of the words for an instance that the files ({path: source}) take while they are
    imported: a TEXT(...) call, a call of a function that makes one, a rule's words out of actionrules. A process that
    stays up keeps such a copy when the words change (R18254). `loaders`: files read for their functions, not checked."""
    trees = {rel: ast.parse(src) for rel, src in sources.items()}
    givers = {rel: _givers(t) for rel, t in trees.items()}
    by_module = {}
    for rel, names in givers.items():
        by_module.setdefault(os.path.splitext(os.path.basename(rel))[0], set()).update(names)
    out = []
    for rel, tree in ((r, t) for r, t in trees.items() if r not in loaders):
        for n in _run_on_import(tree):
            c = _called(n)
            if c and c[1] in (by_module.get(c[0], ()) if c[0] else givers[rel]) \
                    or isinstance(n, ast.Attribute) and n.attr in _RULE_TEXT:
                out.append(f'{rel}:{n.lineno} {ast.unparse(n)[:60]}')
    return out
