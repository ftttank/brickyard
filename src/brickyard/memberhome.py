"""R14531 (R14507-4): a member's machine runs the daemon's executor (daemon/core_executor.py) for a shared board; this
module is the machine side the runner used to set up (rule in knowledge shared-board-options, host API in
member-runner-api, this side in member-runner).

Config: the runner's JSON file, unchanged (default ~/.brickyard/runner.json, keys in DEFAULTS), so a member who ran
the runner needs no new file. url + token + family may instead come from `family_dir`, a family folder on this
machine that joined the board (members.coordinator).

Token (R16747): the executor works with a machine token of its own (abe_), not with the member's device token. It
gets it once, at the first start that finds a device token (Home.own_token), and writes it into the config's
`token`, the key every older copy knows. The joined family folder keeps the device token: the console uses it, and
another machine's executor gets its token with it (other_machine, `python -m brickyard.runner machine <name>`). A
revoked one is not replaced by itself: the owner stopped this machine.

Layout under `home` (prepare):
  repo/                the code clone (Repo): only from the host's git service (gitserve.remote_url: <url>/git/<family>/
                       code, the member token as a request header, git_env); core.hooksPath pinned on it and its
                       pre-push hook refuses every ref but refs/heads/ab/<id>; the host's pre-receive refuses the rest
                       too. A config file still naming repo / knowledge_repo (the old GitHub setup) is refused.
  <family>/            the executor's family folder: _runtime (registry, briefs, actions) as on the owner's machine
  <family>/.brickyard  the knowledge clone (KnowledgeRepo, /git/<family>/knowledge): knowledge.home of the briefs and
                       the family's approval classes (policy.read_policy_raw); a pull that fails is a problem line, the
                       cards go on with what it has. The runner's old home/knowledge-repo is moved here once.
  remote/executor.json the executor's RemoteBoard settings (url, family, token, member, root); holds the token
  status.json          what the member's console shows (console_status): rewritten after every tick and once
                       a minute

This machine's own budget (never the host's): runner.json's max_concurrent_turns and usd_per_day are the policy
overrides the executor ticks with (load_policy(..., overrides)); the member's own policy file gives the rest.
The member name is the host's (its cards reply names whose token this is), so RemoteBoard starts the cards
assigned to them. Card worktrees: policy `worktrees` '*' = home/repo, in home/wt/<id> (R14569, policy_overrides).

Self-update (R14574, the runner's R10306-1 / R10306-3 / R14214): `daemon executor --member` outside a launcher is
the launcher (supervise): it pulls the clone and starts the executor as its child on the clone's brickyard. The
call the child always holds on the host (daemon/boardwatch.HostWatch, R18251) is answered the moment the sha members
clone changes and names it (host.code, check_code). One the clone is not on is fetched and its prompt pack taken at
once (R18242: every instance reads the new words from its next `ab` call on); the program files are pulled only with no
live instance, while it runs from the clone. A HEAD whose program is not the one it started on, with no live instance,
exits RESTART and the launcher starts it on the new code; one that changed only words restarts nothing. A 409 "this host speaks api N"
from a newer host does the same at once. Dependencies are installed only when the clone's pyproject changed
(sync_deps, home/deps.json). `python -m brickyard.runner run` is a shell that starts this same launcher."""
import json
import os
import re
import socket
import subprocess
import threading
import time

from . import gitserve, members, memberwork, promptpack, release, rollback
from .prompttext import shell_words, texts
from .winproc import quiet_kw

TEXT = texts(__file__)
CONFIG = os.path.join('~', '.brickyard', 'runner.json')
DEFAULTS = {
    'url': members.PUBLIC_URL,     # the owner's console, as members reach it
    'family': None,                # the board's family name on the host
    'token': None,                 # this executor's token (abe_...); a member's (abm_...) is swapped for one
    'family_dir': None,            # or: a family folder here that joined the board (url, token, family)
    'base': None,                  # R11349: null = the code repository's default branch (origin/HEAD); or a name
    'home': os.path.join('~', '.brickyard', 'runner'),   # clones, worktrees, the executor's family folder, status
    'name': None,                  # this machine's name (default: the host name)
    'max_concurrent_turns': 1,
    'usd_per_day': None,           # null: no cap
    'update_s': 300,               # R10306-1: a host that names no code sha: pull the clone this often (0: never)
    # R14574: the runner's own keys, still accepted so an old runner.json loads; the executor does not read them
    # (its heartbeats, leases, agent command and turn limits are the daemon's own)
    'poll_s': 30,                  # R18251: retired: the host answers when something changed
    'hold_s': memberwork.HOLD_MAX_S,
    'heartbeat_s': 120,
    'lease_s': memberwork.MEMBER_LEASE_S,
    'turn_timeout_s': 3600,
    'agent': None,
}


def pre_push():
    return f"""#!/bin/sh
# brickyard member machine (R9179): this clone pushes only card branches ab/<id>, never master or another branch
while read local_ref local_sha remote_ref remote_sha; do
  case "$remote_ref" in
    refs/heads/ab/*) ;;
    *) echo "{shell_words(TEXT('pre-push.refused'), 'remote_ref')}" >&2; exit 1;;
  esac
done
exit 0
"""


NOREPLY_RE = re.compile(r'^(\d+\+)?[^@\s]+@users\.noreply\.github\.com$', re.I)   # GitHub's private commit email
PKG_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))   # the folder brickyard is imported from


STATUS_EVERY_S = 60     # R18251: the executor rewrites status.json at least this often while nothing wakes it


class MemberError(Exception):
    pass


