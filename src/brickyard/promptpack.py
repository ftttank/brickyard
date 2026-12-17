"""R18242 (R18213-2): the prompt pack: every word the program gives an instance, apart from the program.

The program holds no prompt. Their source is the repository's folder `prompts/` (`prompts/brickyard/<file>.prompts.md`
and `prompts/brickyard/actionrules/<kind>/<topic>/RULE.md` for src/brickyard, `prompts/adapters/...` for adapters/). A
pack is made from that folder as a commit has it (build), checked (Pack.check) and put in place whole, as the one file
`<clone>/.promptpack/pack.json` (take). Every text is looked up in the pack at the moment it is used (current), so a
new pack counts from the next text on, with no restart and no install.

Who takes one, always when something happened, never by a clock:
  the owner's run copy       the merge train, as it lands base (release.follow), before the program files move
  no run copy                the train too, when this program runs from the checkout it lands on (landed)
  a member's clone           the executor, when the host says its code moved (memberhome), at once; the program itself
                             moves only with no card in hand
  a clone of a public repo   after an instance started, from its upstream branch (look_upstream), at most once per LOOK_S
  any of them                at the daemon's / executor's start (ensure), and a program newer than its pack makes the
                             pack of its own commit (current): a `git pull` by hand
There is no other download: git brings the commit, the pack is made on the machine.

Text and program that do not match: a card often changes both, and the words may name a command only the new program
has. So each text is in the pack in versions, newest first, each with the program it `needs`, as a commit number
(`git rev-list --count`, which only grows on a branch that only moves forward; the version in pyproject.toml never
moves). Worked out by build from the history, written by nobody:
  - changed by a card that changed program files too: needs the last commit of that card that did
  - changed by a card that changed only words: needs what the version before it needed
  - asks for a value, condition or key the version before did not: needs its own commit (the program had it by then)
  - taken away: an older program still gets it
A process gets the newest version it can use (Pack.usable), judged by the program it runs, not the one on disk: it
runs the commit it started on, or a later one when none of the files it loaded changed up to there.

A checkout nobody took a pack for (a worktree, a fresh clone) and the tests (AB_PROMPTS = a prompts/ folder) read the
folder itself, which is the pack's source (Folder). With neither there is nothing to work with: PackError says what is
missing. There is no built-in copy to fall back on (R18217)."""
import json
import os
import re
import subprocess
import sys
import threading
import time

from .prompttext import EXT, Section, parse

FOLDER = 'prompts'
STORE = os.path.join('.promptpack', 'pack.json')
ENV = 'AB_PROMPTS'              # a prompts/ folder to read instead (tests)
FORMAT = 1
WINDOW = 400                    # commits back a pack knows; a program older than that has to update first
LOOK_S = 600.0                  # look_upstream: at most one fetch per this many seconds (a burst of starts)
RULES = 'brickyard/actionrules/'
RULE_FILE = 'RULE.md'
CODE = ('src/', 'adapters/')    # the program: a commit that touches one of these changed it
PKG = os.path.dirname(os.path.abspath(__file__))
_CARD_RE = re.compile(r'(R\d+)\b')
_ASKS_RE = re.compile(r'\{[^{}\n]{1,60}\}')
_HOST_RE = re.compile(r'/git/[^/]+/code/?$')        # gitserve.remote_url: a board host's clone (memberhome takes it)


class PackError(Exception):
    """No prompt pack can be read or made."""


class TooOld(PackError):
    """The program is older than any the pack is for: it has to move first, and makes its own pack as it starts."""


def root_of(pkg=PKG):
    """The checkout the program at `pkg` runs from (<root>/src/brickyard), or None (installed without one)."""
    src = os.path.dirname(pkg)
    return os.path.dirname(src) if os.path.basename(src) == 'src' else None


ROOT = root_of()


# ------------------------------------------------------------------ git
def _git(root, *args, data=None, timeout=120, env=None):
    from .winproc import quiet_kw
    how = {'input': data} if data is not None else {'stdin': subprocess.DEVNULL}
    try:
        p = subprocess.run(['git', '-C', root, '-c', 'core.quotePath=off', *args], capture_output=True, timeout=timeout,
                           env=env, **how, **quiet_kw())
    except (OSError, subprocess.SubprocessError) as e:
        raise PackError(f'git {args[0]} in {root}: {e!r}') from None
    if p.returncode:
        raise PackError(f'git {args[0]} in {root}: {p.stderr.decode("utf-8", "replace").strip()[-300:]}')
    return p.stdout


def _line(root, *args):
    return _git(root, *args).decode('utf-8', 'replace').strip()


