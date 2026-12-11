"""`ab code map`: a live, generated code map so an instance can find the right files before it starts reading
code (R2802). Never hand-written, never stored in knowledge/ (which would go stale): every run reads the code
as it is now.

    ab code map [<repo>:<path|dir>] [--grep <word>] [--plan-dir DIR]

- No target: an overview of the default repo's source tree (one line per file: path, line count, first
  sentence of the module docstring / top comment / title). The whole of brickyard fits in a few KB.
- A directory target: the overview of that directory (recursive).
- A file target: that file's overview line, then its top-level class/def with line numbers and the first
  sentence of each docstring.
- --grep <word>: keep only files/symbols whose path, docstring or symbol name contains the word
  (case-insensitive), and show the matching symbols (as a file target does).

Repo names and paths reuse the knowledge anchors' repo map (policy.json `repos` / `worktrees`). When the
instance runs in its own git worktree (AB_WORKTREE / AB_WORKTREE_REPO), that repo reads from the worktree, so
the map reflects the code the instance is actually editing.
"""
import argparse
import ast
import os
import re
import sys

from . import knowledge as kn

CODE_EXT = ('.py', '.js', '.mjs', '.ts', '.jsx', '.tsx', '.md')
SKIP_DIRS = {'.git', '__pycache__', '.pytest_cache', 'node_modules', '.mypy_cache', '.ruff_cache',
             'dist', 'build', '.venv', 'venv', '_scratch', '.planning', 'egg-info'}
DESC_MAX = 120


def _first_sentence(text, limit=DESC_MAX):
    """First sentence / first paragraph of a docstring or comment, on one line, truncated."""
    if not text:
        return ''
    text = text.strip()
    para = re.split(r'\n\s*\n', text, maxsplit=1)[0]   # first paragraph
    para = ' '.join(para.split())                      # collapse whitespace / newlines
    m = re.search(r'(?<=[.!?。！？])\s', para)          # end of the first sentence
    if m:
        para = para[:m.start()]
    return para[:limit - 1] + '…' if len(para) > limit else para


def _py_module_doc(src):
    try:
        return ast.get_docstring(ast.parse(src)) or ''
    except (SyntaxError, ValueError):
        return ''


def _top_comment(src):
    """Opening comment block / title of a non-Python file."""
    lines = src.splitlines()
    i = 0
    while i < len(lines) and not lines[i].strip():
        i += 1
    out = []
    for ln in lines[i:]:
        s = ln.strip()
        if s.startswith('//'):
            out.append(s.lstrip('/').strip())
        elif s.startswith(('#', '# ')):              # .md heading or shell-style comment
            out.append(s.lstrip('#').strip())
        elif s.startswith(('/*', '*', '*/')):
            out.append(s.lstrip('/*').rstrip('*/').strip())
        elif not out and s:
            out.append(s)                            # first real line (e.g. a title without a '#')
            break
        else:
            break
    return _first_sentence('\n'.join(out))


def _doc_of(path, src):
    if path.endswith('.py'):
        return _first_sentence(_py_module_doc(src))
    return _top_comment(src)


_JS_SYM = re.compile(r'^(?:export\s+)?(?:default\s+)?(?:async\s+)?'
                     r'(function\s+(?P<fn>\w+)|class\s+(?P<cls>\w+)|'
                     r'(?:const|let|var)\s+(?P<var>\w+)\s*=)')


def _symbols(path, src):
    """-> [(lineno, signature, first sentence of docstring)] of top-level definitions."""
    out = []
    if path.endswith('.py'):
        try:
            tree = ast.parse(src)
        except (SyntaxError, ValueError):
            return out
        for node in tree.body:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                kind = 'class' if isinstance(node, ast.ClassDef) else 'def'
                sig = f'{kind} {node.name}'
                if not isinstance(node, ast.ClassDef):
                    args = [a.arg for a in node.args.args]
                    if node.args.vararg:
                        args.append('*' + node.args.vararg.arg)
                    if node.args.kwarg:
                        args.append('**' + node.args.kwarg.arg)
                    sig = f'{kind} {node.name}({", ".join(args)})'
                out.append((node.lineno, sig, _first_sentence(ast.get_docstring(node) or '')))
        return out
    for i, ln in enumerate(src.splitlines(), 1):
        m = _JS_SYM.match(ln.strip())
        if m:
            name = m.group('fn') or m.group('cls') or m.group('var')
            kind = 'class' if m.group('cls') else 'def'
            out.append((i, f'{kind} {name}', ''))
    return out


_DEFS = (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)