# ------------------------------------------------------------------ config
def load_config(path=None, override=None):
    path = os.path.expanduser(path or CONFIG)
    cfg = dict(DEFAULTS)
    if os.path.exists(path):
        with open(path, encoding='utf-8-sig') as fh:
            data = json.load(fh)
        if not isinstance(data, dict):
            raise MemberError(f'{path}: not a JSON object')
        old = [k for k in ('repo', 'knowledge_repo') if k in data]
        if old:   # R12045 (R11511-3): the old setup's GitHub URLs; both clones now come only from the host
            raise MemberError(f'{path}: delete {" and ".join(old)}: the code and the knowledge now come only from '
                              'the host\'s address (no GitHub clone URL, no collaborator invite), the clones are '
                              'repointed by themselves')
        unknown = sorted(set(data) - set(DEFAULTS))
        if unknown:
            raise MemberError(f'{path}: unknown keys {", ".join(unknown)} (known: {", ".join(DEFAULTS)})')
        cfg.update(data)
    cfg.update(override or {})
    if cfg['family_dir']:
        fdir = os.path.expanduser(cfg['family_dir'])
        co = members.coordinator(fdir)
        cfg['url'] = co.get('url') or cfg['url']
        cfg['token'] = cfg['token'] or co.get('token')
        cfg['family'] = cfg['family'] or members.joining_status(fdir).get('family')
    missing = [k for k in ('url', 'token', 'family') if not cfg.get(k)]
    if missing:
        raise MemberError(f'{path}: set {", ".join(missing)} (the token and family name come with joining the '
                          'board)')
    # R11547-1 / R12045: both clones come only from the host's git service, the member token in a request header
    # (git_env); `override` may name other URLs (tests), the config file may not
    cfg['repo'] = cfg.get('repo') or gitserve.remote_url(cfg['url'], cfg['family'], 'code')
    cfg['knowledge_repo'] = cfg.get('knowledge_repo') or gitserve.remote_url(cfg['url'], cfg['family'], 'knowledge')
    cfg['home'] = os.path.abspath(os.path.expanduser(cfg['home']))
    cfg['name'] = re.sub(r'[^A-Za-z0-9_-]', '', cfg['name'] or socket.gethostname())[:20] or 'runner'
    cfg['config_path'] = path
    return cfg


def save_token(path, token):
    """R16747: the executor's token into the config file at `path`, everything else in it kept."""
    data = {}
    if os.path.exists(path):
        with open(path, encoding='utf-8-sig') as fh:
            data = json.load(fh)
    write_json(path, dict(data, token=token))


def read_token(cfg):
    """The config file's `token` as it is now (the executor may have written its own since), else cfg's."""
    try:
        with open(cfg['config_path'], encoding='utf-8-sig') as fh:
            return json.load(fh).get('token') or cfg['token']
    except (OSError, ValueError, KeyError, AttributeError):
        return cfg['token']


def other_machine(name, config=None, family=None, call=None):
    """R16747: -> the config (runner.json) of an executor for another machine called `name`, with a token of its own,
    asked for with the device token of the family folder `family` (default: the config's `family_dir`)."""
    from . import remote
    path = os.path.expanduser(config or CONFIG)
    if not family and os.path.exists(path):
        with open(path, encoding='utf-8-sig') as fh:
            family = json.load(fh).get('family_dir')
    if not family:
        raise MemberError('say which family folder here joined the board: --family-dir <folder>')
    fdir = os.path.abspath(os.path.expanduser(family))
    co, fam = members.coordinator(fdir), members.joining_status(fdir).get('family')
    if not (co.get('url') and co.get('token') and fam):
        raise MemberError(f'{fdir} has not joined a shared board')
    cfg = {'url': co['url'], 'family': fam, 'token': co['token']}
    try:
        got = (call or remote.call)(cfg, memberwork.MACHINE_PATH, {'device': name})
    except remote.RemoteError as e:
        raise MemberError(str(e)) from None
    return dict(cfg, token=got['token'], name=got['device'])


# ------------------------------------------------------------------ the clones
def git_env(cfg):
    """R11547-1: -> the environment of the clones' git calls: the member token as a request header for the host's
    git service only (gitserve.auth_env); a clone of another URL gets nothing from it."""
    return gitserve.auth_env(cfg['url'], cfg['token'])


def git(args, cwd, timeout=600, env=None):
    p = subprocess.run(['git', *args], cwd=cwd, capture_output=True, text=True, encoding='utf-8',
                       errors='replace', timeout=timeout, env=env, **quiet_kw())
    if p.returncode:
        raise MemberError(f'git {" ".join(args)}: {(p.stderr or p.stdout).strip()[:500]}')
    return p.stdout.strip()


def _has(repo, ref):
    try:
        git(['rev-parse', '--verify', '--quiet', ref + '^{commit}'], cwd=repo)
        return True
    except MemberError:
        return False


def move(path, ref, switch=None):
    """R21434: fast-forward the clone at `path` to `ref` (`switch`: check out that branch at `ref` instead). One that
    fails half way is taken back, else every later one would be refused; what the member changed there stays."""
    old, tip = git(['rev-parse', 'HEAD'], cwd=path), git(['rev-parse', ref + '^{commit}'], cwd=path)
    if not switch and rollback.git(path, 'merge-base', '--is-ancestor', tip, old)[0] == 0:
        return                  # nothing new there
    command = ['checkout', '-q', '-B', switch] if switch else ['merge', '--ff-only', '-q']
    _, why = release.fast_forward(path, old, tip, command=command, timeout=600)
    if why:
        raise MemberError(why)
    if switch:
        git(['branch', '-q', '--set-upstream-to', ref], cwd=path)