def _read(path):
    try:
        with open(path, encoding='utf-8') as fh:
            return fh.read()
    except OSError:
        return None


def head_sha(root):
    """The commit checked out at `root`, read from git's files (a hook asks at every call: no git process); None
    without one."""
    g = os.path.join(root, '.git')
    at = _read(g) if os.path.isfile(g) else None
    if at and at.startswith('gitdir:'):
        g = os.path.normpath(os.path.join(root, at[7:].strip()))
    head = (_read(os.path.join(g, 'HEAD')) or '').strip()
    if not head.startswith('ref:'):
        return head or None
    ref = head[4:].strip()
    common = os.path.normpath(os.path.join(g, (_read(os.path.join(g, 'commondir')) or '.').strip()))
    for d in (g, common):
        sha = (_read(os.path.join(d, *ref.split('/'))) or '').strip()
        if sha:
            return sha
    for ln in (_read(os.path.join(common, 'packed-refs')) or '').splitlines():
        if ln.endswith(' ' + ref):
            return ln.split(' ')[0]
    return None


PROGRAM = head_sha(ROOT) if ROOT else None      # the commit this process runs: its files are read as it starts


# ------------------------------------------------------------------ making one
def _units(rel, text):
    """-> {key: text} of one file of prompts/ (`rel` without the folder): a rule as it is, of a text file each section.
    ValueError when it cannot be parsed."""
    if rel.startswith(RULES) and rel.endswith('/' + RULE_FILE):
        return {rel: text}
    if rel.endswith(EXT):
        return {f'{rel}#{s.name}': s.body for s in parse(text).values()}
    return {}


def _asks(key, text):
    """What a text wants of the program: the values and conditions it names and, of a rule, its keys and triggers."""
    out = set(_ASKS_RE.findall(text))
    if key.endswith('/' + RULE_FILE):
        head = text.split('\n---', 1)[0]
        out |= set(re.findall(r'^([\w-]+):', head, re.M)) | set(re.findall(r'^(?:if|trigger):(?: .*|(?:\n[ \t]+-.*)+)', head, re.M))
    return out


def _blobs(root, names):
    """-> [text or None] of the `<commit>:<path>` names, read by one git process."""
    if not names:
        return []
    raw, out, at = _git(root, 'cat-file', '--batch', data=('\n'.join(names) + '\n').encode('utf-8')), [], 0
    for _ in names:
        end = raw.index(b'\n', at)
        f = raw[at:end].split(b' ')
        if f[-1] == b'missing':
            out.append(None)
            at = end + 1
            continue
        n = int(f[-1])
        out.append(raw[end + 1:end + 1 + n].decode('utf-8').replace('\r\n', '\n'))
        at = end + n + 2
    return out


def _history(root, tip):
    """-> [{sha, n, card, files}] of the first-parent history from `tip` back while it has prompts/, newest first."""
    raw = _git(root, 'log', '--first-parent', '-m', '--no-renames', '--name-only', f'-n{WINDOW}',
               '--format=%x01%H%x02%P%x02%s', tip).decode('utf-8', 'replace')
    rows = []
    for part in raw.split('\x01')[1:]:
        head, _, names = part.partition('\n')
        sha, parents, subject = head.split('\x02', 2)
        m = _CARD_RE.match(subject)
        rows.append({'sha': sha, 'parents': parents.split(), 'card': m.group(1) if m else sha,
                     'files': [x for x in names.splitlines() if x]})
    has = _git(root, 'cat-file', '--batch-check', data=''.join(f'{r["sha"]}:{FOLDER}/brickyard\n' for r in rows).encode())
    n, out = int(_line(root, 'rev-list', '--count', tip)), []
    for r, kind in zip(rows, has.decode('utf-8', 'replace').splitlines()):
        if not kind.endswith(tuple('0123456789')):      # `<name> missing`: before the prompts had their folder
            break
        out.append(dict(r, n=n))
        more = len(r['parents']) > 1
        n -= int(_line(root, 'rev-list', '--count', r['sha'], '^' + r['parents'][0])) if more else 1
    return out