def _qualnames(tree):
    """-> {id(def/class node): dotted path of the defs/classes around it, e.g. 'B.m'} (R14001)."""
    qual = {}

    def visit(node, prefix):
        for child in ast.iter_child_nodes(node):
            if isinstance(child, _DEFS):
                q = f'{prefix}.{child.name}' if prefix else child.name
                qual[id(child)] = q
                visit(child, q)
            else:
                visit(child, prefix)

    visit(tree, '')
    return qual


def symbol_blocks(path, src):
    """R1488: -> {name: source text} of every symbol in a file (for knowledge staleness by `path#symbol`), first hit
    wins. Python: each def/class (any depth, outermost first) or module-level assignment, lineno..end_lineno. Other
    files: from the top-level line _symbols finds to the next top-level symbol.
    R3634: one parse per file version; knowstale asks it for many symbols of the same core.py.
    R14001: a nested def/class is also keyed by its dotted path ('B.m', 'B.Inner.m'), so an anchor `file#B.m` gets
    B's m even when an earlier class A has an m too (the bare 'm' still means the first one)."""
    out = {}
    if src is None:
        return out
    lines = src.splitlines()
    if path.endswith('.py'):
        try:
            tree = ast.parse(src)
        except (SyntaxError, ValueError):
            return out
        top = {id(n) for n in tree.body}
        qual = _qualnames(tree)
        for node in ast.walk(tree):
            names = []
            if isinstance(node, _DEFS):
                names = [node.name] + ([qual[id(node)]] if qual[id(node)] != node.name else [])
            elif isinstance(node, (ast.Assign, ast.AnnAssign)) and id(node) in top:
                targets = node.targets if isinstance(node, ast.Assign) else [node.target]
                names = [t.id for t in targets if isinstance(t, ast.Name)]
            for nm in names:
                if nm not in out:
                    start = min([node.lineno] + [d.lineno for d in getattr(node, 'decorator_list', [])])
                    out[nm] = '\n'.join(lines[start - 1:node.end_lineno])
        return out
    tops = [i for i, ln in enumerate(lines, 1) if ln[:1] not in (' ', '\t') and _JS_SYM.match(ln.strip())]
    for k, i in enumerate(tops):
        m = _JS_SYM.match(lines[i - 1].strip())
        nm = m.group('fn') or m.group('cls') or m.group('var')
        if nm not in out:
            end = tops[k + 1] - 1 if k + 1 < len(tops) else len(lines)
            out[nm] = '\n'.join(lines[i - 1:end])
    return out


def _read(path):
    try:
        with open(path, encoding='utf-8', errors='replace') as fh:
            return fh.read()
    except OSError:
        return None


def _iter_files(root):
    """Code files under root (recursive), skipping noise dirs; -> sorted relative POSIX paths."""
    out = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(d for d in dirnames if d not in SKIP_DIRS and not d.startswith('.'))
        for n in sorted(filenames):
            if n.endswith(CODE_EXT):
                rel = os.path.relpath(os.path.join(dirpath, n), root).replace('\\', '/')
                out.append(rel)
    return sorted(out)


def resolve_plan_dir(explicit=None):
    """Plan dir from --plan-dir, else AB_PLAN_DIR / AB_FAMILY_DIR, else the parent of AB_BOARD."""
    if explicit:
        return explicit
    for k in ('AB_PLAN_DIR', 'AB_FAMILY_DIR'):
        v = os.environ.get(k)
        if v:
            return v
    b = os.environ.get('AB_BOARD')
    if b and os.path.basename(os.path.normpath(b)) == '_board':
        return os.path.dirname(os.path.normpath(b))
    return None


def repo_map(plan_dir):
    """kn.repos (policy.json) with the instance's own worktree substituted for its source repo (R261)."""
    m = kn.repos(plan_dir) if plan_dir else {}
    wt, wt_repo = os.environ.get('AB_WORKTREE'), os.environ.get('AB_WORKTREE_REPO')
    if wt and wt_repo and os.path.isdir(wt):
        name = os.path.basename(os.path.normpath(wt_repo))
        m = dict(m)
        m[name] = os.path.abspath(wt)
    return m


def _default_repo(rmap):
    """The repo a bare `ab code map` describes: the instance's worktree repo, else the only mapped repo."""
    wt_repo = os.environ.get('AB_WORKTREE_REPO')
    if wt_repo:
        name = os.path.basename(os.path.normpath(wt_repo))
        if name in rmap:
            return name
    return next(iter(rmap)) if len(rmap) == 1 else None