class Repo:
    """The member's clone of the family's code repository (home/repo)."""

    def __init__(self, url, home, base=None, env=None):
        self.url, self.home, self.want = url, home, base
        self.env = env                   # R11547-1: git_env, the member token for the host's git service
        self.base = base or None         # R11349: the branch in use; None until pull() read origin's default
        self.path = os.path.join(home, 'repo')
        self.lock = threading.Lock()     # clone-wide git (fetch, worktree add/remove) one at a time

    def ensure(self):
        if not os.path.isdir(os.path.join(self.path, '.git')):
            os.makedirs(self.home, exist_ok=True)
            git(['clone', '--no-tags', self.url, self.path], cwd=self.home, timeout=1800, env=self.env)
        elif self.url and git(['remote', 'get-url', 'origin'], cwd=self.path) != self.url:
            # R11349: the config names another repository (the private dev one gave way to the public one):
            # follow it; the branch is resolved again after the fetch
            git(['remote', 'set-url', 'origin', self.url], cwd=self.path)
            try:                         # the old default: resolve() asks the new remote after the fetch
                git(['remote', 'set-head', 'origin', '--delete'], cwd=self.path)
            except MemberError:
                pass
        hooks = os.path.join(self.path, '.git', 'hooks')
        os.makedirs(hooks, exist_ok=True)
        with open(os.path.join(hooks, 'pre-push'), 'w', encoding='utf-8', newline='\n') as fh:
            fh.write(pre_push())
        git(['config', 'core.hooksPath', hooks.replace('\\', '/')], cwd=self.path)   # over a global hooksPath

    def resolve(self):
        """R11349 -> the base branch: the config's `base` when it names one (it must exist on origin: else a clear
        error, e.g. an old base=master after the repository moved to main), else origin's default branch
        (refs/remotes/origin/HEAD, asked of the remote once when the clone has none)."""
        if self.want:
            if not self._has(f'refs/remotes/origin/{self.want}'):
                raise MemberError(
                    f'runner.json says base={self.want}, but {self.url} has no branch {self.want}'
                    f'{" (its default branch is " + self._default() + ")" if self._default() else ""}: '
                    f'delete the "base" line (the clone then follows the remote\'s default branch) or name a branch it has')
            return self.want
        name = self._default()
        if not name:
            git(['remote', 'set-head', 'origin', '--auto'], cwd=self.path, timeout=1800, env=self.env)
            name = self._default()
        if not name:
            raise MemberError(f'{self.url}: cannot tell its default branch; set "base" in runner.json')
        return name

    def _default(self):
        try:
            ref = git(['symbolic-ref', '--quiet', 'refs/remotes/origin/HEAD'], cwd=self.path)
        except MemberError:
            return ''
        name = ref[len('refs/remotes/origin/'):] if ref.startswith('refs/remotes/origin/') else ''
        return name if name and self._has(ref) else ''

    def pull(self):
        """Fetch origin and move the clone's checkout to origin/<base> (fast-forward only; R11349: a checkout on
        another branch, e.g. master after base became main, is switched to base first). R19954: a checkout that went
        back to its good version (rollback.py) stays there until the repair has merged."""
        with self.lock:
            self._fetch()
            if rollback.pinned(self.path):
                return
            if git(['rev-parse', '--abbrev-ref', 'HEAD'], cwd=self.path) != self.base:
                move(self.path, f'origin/{self.base}', switch=self.base)
            else:
                move(self.path, f'origin/{self.base}')

    def _fetch(self):
        self.ensure()
        git(['fetch', '--prune', 'origin'], cwd=self.path, timeout=1800, env=self.env)
        self.base = self.resolve()

    def fetch(self):
        """Fetch origin; the checkout stays (live code may run from it). -> the sha of origin/<base>."""
        with self.lock:
            self._fetch()
            return git(['rev-parse', f'origin/{self.base}'], cwd=self.path)

    def words_only(self, old, new):
        """-> whether nothing a running program loads changed between two commits."""
        names = git(['diff', '--name-only', old, new], cwd=self.path).splitlines()
        return not any(n.startswith(promptpack.CODE) or n == 'pyproject.toml' for n in names)

    def _has(self, ref):
        return _has(self.path, ref)

    def worktree(self, item_id):
        """-> the worktree path for card `item_id` on branch ab/<id>: kept from a run that stopped half way,
        else from the local branch, else from the branch an earlier run pushed, else from origin/<base>."""
        branch, path = f'ab/{item_id}', os.path.join(self.home, 'wt', item_id)
        with self.lock:
            if os.path.isdir(path) and git(['rev-parse', '--abbrev-ref', 'HEAD'], cwd=path) == branch:
                return path
            os.makedirs(os.path.dirname(path), exist_ok=True)
            git(['worktree', 'prune'], cwd=self.path)
            if self._has(f'refs/heads/{branch}'):
                git(['worktree', 'add', path, branch], cwd=self.path)
            else:
                start = f'origin/{branch}' if self._has(f'refs/remotes/origin/{branch}') else f'origin/{self.base}'
                git(['worktree', 'add', '--no-track', '-b', branch, path, start], cwd=self.path)
        return path

    def email(self):
        """R12041: -> the user.email the agents' commits in this clone carry (its own config, else the global
        one), '' when none is set."""
        try:
            return git(['config', 'user.email'], cwd=self.path)
        except MemberError:
            return ''

    def head(self):
        return git(['rev-parse', 'HEAD'], cwd=self.path)

    def code_root(self):
        """R10306-1: -> <clone>/src when the clone is brickyard's own repository with this module (the executor can
        run from it)."""
        src = os.path.join(self.path, 'src')
        return src if os.path.isfile(os.path.join(src, 'brickyard', 'memberhome.py')) else None

    def drop(self, item_id):
        path = os.path.join(self.home, 'wt', item_id)
        with self.lock:
            try:
                git(['worktree', 'remove', '--force', path], cwd=self.path)
            except MemberError:
                pass
            try:
                git(['branch', '-D', f'ab/{item_id}'], cwd=self.path)
            except MemberError:
                pass