def build(root, commit='HEAD'):
    """-> the pack of `commit` of the repository at `root`, as it is stored: {format, number, commit, oldest (the
    oldest program it is for), numbers {sha: number}, code [[number, files]], texts {key: [[needs, text or None]]}}."""
    tip = _line(root, 'rev-parse', '--verify', f'{commit}^{{commit}}')
    rows = _history(root, tip)
    if not rows:
        raise PackError(f'commit {tip[:9]} of {root} has no {FOLDER}/brickyard folder: it is from before the prompts were '
                        'apart from the program')
    rows.reverse()                                          # oldest first
    top = FOLDER + '/'
    for r in rows:
        r['code'] = [f for f in r['files'] if f.startswith(CODE)]
        r['texts'] = [f[len(top):] for f in r['files'] if f.startswith(top)]
    i = 0
    while i < len(rows):                                    # the commits of one card, landed one after the other
        j = i
        while j < len(rows) and rows[j]['card'] == rows[i]['card']:
            j += 1
        needs = max([r['n'] for r in rows[i:j] if r['code']], default=0)
        for r in rows[i:j]:
            r['needs'] = needs
        i = j
    base, later = rows[0], rows[1:]
    first = [f[len(top):] for f in _line(root, 'ls-tree', '-r', '--name-only', base['sha'], FOLDER).splitlines()]
    want = [(base, f) for f in first] + [(r, f) for r in later for f in r['texts']]
    got = _blobs(root, [f'{r["sha"]}:{top}{f}' for r, f in want])
    texts, of_file, broken = {}, {}, {}
    for (r, f), text in zip(want, got):
        try:
            new = _units(f, text) if text is not None else {}
        except ValueError as e:
            broken[f] = e                                   # the words before it stay, unless it is never put right
            continue
        broken.pop(f, None)
        for key in {**of_file.get(f, {}), **new}:
            old, now = texts.get(key), new.get(key)
            if old is None:
                texts[key] = [[0 if r is base else r['needs'], now]]
                continue
            before = old[0][1]
            if now == before:
                continue
            fresh = now is None or before is None or _asks(key, now) - _asks(key, before)
            needs = max(old[0][0], r['needs'], r['n'] if fresh else 0)
            if needs == old[0][0]:
                old[0][1] = now
            else:
                old.insert(0, [needs, now])
        of_file[f] = new
    if broken:
        f, e = sorted(broken.items())[0]
        raise PackError(f'{FOLDER}/{f} of commit {tip[:9]}: {e}')
    return {'format': FORMAT, 'number': rows[-1]['n'], 'commit': tip, 'oldest': base['n'],
            'numbers': {r['sha']: r['n'] for r in rows}, 'code': [[r['n'], r['code']] for r in rows if r['code']],
            'texts': {k: v for k, v in sorted(texts.items()) if v != [[0, None]]}}


# ------------------------------------------------------------------ reading one
_COUNTS = {}


def _count(root, sha):
    """The number of a commit a pack does not list (a program newer or much older than it, a branch)."""
    if (root, sha) not in _COUNTS:
        _COUNTS[root, sha] = int(_line(root, 'rev-list', '--count', sha))
    return _COUNTS[root, sha]


def _loaded(root):
    """-> the files of the checkout this process loaded, '/'-separated."""
    top, out = os.path.normcase(os.path.abspath(root)) + os.sep, set()
    for m in list(sys.modules.values()):
        f = getattr(m, '__file__', None)
        if f and os.path.normcase(os.path.abspath(f)).startswith(top):
            out.add(os.path.relpath(f, root).replace(os.sep, '/'))
    return out