def _split_target(target, rmap):
    """'<repo>:<path>' / '<repo>' / '<path>' -> (repo name, relative path) or (None, reason)."""
    repo, sep, path = target.partition(':')
    if sep and re.match(r'^[A-Za-z]:[\\/]', target):   # a Windows drive, not a repo prefix
        repo, sep, path = '', '', target
    if not sep:
        if target in rmap:                             # bare repo name
            return target, ''
        return None, ('path')                          # a bare path -> default repo
    if repo not in rmap:
        return None, (f"unknown repo '{repo}'. Known: {', '.join(sorted(rmap)) or '(none)'}")
    return repo, path.strip().lstrip('/')


def render(rmap, target=None, grep=None):
    """-> (text, exit code). Pure (takes the repo map), so tests can drive it directly."""
    if not rmap:
        return ('ab code map: no code repos (policy.json `repos`/`worktrees`, or AB_WORKTREE); '
                'pass --plan-dir or run inside a plan family.'), 2
    if target is None:
        repo = _default_repo(rmap)
        if not repo:
            return (f'ab code map: name a repo: {", ".join(sorted(rmap))} (e.g. `ab code map {sorted(rmap)[0]}`).'), 2
        rel = ''
    else:
        repo, rel = _split_target(target, rmap)
        if repo is None and rel == 'path':
            repo = _default_repo(rmap)
            if not repo:
                return (f'ab code map: no default repo for path "{target}"; prefix it with a repo: '
                        f'{", ".join(sorted(rmap))}.'), 2
            rel = target.strip().lstrip('/')
        elif repo is None:
            return f'ab code map: {rel}', 2
    root = rmap[repo]
    full = os.path.join(root, rel) if rel else root
    if not os.path.exists(full):
        # bare overview default: fall back to src/ when the repo has one
        if not rel and os.path.isdir(os.path.join(root, 'src')):
            full, rel = os.path.join(root, 'src'), 'src'
        else:
            return f'ab code map: {repo}:{rel} does not exist under {root}', 2
    if not rel and os.path.isdir(os.path.join(full, 'src')):
        full, rel = os.path.join(full, 'src'), 'src'   # default overview = the src/ tree
    g = grep.lower() if grep else None
    lines = []
    if os.path.isfile(full):
        lines += _render_file(root, os.path.relpath(full, root).replace('\\', '/'), detail=True, grep=g)
    else:
        prefix = f'{repo}:{rel}' if rel else repo
        lines.append(f'# {prefix}  ({root})')
        for relpath in _iter_files(full):
            shown = f'{rel}/{relpath}' if rel else relpath
            lines += _render_file(root, shown, detail=bool(g), grep=g)
    body = '\n'.join(x for x in lines if x is not None)
    return (body or f'ab code map: nothing matched {("grep " + grep) if grep else target or repo}'), 0


def _render_file(root, relpath, detail, grep):
    """Lines for one file: the overview line and (detail) its top-level symbols. grep filters both."""
    src = _read(os.path.join(root, relpath))
    if src is None:
        return []
    doc = _doc_of(relpath, src)
    nlines = src.count('\n') + (1 if src and not src.endswith('\n') else 0)
    syms = _symbols(relpath, src) if detail else []
    if grep:
        hit_file = grep in relpath.lower() or grep in doc.lower()
        syms = [s for s in syms if grep in s[1].lower() or grep in (s[2] or '').lower()]
        if not hit_file and not syms:
            return []
    out = [f'{relpath}  {nlines}L' + (f'  {doc}' if doc else '')]
    for lineno, sig, sdoc in syms:
        out.append(f'  {lineno}: {sig}' + (f'  — {sdoc}' if sdoc else ''))
    return out


def main(argv):
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding='utf-8')
        except Exception:
            pass
    ap = argparse.ArgumentParser(prog='ab code', description='Live code map (ab code map).')
    sub = ap.add_subparsers(dest='cmd', required=True)
    m = sub.add_parser('map', help='print a generated map of the code')
    m.add_argument('target', nargs='?', help='<repo>:<path|dir>, a repo name, or a path (default: the repo overview)')
    m.add_argument('--grep', help='keep only files/symbols matching this word (shows symbols)')
    m.add_argument('--plan-dir', dest='plan_dir', help='the plan family dir (default: AB_PLAN_DIR / AB_FAMILY_DIR)')
    a = ap.parse_args(argv)
    rmap = repo_map(resolve_plan_dir(a.plan_dir))
    text, code = render(rmap, a.target, a.grep)
    print(text, file=sys.stderr if code else sys.stdout)
    return code