class KnowledgeRepo:
    """R11202 (R11095-1b): the member's clone of the family's knowledge repository (knowledge/, skills/). R12075: a
    card's agent writes in a worktree of its own (worktree: home/kwt/<id>, branch ab/<id>), never in the clone's
    checkout; its `ab done` pushes that branch to the host (remote.knowledge_delivery), which takes it into the
    knowledge repository. `path`: where the clone is (the executor's <family>/.brickyard; default
    home/knowledge-repo, the runner's)."""

    def __init__(self, url, home, env=None, path=None):
        self.url, self.home, self.env = url, home, env
        self.path = path or os.path.join(home, 'knowledge-repo')
        self.lock = threading.Lock()

    def pull(self):
        """Clone it when missing, else fetch origin and fast-forward the checked-out branch to its upstream
        (R11547-1: a clone of another URL, the old GitHub one, follows the config's)."""
        with self.lock:
            if not os.path.isdir(os.path.join(self.path, '.git')):
                os.makedirs(os.path.dirname(self.path), exist_ok=True)
                git(['clone', '--no-tags', self.url, self.path], cwd=os.path.dirname(self.path), timeout=1800,
                    env=self.env)
                return
            if git(['remote', 'get-url', 'origin'], cwd=self.path) != self.url:
                git(['remote', 'set-url', 'origin', self.url], cwd=self.path)
            git(['fetch', '--prune', 'origin'], cwd=self.path, timeout=1800, env=self.env)
            move(self.path, '@{u}')

    def base(self):
        """-> origin/<the branch the clone has checked out> (the host's knowledge branch)."""
        return 'origin/' + git(['rev-parse', '--abbrev-ref', 'HEAD'], cwd=self.path)

    def worktree(self, item_id):
        """R12075 -> (path, base) of card `item_id`'s knowledge worktree home/kwt/<id> on branch ab/<id>: kept from
        a run that stopped half way, else from the local branch, else from the branch an earlier run pushed, else
        from the base."""
        branch, path = f'ab/{item_id}', os.path.join(self.home, 'kwt', item_id)
        with self.lock:
            base = self.base()
            if os.path.isdir(path) and git(['rev-parse', '--abbrev-ref', 'HEAD'], cwd=path) == branch:
                return path, base
            os.makedirs(os.path.dirname(path), exist_ok=True)
            git(['worktree', 'prune'], cwd=self.path)
            if _has(self.path, f'refs/heads/{branch}'):
                git(['worktree', 'add', path, branch], cwd=self.path)
            else:
                pushed = f'refs/remotes/origin/{branch}'
                git(['worktree', 'add', '--no-track', '-b', branch, path,
                     pushed if _has(self.path, pushed) else base], cwd=self.path)
        return path, base

    def drop(self, item_id):
        """The card was handed in: its knowledge worktree and local branch go (the host has what it pushed)."""
        with self.lock:
            for args in (['worktree', 'remove', '--force', os.path.join(self.home, 'kwt', item_id)],
                         ['branch', '-D', f'ab/{item_id}']):
                try:
                    git(args, cwd=self.path)
                except MemberError:
                    pass


def identity(email):
    """R12041 (R11506-1): -> (ok, message) about the user.email the member's commits carry. GitHub credits a commit
    to the account whose email it carries; the GitHub noreply address keeps a private one out of the public
    history. Only shown (status and console), never changed for the member (R11506)."""
    how = ('GitHub noreply address (GitHub > Settings > Emails, "<id>+<login>@users.noreply.github.com"): '
           'git config --global user.email <that address>')
    if not email:
        return False, ('git has no user.email: your cards\' commits will not be credited to your GitHub account. '
                       'Set your ' + how)
    if not NOREPLY_RE.match(email):
        return False, (f'your cards\' commits carry user.email {email}: it becomes public in the repository\'s '
                       'history, and GitHub credits them to you only when it is an email on your account. '
                       'Recommended: your ' + how)
    return True, f'commits are signed {email}'


write_json = members._write      # R16747: retried while a reader (the console reads status.json) has the file open


# ------------------------------------------------------------------ the executor's home
def family_dir(cfg):
    """-> the executor's family folder: home/<family> (its basename is the family, as plan_dir_for wants)."""
    return os.path.join(cfg['home'], cfg['family'])


def policy_overrides(cfg, base=None):
    """-> what the executor's policy takes from runner.json over the member's own policy file: this machine's
    budget (max_concurrent_turns, usd_per_day; never the host's), and R14569's card worktrees: every workload's
    (key '*') come from the code clone home/repo, in home/wt/<id> on ab/<id> from origin/<base>."""
    wt = {'repo': os.path.join(cfg['home'], 'repo'), 'dir': os.path.join(cfg['home'], 'wt')}
    if base:
        wt['base'] = base
    return {'max_concurrent_turns': int(cfg['max_concurrent_turns']), 'usd_per_day': cfg['usd_per_day'],
            'worktrees': {'*': wt}}


API_REFUSED_RE = re.compile(r'this host speaks api (\d+)')    # memberwork.check_api's 409 (R10306-3)


class Restart(MemberError):
    """R14574: prepare found new code to run (the host refused this api, the clone has a newer HEAD): the executor
    exits with launcher.RESTART."""