class Pack:
    """A pack as this process reads it. `program`: the commit it runs (None: the newest words, e.g. to check the pack of
    another copy)."""

    def __init__(self, data, root, program=None):
        if data.get('format') != FORMAT:
            raise PackError(f'the prompt pack is of format {data.get("format")!r}, this program reads {FORMAT}')
        self.data, self.root, self.number = data, root, data['number']
        self.n = self._number(program) if program else self.number
        self.ahead = any(v[0][0] > self.n for v in data['texts'].values())
        self._files, self._ok = {}, {}

    def _number(self, sha):
        return self.data['numbers'].get(sha) or _count(self.root, sha)

    def usable(self, needs):
        """Can this process be given words that need program `needs`? It runs that program, or the disk has it and no
        file this process loaded changed up to it."""
        if needs <= self.n:
            return True
        disk = head_sha(self.root)
        if not disk or needs > self._number(disk):
            return False
        if needs not in self._ok:       # kept: a file loaded later is the newer one
            changed = {f for n, files in self.data['code'] if self.n < n <= needs for f in files}
            self._ok[needs] = not changed & _loaded(self.root)
        return self._ok[needs]

    def _pick(self, key):
        return next((text for needs, text in self.data['texts'].get(key) or () if self.usable(needs)), None)

    def stamp(self):
        """Moves when the words this process gets may have moved."""
        return self.data['commit'], head_sha(self.root) if self.ahead else None

    def sections(self, rel):
        """-> {name: Section} of text file `rel` (as under prompts/)."""
        at = self.stamp()
        if self._files.get(rel, (None,))[0] != at:
            top, out = rel + '#', {}
            for key in self.data['texts']:
                if key.startswith(top):
                    body = self._pick(key)
                    if body is not None:
                        out[key[len(top):]] = Section(key[len(top):], None, None, body)
            if not out:
                raise PackError(f'the prompt pack of commit {self.data["commit"][:9]} has no words for {rel}')
            self._files[rel] = at, out
        return self._files[rel][1]

    def rules(self):
        """-> {path under actionrules/: text} of the shared rules."""
        got = {k[len(RULES):]: self._pick(k) for k in self.data['texts']
               if k.startswith(RULES) and k.endswith('/' + RULE_FILE)}
        return {k: v for k, v in got.items() if v is not None}

    def check(self):
        """PackError unless every rule loads as this program reads them and every text file has its words. (git
        vouches for the files themselves; build has parsed them.)"""
        from . import actionrules
        if self.n < self.data['oldest']:
            raise TooOld(f'the pack is for programs from number {self.data["oldest"]} on, this one is {self.n}: '
                         'update brickyard first')
        try:
            if not actionrules.load(files=self.rules()):
                raise ValueError('no rules')
            for rel in {k.partition('#')[0] for k in self.data['texts'] if '#' in k and self._pick(k) is not None}:
                self.sections(rel)
        except ValueError as e:
            raise PackError(f'the pack of commit {self.data["commit"][:9]} does not pass its check: {e}') from None


class Folder:
    """A prompts/ folder read as it is: the pack's source in a checkout nobody took a pack for."""

    def __init__(self, path):
        self.path, self._files = path, {}

    @staticmethod
    def _at(p):
        try:
            st = os.stat(p)
        except OSError:
            return None
        return st.st_mtime_ns, st.st_size

    def _rule_files(self):
        top = os.path.join(self.path, *RULES.strip('/').split('/'))
        return [(os.path.relpath(p, top).replace(os.sep, '/'), p) for d, _, names in os.walk(top) if RULE_FILE in names
                for p in [os.path.join(d, RULE_FILE)]]

    def stamp(self):
        return tuple((rel, self._at(p)) for rel, p in self._rule_files())

    def sections(self, rel):
        p = os.path.join(self.path, *rel.split('/'))
        at = self._at(p)
        if at is None:
            raise PackError(f'no prompts for {rel}: {p} is not there')
        if self._files.get(rel, (None,))[0] != at:
            self._files[rel] = at, parse(_read(p))
        return self._files[rel][1]

    def rules(self):
        return {rel: _read(p) for rel, p in self._rule_files()}


_NOW = {}           # 'at': the stored pack's stamp, 'pack': it as read; 'folder': {path: Folder}
_LOCK = threading.Lock()


def stored(root):
    return os.path.join(root, STORE)


def _folder(path):
    return _NOW.setdefault('folder', {}).setdefault(path, Folder(path))


def current():
    """-> where this process reads its prompts now (Pack or Folder; module doc). A new pack is seen by the next call.
    One that cannot be read never takes the place of the one in use."""
    if os.environ.get(ENV):
        return _folder(os.environ[ENV])
    path = stored(ROOT) if ROOT else None
    at = Folder._at(path) if path else None
    if at is None:
        src = os.path.join(ROOT, FOLDER) if ROOT else None
        if src and os.path.isdir(src):
            return _folder(src)
        raise PackError('brickyard has no prompts here: the program comes without them. Run it from a clone of its '
                        f'repository (git clone, then pip install -e <clone>), whose {FOLDER}/ they are made from'
                        + (f'; {src} is not there' if src else ''))
    if _NOW.get('at') != at:
        with _LOCK:
            if _NOW.get('at') != at:
                try:
                    pack = read(ROOT, PROGRAM)
                    if pack.n > pack.number:        # the program was moved by hand: the pack of its own commit
                        take(ROOT, PROGRAM)
                        pack, at = read(ROOT, PROGRAM), Folder._at(path)
                except PackError:
                    if _NOW.get('pack') is None:
                        raise
                    pack = _NOW['pack']
                _NOW.update(pack=pack, at=at)
    return _NOW['pack']


def read(root, program=None):
    """-> the Pack stored for the checkout `root`."""
    try:
        with open(stored(root), encoding='utf-8') as fh:
            data = json.load(fh)
        return Pack(data, root, program)
    except (OSError, ValueError, KeyError, AttributeError) as e:
        raise PackError(f'{stored(root)} cannot be read ({e!r}): delete it, the next start makes it again') from None