class Home:
    """The executor's setup on a member's machine (module doc): `prepare()` once at start, `status()` after every
    tick. `call(path, body)` -> the host's reply (tests pass a fake; default remote.call on the settings)."""

    def __init__(self, cfg, call=None, clock=time.time, out=None):
        self.cfg, self.clock = cfg, clock
        self.out = out or (lambda s: print(s, flush=True))
        env = git_env(cfg)
        self.repo = Repo(cfg['repo'], cfg['home'], cfg['base'], env)
        self.fdir = family_dir(cfg)
        from .knowledge import HOME_DIR
        self.knowledge = KnowledgeRepo(cfg['knowledge_repo'], cfg['home'], env, os.path.join(self.fdir, HOME_DIR))
        self._call = call
        self.member = self.machine = None       # the host's cards reply names both (ask_member)
        self.problems = {}
        self.contact = None
        self.started = clock()
        self.stopped = False
        self.remote_path = os.path.join(cfg['home'], 'remote', 'executor.json')
        # R14574 (the runner's self-update, R10306-1 / R14214): see check_code
        self.started_head = None    # the clone's HEAD whose program this process runs; None: no self-update
        self.words_for = (None, False)   # R18242: (host.code whose prompts were looked at, may the program move)
        self.checked_code = None    # the last host.code pulled for, once per sha (a clone on another base never gets it)
        self.next_pull = 0.0        # an older host naming no sha: pull every update_s
        self.restarting = False     # restart_due said yes: the status is not marked stopped

    def enable_self_update(self):
        """Only when this process runs the clone's brickyard (the launcher started it so): -> whether it is on.
        The HEAD is read before prepare's pull, so a pull that brings new code makes the first check restart."""
        root = self.repo.code_root()
        if not root or os.path.normcase(os.path.abspath(root)) != os.path.normcase(PKG_ROOT):
            return False
        self.started_head = self.repo.head()
        return True

    def idle(self):
        """-> no live instance of this executor (the clone's files may change under none of them)."""
        from .daemon.registry import Registry
        return not Registry(self.fdir, dry_run=True).active()

    def new_words(self, sha):
        """R18242: the host's code moved to `sha`: take its prompt pack now, cards in hand or not (once per sha).
        -> whether the program may move to it."""
        if self.started_head and rollback.pinned(self.repo.path):
            return False
        if not self.started_head:
            return True             # runs the member's own copy: its words come from there
        if self.words_for[0] != sha:
            try:
                tip = self.repo.fetch()
            except (MemberError, OSError, subprocess.SubprocessError) as e:
                self.say('update', f'could not update the code clone: {e} (tried again later)')
                return False
            self.clear('update')
            try:
                promptpack.before_program(self.repo.path, tip)
                self.clear('prompts', 'the new prompts are in use')
                self.words_for = (sha, True)
            except promptpack.PackError as e:
                self.say('prompts', f'the prompts of the host\'s new code {sha[:8]} cannot be used: {e}; going on with '
                                    'the code and prompts there are, until the host has a newer one')
                self.words_for = (sha, False)
        return self.words_for[1]

    def pull_code(self):
        """Pull the code clone (card worktrees start from its origin/<base>). While the executor runs from the
        clone only when idle: the files of live code must not change under it. -> whether it pulled."""
        if self.started_head and not self.idle():
            return False
        try:
            self.repo.pull()
        except (MemberError, OSError, subprocess.SubprocessError) as e:
            self.say('update', f'could not update the code clone: {e} (tried again later)')
            return False
        self.clear('update')
        return True

    def move_on(self):
        """R19954: the clone may leave its good version again (goodversion.Watch.settle): the next check_code pulls."""
        self.checked_code, self.next_pull, self.words_for = None, 0.0, (None, False)
        return 'at the next check'

    def restart_due(self):
        """-> True when the clone's HEAD has another program than this process runs and no instance runs. One that
        changed only words (R18242) counts as the program it runs."""
        if not self.started_head:
            return False
        try:
            head = self.repo.head()
        except (MemberError, OSError, subprocess.SubprocessError):
            return False
        if head == self.started_head:
            return False
        try:
            if self.repo.words_only(self.started_head, head):
                self.started_head = head
                return False
        except (MemberError, OSError, subprocess.SubprocessError):
            pass                    # cannot tell: as new code
        if not self.idle():
            return False
        self.restarting = True
        self.out(f'[{time.strftime("%H:%M:%S")}] new code {head[:8]} in the clone and no card in hand: restarting '
                 'on it')
        return True

    def check_code(self, sha=None):
        """After every tick, and every STATUS_EVERY_S in between. `sha`: the program the host last named as what its
        members clone (host.code, memberwork.code_head; HostWatch.code); asks the host nothing itself. One the clone
        is not on -> its prompts now (new_words), then pull it (once per sha); '' (a host that names none) -> pull every update_s; None (no answer
        yet) -> no pull. -> True when the executor should exit RESTART now (restart_due)."""
        if sha:
            if sha != self.checked_code:
                try:
                    on = self.repo.head() == sha
                except (MemberError, OSError, subprocess.SubprocessError):
                    on = False
                if on or self.new_words(sha) and self.pull_code():
                    self.checked_code = sha
        elif sha == '' and int(self.cfg.get('update_s') or 0) > 0 and self.clock() >= self.next_pull:
            if self.pull_code():
                self.next_pull = self.clock() + int(self.cfg['update_s'])
        return self.restart_due()

    def api_refused(self, error):
        """R10306-3: the host refused this executor's api number (409, memberwork.check_api): a newer host -> pull
        the clone and restart on a new HEAD when idle; else say why it cannot. -> True when it restarts now."""
        m = API_REFUSED_RE.search(str(error or ''))
        if not m:
            return False
        host_api, ours = int(m.group(1)), memberwork.EXECUTOR_API
        head = f'the host board speaks api {host_api}, this executor api {ours}'
        if host_api < ours:
            self.say('api', f'{head}: the owner\'s brickyard is older than this one; asked again every tick until '
                            'they update')
            return False
        if not self.started_head:
            self.say('api', f'{head}: this executor does not run from its clone ({PKG_ROOT}), so it cannot update '
                            'itself: update brickyard on this machine and start it again')
            return False
        if self.pull_code() and self.restart_due():
            return True
        self.say('api', f'{head}: pulled the clone, but no newer code there yet (or a card in hand); checked again '
                        'every tick')
        return False

    def should_restart(self, error=None, code=None):
        """The executor loop's question after every tick (and after_tick); `code` as check_code's sha. -> True: exit
        RESTART now."""
        if error is not None and self.api_refused(error):
            return True
        if error is None:
            self.clear('api')
        return self.check_code(code)

    def call(self, path, body=None):
        if self._call is not None:
            return self._call(path, dict(body or {}))
        from . import remote
        return remote.call(self.settings(), path, body)

    def settings(self):
        """-> the RemoteBoard settings (boardport.remote_config's keys)."""
        return {'url': self.cfg['url'].rstrip('/'), 'family': self.cfg['family'], 'token': self.cfg['token'],
                'member': self.member, 'machine': self.machine, 'root': os.path.join(self.fdir, '_board')}

    # ---- what the member sees
    def say(self, key, msg):
        if self.problems.get(key) != msg:
            self.problems[key] = msg
            self.out(f'[{time.strftime("%H:%M:%S")}] {msg}')

    def clear(self, key, msg=None):
        if self.problems.pop(key, None) is not None and msg:
            self.out(f'[{time.strftime("%H:%M:%S")}] {msg}')

    def contacted(self, ok, msg):
        self.contact = {'t': self.clock(), 'ok': bool(ok), 'msg': msg}

    # ---- set up
    def adopt_old_knowledge(self):
        """The runner kept its knowledge clone at home/knowledge-repo: move it to <family>/.brickyard once (no
        second download); its worktrees are re-registered by `worktree prune` at the next card."""
        old = os.path.join(self.cfg['home'], 'knowledge-repo')
        if os.path.isdir(os.path.join(old, '.git')) and not os.path.exists(self.knowledge.path):
            os.makedirs(os.path.dirname(self.knowledge.path), exist_ok=True)
            os.replace(old, self.knowledge.path)

    def pull_knowledge(self):
        """R11202: clone / update the knowledge clone. Failing (offline, no access yet) is shown, never stops a
        card: its agent reads the knowledge the clone already has."""
        try:
            self.knowledge.pull()
        except (MemberError, OSError, subprocess.SubprocessError) as e:
            self.say('knowledge', f'could not update the knowledge clone {self.knowledge.path}: {e} (cards go on '
                                  'with what it has)')
            return False
        self.clear('knowledge', 'the knowledge clone is up to date again')
        return True

    def check_identity(self):
        try:
            ok, msg = identity(self.repo.email())
        except (OSError, subprocess.SubprocessError):
            return
        if ok:
            self.clear('identity', msg)
        else:
            self.say('identity', msg)

    def ask(self, path, body=None):
        """One call of the start: the host's refusal or silence ends the start (Restart: on newer code)."""
        from .remote import RemoteError
        try:
            got = self.call(path, body)
        except RemoteError as e:
            self.contacted(False, str(e))
            if self.api_refused(e):
                raise Restart(str(e)) from None
            hint = ''
            if ' 401 ' in str(e) and self.cfg['token'].startswith(members.EXECUTOR_PREFIX):      # R16747
                hint = (f' -- the owner revoked this executor\'s token. If it should work again: delete "token" from '
                        f'{self.cfg["config_path"]} and start it (it asks for a new one with the joined family '
                        'folder\'s token)')
            raise MemberError(f'the host board at {self.cfg["url"]} did not answer: {e}{hint}') from None
        self.contacted(True, 'answered')
        return got

    def own_token(self):
        """R16747: swap a member's device token for a machine token of this executor's own and keep it in the
        config. An older host has none to give: the device token goes on there."""
        if not self.cfg['token'].startswith(members.TOKEN_PREFIX) \
                or not self.ask(memberwork.VERSION_PATH).get('machine_tokens'):
            return
        got = self.ask(memberwork.MACHINE_PATH, {'device': self.cfg['name']})
        self.cfg['token'] = got['token']
        self.repo.env = self.knowledge.env = git_env(self.cfg)
        try:
            save_token(self.cfg['config_path'], got['token'])
        except (OSError, ValueError) as e:
            self.say('token', f'this executor has its own token now, but it could not be written to '
                              f'{self.cfg["config_path"]} ({e}): the next start asks for another one')
            return
        self.out(f'[{time.strftime("%H:%M:%S")}] this executor has its own token now ({got["device"]}), kept in '
                 f'{self.cfg["config_path"]}; your device\'s token stays with your console')

    def ask_member(self):
        """-> this token's member name (the host's cards reply names it; R14531). An older host names none."""
        got = self.ask('/api/member/cards')
        self.machine = got.get('machine')
        member = got.get('member')
        if not member:
            raise MemberError(f'the host board at {self.cfg["url"]} does not say whose token this is: the owner\'s '
                              'brickyard is older than this executor; asked again at the next start')
        return member

    def prepare(self, self_update=False):
        """Clones up to date, the family folder, the member name, the RemoteBoard settings file. -> (family_dir,
        settings path, policy overrides). A code clone that cannot be pulled raises (nothing to work in).
        self_update (R14574, the launcher's child): when it runs from the clone, restart on new code it pulls, and
        install the clone's dependencies when they changed (sync_deps); a host refusing this api raises Restart
        when the pull brought newer code."""
        os.makedirs(self.fdir, exist_ok=True)
        if self_update and os.path.isdir(os.path.join(self.repo.path, '.git')):
            self.enable_self_update()
        self.repo.pull()
        if self_update and not self.started_head:
            self.enable_self_update()       # the first start: the clone came with this pull
        if self.started_head:
            sync_deps(self.repo.path, self.cfg['home'], out=self.out)
            try:
                self.checked_code = self.repo.head()
            except MemberError:
                pass
        self.adopt_old_knowledge()
        self.pull_knowledge()
        self.check_identity()
        self.own_token()
        self.member = self.ask_member()
        write_json(self.remote_path, self.settings())
        self.save_status()
        return self.fdir, self.remote_path, policy_overrides(self.cfg, self.repo.base)

    # ---- after every tick
    def save_status(self, working=(), spent=0.0, every_s=None):
        """home/status.json, for the member's console (console_status) and `runner status`: rewritten after every
        tick and every STATUS_EVERY_S, so its `t` says the executor is alive; every_s is the console's
        staleness yardstick."""
        st = {'t': self.clock(), 'url': self.cfg['url'], 'family': self.cfg['family'], 'member': self.member,
              'problems': dict(self.problems), 'working': sorted(working), 'spent_today': round(float(spent), 4),
              'usd_per_day': self.cfg['usd_per_day'], 'name': self.cfg['name'], 'pid': os.getpid(),
              'started': self.started, 'every_s': every_s or STATUS_EVERY_S, 'contact': self.contact,
              'stopped': self.stopped, 'executor': True}
        write_json(os.path.join(self.cfg['home'], 'status.json'), st)
        from . import wakeup
        wakeup.ring_console(self.cfg['home'])   # R14211: the member's console tells its open page

    def after_tick(self, error=None, every_s=None):
        """The executor's status after one tick: the host answered (error None) or not, the cards its instances
        hold, today's spend, the budget line."""
        from .daemon.registry import Registry, day_of
        if error is None:
            self.contacted(True, 'answered')
            self.clear('host', f'the host board at {self.cfg["url"]} answers again')
        else:
            self.contacted(False, str(error))
            self.say('host', f'cannot reach the host board: {error}; tried again by itself (instances go on)')
        reg = Registry(self.fdir, dry_run=True)
        working = {r.get('preclaimed') or r.get('kcard') for r in reg.active()} - {None}
        spent = reg.spent_on(day_of(self.clock()))
        cap = self.cfg['usd_per_day']
        if cap is not None and spent >= float(cap):
            self.say('budget', f'today\'s spend ${spent:.2f} reached usd_per_day ${float(cap):.2f} in '
                               f'{self.cfg.get("config_path") or "the config"}: no new cards until tomorrow')
        else:
            self.clear('budget')
        self.save_status(working, spent, every_s)


# ------------------------------------------------------------------ self-update (R10306-1, R14574)
def clone_deps(clone):
    """-> the [project] dependencies of the clone's pyproject.toml, sorted."""
    import tomllib
    with open(os.path.join(clone, 'pyproject.toml'), 'rb') as fh:
        deps = (tomllib.load(fh).get('project') or {}).get('dependencies') or []
    return sorted(str(d) for d in deps)


def pip_install(deps):
    import sys
    return subprocess.call([sys.executable, '-m', 'pip', 'install', *deps], **quiet_kw())


def sync_deps(clone, home, install=pip_install, out=print):
    """Install the clone's dependencies only when they differ from the ones installed last (home/deps.json).
    -> True installed / recorded, False unchanged, None failed or no pyproject."""
    try:
        deps = clone_deps(clone)
    except (OSError, ValueError):
        return None
    path = os.path.join(home, 'deps.json')
    try:
        with open(path, encoding='utf-8') as fh:
            if json.load(fh) == deps:
                return False
    except (OSError, ValueError):
        pass
    if deps:
        out(f'executor: the clone\'s dependencies changed: pip install {" ".join(deps)}')
        rc = install(deps)
        if rc:
            out(f'executor: installing them failed (exit {rc}); going on, tried again at the next start')
            return None
    write_json(path, deps)
    return True