# ------------------------------------------------------------------ taking one
def _same(a, b):
    return bool(a and b) and os.path.normcase(os.path.realpath(a)) == os.path.normcase(os.path.realpath(b))


def _ancestor(root, a, b):
    try:
        _git(root, 'merge-base', '--is-ancestor', a, b)
        return True
    except PackError:
        return False


def take(root, commit='HEAD'):
    """Make the pack of `commit`, check it, put it in place. -> its number, None when the one there is as new. PackError:
    the one there stays."""
    from .control.common import atomic_write
    tip = _line(root, 'rev-parse', '--verify', f'{commit}^{{commit}}')
    try:
        have = read(root).data['commit']
    except PackError:
        have = None
    if have and (have == tip or _ancestor(root, tip, have)):
        return None
    data = build(root, tip)
    Pack(data, root, PROGRAM if _same(root, ROOT) else None).check()
    path = stored(root)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    atomic_write(path, json.dumps(data, ensure_ascii=False))
    return data['number']


def before_program(root, commit):
    """The program files of the clone `root` are about to move to `commit`: its prompts first. -> the number of the pack
    put in place (None: nothing new, a commit from before the prompts had a folder, or a program too old for it).
    PackError: the pack does not pass, the program must stay."""
    try:
        _git(root, 'cat-file', '-e', f'{commit}:{FOLDER}/brickyard')
    except PackError:
        return None
    try:
        return take(root, commit)
    except TooOld:
        return None


def ensure(root=ROOT):
    """At the start of a daemon or executor: the clone it runs from has the pack of its program. A linked worktree (an
    instance's) and the tests read their own folder. -> what went wrong, or None."""
    if os.environ.get(ENV) or not root or not os.path.isdir(os.path.join(root, '.git')):
        return None
    try:
        take(root)
    except PackError as e:
        return str(e)
    return None


def landed(repo, base):
    """A merge train landed `base` in `repo`. The checkout this program runs from, with a pack taken: the new one.
    -> what went wrong, or None."""
    if not _same(repo, ROOT) or not os.path.isfile(stored(ROOT)):
        return None
    try:
        take(ROOT, f'refs/heads/{base}')
    except PackError as e:
        return str(e)
    return None


_LOOKED = {'t': None}


def look_upstream(say=None, wait=False):
    """An instance was just started: has the public repository this clone came from newer prompts? Fetches the upstream
    branch in a thread of its own and takes its pack when it is ahead of the program; the program files stay. A clone
    of a local repository (release.follow) or of a board's host (memberhome) is told, it does not ask. `say`: what to
    do with the line when it fails."""
    now = time.monotonic()
    if os.environ.get(ENV) or not ROOT or not os.path.isfile(stored(ROOT)) \
            or _LOOKED['t'] is not None and now - _LOOKED['t'] < LOOK_S:
        return None
    _LOOKED['t'] = now

    def look():
        try:
            branch = _line(ROOT, 'symbolic-ref', '--short', '-q', 'HEAD')
            remote = _line(ROOT, 'config', '--get', f'branch.{branch}.remote')
            url = _line(ROOT, 'remote', 'get-url', remote)
        except PackError:
            return              # no branch, or it tracks nothing
        if os.path.isdir(url) or _HOST_RE.search(url):
            return
        try:
            _git(ROOT, 'fetch', '-q', '--no-tags', remote, env=dict(os.environ, GIT_TERMINAL_PROMPT='0'), timeout=300)
            tip = _line(ROOT, 'rev-parse', '--verify', '@{u}^{commit}')
            if _ancestor(ROOT, 'HEAD', tip):
                take(ROOT, tip)
        except (PackError, OSError) as e:
            if say:
                say(str(e))
    t = threading.Thread(target=look, name='prompt pack upstream', daemon=True)
    t.start()
    if wait:
        t.join()
    return t


def main(argv=None):
    """`python -m brickyard.promptpack [take [<commit>]]`: which prompts this copy reads; `take` makes its pack now."""
    argv = list(sys.argv[1:] if argv is None else argv)
    try:
        if argv[:1] == ['take']:
            take(ROOT, *argv[1:2])
        got = current()
    except PackError as e:
        print(e, file=sys.stderr)
        return 1
    if isinstance(got, Folder):
        print(f'no pack taken: reads the folder {got.path}')
    else:
        print(f'pack {got.number} of commit {got.data["commit"][:9]}; this program is number {got.n}')
    return 0


if __name__ == '__main__':
    sys.exit(main())