def executor_argv(config_path, extra=()):
    """-> the daemon's arguments of a member's executor on runner.json `config_path`."""
    return ['executor', '--member', config_path, *extra]


def supervise(cfg, argv, call=None, out=print):
    """R14574 (the runner's launcher, R10306-1): pull the clone and start `python -m brickyard.daemon <argv>` (the
    executor) as a child on the clone's brickyard (PYTHONPATH=<clone>/src; else on this copy), cwd home (a brickyard
    folder in the member's current directory would come before PYTHONPATH), one launcher per home
    (home/launcher.lock). Its exit RESTART (new code, no card in hand) starts it again. -> the child's exit code."""
    import sys
    from . import launcher
    repo = Repo(cfg['repo'], cfg['home'], cfg['base'], git_env(cfg))

    def command(n):
        repo.env = git_env(dict(cfg, token=read_token(cfg)))     # R16747: the child has its own token by now
        try:
            repo.pull()
        except MemberError as e:
            out(f'executor: could not update the clone ({e}); starting on what it has')
        root = repo.code_root() or PKG_ROOT
        if n:
            out(f'executor: restarting on the clone\'s new code ({root})')
        env = dict(os.environ, PYTHONPATH=os.pathsep.join(p for p in (root, os.environ.get('PYTHONPATH')) if p))
        os.makedirs(cfg['home'], exist_ok=True)
        return [sys.executable, '-m', 'brickyard.daemon', *argv], env, cfg['home']
    watch_self(cfg, out)
    rc = launcher.supervise(command, os.path.join(cfg['home'], 'launcher.lock'), call=call, out=out,
                            name='executor launcher', guard=rollback.Guard(
                                repo.path, f'executor ({cfg["family"]})', runs=lambda: bool(repo.code_root())))
    if rc != launcher.BUSY:
        ended(cfg, rc, out)
    return rc


def renew(cfg, argv):
    """R19954: launcher.renew for a member's executor that runs from its clone. -> True: exit now."""
    import sys
    from . import launcher
    if not launcher.OLD:
        return False
    root = Repo(cfg['repo'], cfg['home'], cfg['base']).code_root()
    if not root or os.path.normcase(os.path.abspath(root)) != os.path.normcase(PKG_ROOT):
        return False
    env = dict(os.environ, PYTHONPATH=os.pathsep.join(p for p in (root, os.environ.get('PYTHONPATH')) if p))
    return launcher.renew('brickyard.daemon', argv, os.path.join(cfg['home'], 'executor.log'),
                          command=([sys.executable, '-m', 'brickyard.daemon', *argv], env, cfg['home']))


def watch_self(cfg, out=print):
    """R14498: the launcher puts this executor on the machine's watchdog list (watchdog.watch_member) and makes sure
    the machine's watchdog task exists ($AB_WATCHDOG_TASK=off: tests), so a crash is restarted by the watchdog.
    Started by the member (not by the watchdog, FROM_WATCHDOG_ENV): its crash streak starts over."""
    from .daemon import watchdog
    fresh = not os.environ.pop(watchdog.FROM_WATCHDOG_ENV, None)
    try:
        watchdog.watch_member(cfg.get('config_path') or CONFIG, cfg['home'], fresh=fresh)
        if os.environ.get('AB_WATCHDOG_TASK') != 'off':
            ok, msg = watchdog.ensure_machine_task()
            if not ok:
                out(f'executor: the machine\'s watchdog task is not registered ({msg}): a crash is not restarted')
    except Exception as e:      # noqa: BLE001 - the executor runs without it
        out(f'executor: could not register with the machine\'s watchdog ({e!r}): a crash is not restarted')


def ended(cfg, rc, out=print):
    """R14498: the launcher ended with the child's exit code `rc`: home/last_exit.json (the watchdog names it); 0 (a
    stop: Ctrl-C, the executor ended itself) takes it off the watchdog list, anything else is a crash it restarts."""
    from .daemon import watchdog
    try:
        write_json(os.path.join(cfg['home'], 'last_exit.json'), {'t': time.time(), 'rc': rc})
        if rc == 0:
            watchdog.unwatch_member(cfg.get('config_path') or CONFIG)
        else:
            out(f'executor launcher: the executor exited with {rc}; the machine\'s watchdog starts it again')
    except Exception as e:      # noqa: BLE001
        out(f'executor launcher: could not record the exit ({e!r})')


def console_status(config=None, clock=time.time):
    """R10582 (R10564-5): this machine's executor as the member's console shows it beside a shared board: the config
    it would run with (only its `home` is read: the console must not fail on a half-written config), its
    status.json and whether it still runs (rewritten every every_s at least: not older than two of them)."""
    path = os.path.expanduser(config or CONFIG)
    home, configured = DEFAULTS['home'], os.path.exists(path)
    try:
        with open(path, encoding='utf-8-sig') as fh:
            home = (json.load(fh) or {}).get('home') or home
    except (OSError, ValueError, AttributeError):
        pass
    home = os.path.abspath(os.path.expanduser(home))
    try:
        with open(os.path.join(home, 'status.json'), encoding='utf-8') as fh:
            st = json.load(fh)
    except (OSError, ValueError):
        st = None
    if not isinstance(st, dict) or not isinstance(st.get('t'), (int, float)):
        return {'config': path, 'configured': configured, 'home': home, 'status': None, 'running': False}
    age = max(0.0, clock() - st['t'])
    every = st.get('every_s') if isinstance(st.get('every_s'), (int, float)) else STATUS_EVERY_S
    running = not st.get('stopped') and age <= 2 * every + 30
    return {'config': path, 'configured': configured, 'home': home, 'status': st, 'running': running,
            'age_s': round(age)}


def console_family_dir(status):
    """R14736 (R14532-2): the executor's family folder (home/<family>: its registry, briefs and turn records) that
    console_status `status` names, for the member's own console to show its instances; None before the executor
    wrote a status there or when the folder is gone."""
    st = (status or {}).get('status') or {}
    fam, home = st.get('family'), (status or {}).get('home')
    if not isinstance(fam, str) or not fam or not home or '/' in fam or '\\' in fam or fam in ('.', '..'):
        return None
    d = os.path.join(home, fam)
    return d if os.path.isdir(d) else None


def show_status(home, out=print):
    try:
        with open(os.path.join(home, 'status.json'), encoding='utf-8') as fh:
            st = json.load(fh)
    except (OSError, ValueError):
        out('no status yet: the executor has not run in this home')
        return 1
    out(f'board {st["family"]} at {st["url"]} (as of {time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(st["t"]))})')
    out('working on: ' + (', '.join(st['working']) or 'nothing'))
    c = st.get('contact')
    if c:
        out(f'last call to the host ({time.strftime("%H:%M:%S", time.localtime(c["t"]))}): '
            + ('ok' if c['ok'] else 'failed: ' + c['msg']))
    cap = st.get('usd_per_day')
    out(f'spent today: ${st["spent_today"]:.2f}' + (f' of ${float(cap):.2f}' if cap is not None else ''))
    for msg in st['problems'].values():
        out('! ' + msg)
    return 0
