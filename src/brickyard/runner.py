"""A member's runner (R9179, R9045-3; rule in knowledge shared-board-options, host API in member-runner-api).

Runs on a member's own machine, for one shared board served by its owner's console (memberwork's
/api/member/* over the public address, the member's token). Each member spends their own quota (R9072): the
agents it starts use this machine's own login. The agent command is the config's `agent`, else the
`runner_agent` of the adapter adapters/default_runtime.json names, read from the runner's clone.

Loop (`run`): ask the host for this member's cards (R10318: held by the host up to hold_s until one is ready,
asked again at once; R14214: cooperate off is held too; no free slot: not asked until a card's thread ends; over
budget: not asked until tomorrow; a host that does not hold, an unreachable host or a ready card it could not
claim: again after poll_s); claim the ready ones up to
max_concurrent_turns and while today's spend is under usd_per_day (both from this machine's config, never the
host's); work each in a thread:
  1. pull the runner's own clone of the code repository, and its clone of the family's knowledge repository
     (R11202: knowledge/ and skills/ live there, not in the code repository; home/knowledge-repo; a pull that
     fails is shown and the card goes on with the knowledge it has). R11547-1 / R12045: both come only from the
     host's git service (brickyard.gitserve: <url>/git/<family>/code and /knowledge, the member token as a request
     header, git_env); a config file still naming repo / knowledge_repo (the old GitHub setup) is refused;
  2. open a worktree on branch ab/<id> (from origin/ab/<id> when an earlier run pushed one, else origin/<base>);
  3. write the card's AB_REMOTE file (home/remote/<id>.json: url, family, token, instance, clone, knowledge,
     worktree, base; brickyard.remote) and start the agent there with AB_REMOTE pointing at it, so its `ab show /
     post / done` reach the host's API; the brief on stdin is the daemon's start brief (daemon.briefs.start_brief)
     fed by remote.preclaim (the host's text of the card, knowledge hints matched on the clone) plus setup
     steps for a member's machine; heartbeats keep the claim alive meanwhile;
  4. the agent hands the card in itself (R9707): its `ab done` runs the checks, pushes ab/<id> when the
     branch has commits and posts the fields; the runner never hands in. Afterwards the runner asks the host
     whether the card is done: still claimed by this runner -> released (it goes back to the member's queue,
     the local branch is kept for the next try);
  5. remove the worktree and the AB_REMOTE file (it holds the token).
Only ab/<id> is ever pushed, never master: remote.delivery pushes only that refspec, and the runner's clone
carries a pre-push hook refusing any other ref (core.hooksPath set on the clone); the host's git service refuses
any other push too (gitserve's pre-receive hook).

What the member sees (printed when it changes, and in home/status.json for `status`): the host board cannot
be reached (retried every poll), the owner switched cooperate off (no new claims; cards in hand finish), the
merge queue is stopped or blocked (the host's reason), today's spend reached usd_per_day, a card that failed,
git's user.email missing or not a GitHub noreply address (R12041: shown, never changed for the member).

Self-update (R10306-1): `run` is a small launcher (supervise) that pulls the clone and starts the runner proper as a
child process on the clone's brickyard (PYTHONPATH=<clone>/src, when the clone is brickyard's own repository; else
on the copy the launcher runs from, without self-update). The agents' `ab` runs from the clone too. R14214: the
host's cards reply names the sha of the code its members clone (host.code); one the child did not start on makes it
pull the clone while no card is in hand (a card's start pulls it as well); on a new HEAD it exits with RESTART and
the launcher starts it again on the new code. Only a host that names no sha (older) leaves the child pulling every
update_s to find out. The child installs the clone's pyproject dependencies
only when they differ from the ones it last installed (home/deps.json). R10306-3: when the host refuses the runner's api number (409, memberwork.check_api) and speaks
a newer one, the runner pulls the clone at once and restarts on a new HEAD (when no card is in hand), instead of
only printing the refusal; no newer master yet, a host older than the runner, or a runner not started from its
clone: it says which, and asks again every poll.

Config: a JSON file (default ~/.brickyard/runner.json, --config), keys in DEFAULTS. url + token + family may
instead come from `family_dir`, a family folder on this machine that joined the board (members.coordinator).

CLI: python -m brickyard.runner [--config PATH] run | once | status
"""
import argparse
import datetime
import json
import os
import re
import socket
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request

from . import gitserve, launcher, members, memberwork, remote
from .lock import FileLock
from .winproc import quiet_kw

CONFIG = os.path.join('~', '.brickyard', 'runner.json')
DEFAULTS = {
    'url': members.PUBLIC_URL,     # the owner's console, as members reach it
    'family': None,                # the board's family name on the host
    'token': None,                 # this member's token (abm_...)
    'family_dir': None,            # or: a family folder here that joined the board (url, token, family)
    'base': None,                  # R11349: null = the code repository's default branch (origin/HEAD); or a name
    'home': os.path.join('~', '.brickyard', 'runner'),   # clone, worktrees, results, pending, status, spend
    'name': None,                  # this runner's name in instance ids (default: the host name)
    'max_concurrent_turns': 1,
    'usd_per_day': None,           # null: no cap
    'poll_s': 30,
    'hold_s': memberwork.HOLD_MAX_S,   # R10318: ask the host to hold the cards call this long (0: plain polling)
    'heartbeat_s': 120,
    'lease_s': memberwork.MEMBER_LEASE_S,
    'turn_timeout_s': 3600,
    'agent': None,                 # the agent command (brief on stdin); null: Repo.default_agent
    'update_s': 300,               # R10306-1: check the clone for a new master this often when idle (0: never);
                                   # R14214: only until the host names its code sha in a cards reply
}
RESTART = launcher.RESTART        # the child's exit code asking the launcher to start it again on the new code
CHILD_ENV = launcher.ENV
PRE_PUSH = """#!/bin/sh
# brickyard runner (R9179): this clone pushes only card branches ab/<id>, never master or another branch
while read local_ref local_sha remote_ref remote_sha; do
  case "$remote_ref" in
    refs/heads/ab/*) ;;
    *) echo "brickyard runner: refusing to push $remote_ref (only refs/heads/ab/<card id>)" >&2; exit 1;;
  esac
done
exit 0
"""
ID_RE = re.compile(r'[A-Z]\d+')
NOREPLY_RE = re.compile(r'^(\d+\+)?[^@\s]+@users\.noreply\.github\.com$', re.I)   # GitHub's private commit email
API_REFUSED_RE = re.compile(r'this host speaks api (\d+)')    # memberwork.check_api's 409 (R10306-3)


class RunnerError(Exception):
    pass


class Unreachable(RunnerError):
    """The host board did not answer (network, tunnel, console down)."""


class HostError(RunnerError):
    def __init__(self, http, msg):
        super().__init__(f'{http}: {msg}')
        self.http, self.msg = http, msg


# ------------------------------------------------------------------ config
def load_config(path=None, override=None):
    path = os.path.expanduser(path or CONFIG)
    cfg = dict(DEFAULTS)
    if os.path.exists(path):
        with open(path, encoding='utf-8-sig') as fh:
            data = json.load(fh)
        if not isinstance(data, dict):
            raise RunnerError(f'{path}: not a JSON object')
        old = [k for k in ('repo', 'knowledge_repo') if k in data]
        if old:   # R12045 (R11511-3): the old setup's GitHub URLs; both clones now come only from the host
            raise RunnerError(f'{path}: delete {" and ".join(old)}: the code and the knowledge now come only from '
                              'the host\'s address (no GitHub clone URL, no collaborator invite), the runner '
                              'repoints its clones by itself')
        unknown = sorted(set(data) - set(DEFAULTS))
        if unknown:
            raise RunnerError(f'{path}: unknown keys {", ".join(unknown)} (known: {", ".join(DEFAULTS)})')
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
        raise RunnerError(f'{path}: set {", ".join(missing)} (the token and family name come with joining the '
                          'board)')
    # R11547-1 / R12045: both clones come only from the host's git service, the member token in a request header
    # (git_env); `override` may name other URLs (tests), the config file may not
    cfg['repo'] = cfg.get('repo') or gitserve.remote_url(cfg['url'], cfg['family'], 'code')
    cfg['knowledge_repo'] = cfg.get('knowledge_repo') or gitserve.remote_url(cfg['url'], cfg['family'], 'knowledge')
    cfg['home'] = os.path.abspath(os.path.expanduser(cfg['home']))
    cfg['name'] = re.sub(r'[^A-Za-z0-9_-]', '', cfg['name'] or socket.gethostname())[:20] or 'runner'
    return cfg


# ------------------------------------------------------------------ the host board
class Host:
    def __init__(self, url, family, token, timeout=20):
        self.url, self.family, self.token, self.timeout = url.rstrip('/'), family, token, timeout

    def call(self, path, body=None, timeout=None):
        from urllib.parse import quote
        data = dict(body or {}, api=memberwork.API_VERSION, family=self.family)
        req = urllib.request.Request(
            f'{self.url}{path}?family={quote(self.family)}', data=json.dumps(data).encode('utf-8'), method='POST',
            headers={'Content-Type': 'application/json', 'X-AB-UI': '1', 'X-AB-Member': '1',
                     'Authorization': f'Bearer {self.token}'})
        try:
            with urllib.request.urlopen(req, timeout=timeout or self.timeout) as r:
                return json.loads(r.read().decode('utf-8') or '{}')
        except urllib.error.HTTPError as e:
            with e:
                raw = e.read().decode('utf-8', 'replace')
            try:
                msg = json.loads(raw).get('error') or raw
            except ValueError:
                msg = raw[:300]
            if e.code in (502, 503, 504):     # the tunnel is up, the console behind it is not
                raise Unreachable(f'{self.url} answers {e.code}: the owner\'s console is not running') from None
            raise HostError(e.code, msg) from None
        except (urllib.error.URLError, OSError, ValueError) as e:
            raise Unreachable(f'cannot reach the host board at {self.url}: {getattr(e, "reason", e)}') from None


# ------------------------------------------------------------------ the runner's clone
def git_env(cfg):
    """R11547-1: -> the environment of the clones' git calls: the member token as a request header for the host's
    git service only (gitserve.auth_env); a clone of another URL gets nothing from it."""
    return gitserve.auth_env(cfg['url'], cfg['token'])


def git(args, cwd, timeout=600, env=None):
    p = subprocess.run(['git', *args], cwd=cwd, capture_output=True, text=True, encoding='utf-8',
                       errors='replace', timeout=timeout, env=env, **quiet_kw())
    if p.returncode:
        raise RunnerError(f'git {" ".join(args)}: {(p.stderr or p.stdout).strip()[:500]}')
    return p.stdout.strip()


class Repo:
    """The runner's own clone (home/repo) and one worktree per card (home/wt/<id>, branch ab/<id>)."""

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
            except RunnerError:
                pass
        hooks = os.path.join(self.path, '.git', 'hooks')
        os.makedirs(hooks, exist_ok=True)
        with open(os.path.join(hooks, 'pre-push'), 'w', encoding='utf-8', newline='\n') as fh:
            fh.write(PRE_PUSH)
        git(['config', 'core.hooksPath', hooks.replace('\\', '/')], cwd=self.path)   # over a global hooksPath

    def resolve(self):
        """R11349 -> the base branch: the config's `base` when it names one (it must exist on origin: else a clear
        error, e.g. an old base=master after the repository moved to main), else origin's default branch
        (refs/remotes/origin/HEAD, asked of the remote once when the clone has none)."""
        if self.want:
            if not self._has(f'refs/remotes/origin/{self.want}'):
                raise RunnerError(
                    f'runner.json says base={self.want}, but {self.url} has no branch {self.want}'
                    f'{" (its default branch is " + self._default() + ")" if self._default() else ""}: '
                    f'delete the "base" line (the runner then follows the remote\'s default branch) or name a branch it has')
            return self.want
        name = self._default()
        if not name:
            git(['remote', 'set-head', 'origin', '--auto'], cwd=self.path, timeout=1800, env=self.env)
            name = self._default()
        if not name:
            raise RunnerError(f'{self.url}: cannot tell its default branch; set "base" in runner.json')
        return name

    def _default(self):
        try:
            ref = git(['symbolic-ref', '--quiet', 'refs/remotes/origin/HEAD'], cwd=self.path)
        except RunnerError:
            return ''
        name = ref[len('refs/remotes/origin/'):] if ref.startswith('refs/remotes/origin/') else ''
        return name if name and self._has(ref) else ''

    def pull(self):
        """Fetch origin and move the clone's checkout to origin/<base> (fast-forward only; R11349: a checkout on
        another branch, e.g. master after base became main, is switched to base first)."""
        with self.lock:
            self.ensure()
            git(['fetch', '--prune', 'origin'], cwd=self.path, timeout=1800, env=self.env)
            self.base = self.resolve()
            if git(['rev-parse', '--abbrev-ref', 'HEAD'], cwd=self.path) != self.base:
                git(['checkout', '-q', '-B', self.base, '--track', f'origin/{self.base}'], cwd=self.path)
            git(['merge', '--ff-only', f'origin/{self.base}'], cwd=self.path)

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

    def adapter(self):
        """-> adapter.json of the adapter adapters/default_runtime.json names, from this clone."""
        with open(os.path.join(self.path, 'adapters', 'default_runtime.json'), encoding='utf-8') as fh:
            folder = os.path.dirname(json.load(fh)['adapter'].split(':')[0])
        with open(os.path.join(self.path, folder, 'adapter.json'), encoding='utf-8') as fh:
            return json.load(fh)

    def pick_args(self):
        """R10226: -> the adapter's `runner_pick` ({'model'|'effort': [arg, ...] with '{}' for the value,
        'refused': {'model'|'effort': regex of the agent's output when this machine cannot take it}}), else {}."""
        try:
            spec = self.adapter().get('runner_pick')
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            return {}
        return spec if isinstance(spec, dict) else {}

    def own_picks(self):
        """R12888-1 (R12926): -> {'model'?, 'effort'?} this member's own console starts its work with by default:
        the model of this machine's accounts file (the console's `Default (<model>)`; none = the CLI's own) and
        the clone adapter's `default_effort` (`Default (medium)`). A card's model / effort is the owner's own
        setting and never reaches here (memberwork._row)."""
        from . import accounts
        out = {}
        try:
            m = accounts.model()
        except (OSError, ValueError, TypeError, AttributeError):
            m = None
        try:
            e = self.adapter().get('default_effort')
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            e = None
        for k, v in (('model', m), ('effort', e)):
            if isinstance(v, str) and v.strip():
                out[k] = v.strip()
        return out

    def default_agent(self):
        """-> the `runner_agent` command of the adapter adapters/default_runtime.json names, from this clone."""
        try:
            cmd = self.adapter()['runner_agent']
        except (OSError, ValueError, KeyError, TypeError, AttributeError) as e:
            raise RunnerError(f'no agent command: set "agent" in the config (the clone names none: {e!r})') from None
        if not (isinstance(cmd, list) and cmd and all(isinstance(x, str) for x in cmd)):
            raise RunnerError('the adapter\'s runner_agent is not a list of strings: set "agent" in the config')
        return cmd

    def email(self):
        """R12041: -> the user.email the agents' commits in this clone carry (its own config, else the global
        one), '' when none is set."""
        try:
            return git(['config', 'user.email'], cwd=self.path)
        except RunnerError:
            return ''

    def head(self):
        return git(['rev-parse', 'HEAD'], cwd=self.path)

    def code_root(self):
        """R10306-1: -> <clone>/src when the clone is brickyard's own repository (the runner can run from it)."""
        src = os.path.join(self.path, 'src')
        return src if os.path.isfile(os.path.join(src, 'brickyard', 'runner.py')) else None

    def drop(self, item_id):
        path = os.path.join(self.home, 'wt', item_id)
        with self.lock:
            try:
                git(['worktree', 'remove', '--force', path], cwd=self.path)
            except RunnerError:
                pass
            try:
                git(['branch', '-D', f'ab/{item_id}'], cwd=self.path)
            except RunnerError:
                pass


class KnowledgeRepo:
    """R11202 (R11095-1b): the runner's clone of the family's knowledge repository (home/knowledge-repo), the
    knowledge home (knowledge/, skills/) of the runner's own briefs. R12075: a card's agent writes in a worktree of
    its own (worktree: home/kwt/<id>, branch ab/<id>), never in the clone's checkout; its `ab done` pushes that
    branch to the host (remote.knowledge_delivery), which takes it into the knowledge repository."""

    def __init__(self, url, home, env=None):
        self.url, self.home, self.env = url, home, env
        self.path = os.path.join(home, 'knowledge-repo')
        self.lock = threading.Lock()

    def pull(self):
        """Clone it when missing, else fetch origin and fast-forward the checked-out branch to its upstream
        (R11547-1: a clone of another URL, the old GitHub one, follows the config's)."""
        with self.lock:
            if not os.path.isdir(os.path.join(self.path, '.git')):
                os.makedirs(self.home, exist_ok=True)
                git(['clone', '--no-tags', self.url, self.path], cwd=self.home, timeout=1800, env=self.env)
                return
            if git(['remote', 'get-url', 'origin'], cwd=self.path) != self.url:
                git(['remote', 'set-url', 'origin', self.url], cwd=self.path)
            git(['fetch', '--prune', 'origin'], cwd=self.path, timeout=1800, env=self.env)
            git(['merge', '--ff-only', '@{u}'], cwd=self.path)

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
                except RunnerError:
                    pass


def _has(repo, ref):
    try:
        git(['rev-parse', '--verify', '--quiet', ref + '^{commit}'], cwd=repo)
        return True
    except RunnerError:
        return False


# ------------------------------------------------------------------ the agent
PKG_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))   # the folder brickyard is imported from


def ab_cmd():
    """The `ab` command an agent on this machine types: this runner's Python with the brickyard it runs."""
    exe = sys.executable.replace('\\', '/')
    return (f'"{exe}"' if ' ' in exe else exe) + ' -m brickyard'


def remote_cfg(cfg, inst, clone, worktree=None, knowledge=None, base=None, knowledge_base=None):
    """-> the AB_REMOTE settings (brickyard.remote) for runner instance `inst`; `worktree` on a card's file,
    `knowledge` = the knowledge clone (R11202) when the config names a knowledge_repo, on a card's file its
    knowledge worktree and `knowledge_base` where that started (R12075); `base` the branch the clone resolved
    (Repo.base; R11349: none yet -> origin/HEAD, the remote's default branch)."""
    b = base or cfg.get('base')
    out = {'url': cfg['url'], 'family': cfg['family'], 'token': cfg['token'], 'instance': inst,
           'clone': clone, 'base': f'origin/{b}' if b else 'origin/HEAD'}
    if knowledge:
        out['knowledge'] = knowledge
    if knowledge and knowledge_base:
        out['knowledge_base'] = knowledge_base
    if worktree:
        out['worktree'] = worktree
    return out


def write_json(path, data):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + '.tmp'
    with open(tmp, 'w', encoding='utf-8') as fh:
        json.dump(data, fh, ensure_ascii=False, indent=1)
    os.replace(tmp, path)


def setup_steps(cid, wt, base, scratch):
    """The start brief's setup steps on a member's machine (in place of a runtime's)."""
    return [f'You work on a board member\'s own machine, in the git worktree {wt} (branch ab/{cid}, from {base}). '
            'The board is on its owner\'s machine: `ab show`, `ab post` and `ab done` reach it over its API '
            '(AB_REMOTE is set for you) and `ab plan knowledge` reads this machine\'s clone of the knowledge '
            'repository; other board commands (`ab wait`, '
            f'claim, ...) are not available here: post what is left as a card (`ab post --parent {cid}`) or say it '
            'in your `ab done` explain. Temp files go in ' + scratch + ', never in the worktree.',
            f'Commit on ab/{cid} in that worktree, message starting `{cid}: `. Never push, switch branch or touch '
            f'master: `ab done {cid} --fields-file <file>` checks the result, pushes ab/{cid} (only that branch) '
            'when it has commits, and hands the card in; when it refuses, fix what it names and run it again. A '
            'question that needs no change: commit nothing.',
            f'Knowledge you write goes in the knowledge folder the brief names (this card\'s own worktree of the '
            f'knowledge clone, branch ab/{cid}): commit it there; `ab done` pushes it to the host, which merges it '
            'into the knowledge repository when the card takes effect.']


def start_brief(card, cfg, rcfg, scratch):
    """The agent's brief: the daemon's start brief for the card, read from the host (remote.preclaim)."""
    from .daemon import briefs, policy
    pre = remote.preclaim(rcfg, card['id'])
    ab = ab_cmd()
    clone = rcfg['clone'].replace('\\', '/')
    # the family as a folder inside the clone: its own skills are found in the knowledge clone (knowledge.home goes
    # to the AB_REMOTE file's knowledge, R11202), and its name is the board's family name. R12959: the approval
    # classes come from the same clone (the family's .brickyard repository), not from this machine's policy.
    return briefs.start_brief(policy.member_policy(rcfg.get('knowledge')),
                              {'ab': ab, 'handoff': ab, 'rules': None, 'lint': None},
                              setup_steps(card['id'], rcfg['worktree'], rcfg['base'], scratch),
                              os.path.join(rcfg['clone'], cfg['family']), card.get('to') or cfg['family'],
                              cfg['url'], clone, False, preclaim=pre)


def refused_pick(spec, key, output):
    """R10226: whether the agent's output says this machine cannot take its default `key` (model / effort)."""
    pat = (spec.get('refused') or {}).get(key) if isinstance(spec.get('refused'), dict) else None
    try:
        return bool(pat) and re.search(pat, output or '', re.I) is not None
    except re.error:
        return False


def pick_note(dropped):
    """R10226: the brief's first lines when this machine's default model / effort could not be used."""
    if not dropped:
        return ''
    what = '; '.join(f'{k} {v} ({why})' for k, v, why in dropped)
    return (f'Note from the runner: this machine\'s default {what} could not be used, so you run on the agent '
            'CLI\'s own default instead. Say so in one sentence in your `ab done` explain.\n\n')


def run_agent(cmd, prompt, cwd, env, timeout):
    """Start the agent (this machine's own login) with the brief on stdin -> (exit code, cost in USD, tail of
    its output). The cost is read from `--output-format json`'s total_cost_usd when present."""
    p = subprocess.run(cmd, input=prompt, cwd=cwd, env=env, capture_output=True, text=True, encoding='utf-8',
                       errors='replace', timeout=timeout, **quiet_kw())
    cost = 0.0
    for line in reversed((p.stdout or '').strip().splitlines()):
        try:
            j = json.loads(line)
        except ValueError:
            continue
        if isinstance(j, dict) and isinstance(j.get('total_cost_usd'), (int, float)):
            cost = float(j['total_cost_usd'])
            break
    return p.returncode, cost, ((p.stderr or '') + (p.stdout or ''))[-800:]


# ------------------------------------------------------------------ the runner
class Runner:
    def __init__(self, cfg, host=None, repo=None, agent=run_agent, out=None, clock=time.time):
        self.cfg, self.agent, self.clock = cfg, agent, clock
        self.host = host or Host(cfg['url'], cfg['family'], cfg['token'])
        env = git_env(cfg)
        self.repo = repo or Repo(cfg['repo'], cfg['home'], cfg['base'], env)
        self.knowledge = (KnowledgeRepo(cfg['knowledge_repo'], cfg['home'], env) if cfg.get('knowledge_repo')
                          else None)
        self.out = out or (lambda s: print(s, flush=True))
        self.home = cfg['home']
        self.problems = {}      # key -> message shown to the member
        self.working = {}       # card id -> thread
        self.lock = threading.RLock()
        self.wake = threading.Event()   # R10318: a card's thread ended: a slot is free, ask the host now
        self.next_wait = cfg['poll_s']  # set by tick: 0 = ask again at once (the host held the call)
        self.started = clock()          # R10582: shown in the member's console (status.json)
        self.contact = None             # R10582: the last call to the host: {t, ok, msg}
        self.stopped = False            # R10582: set when `run` ends, so the console says "stopped" at once
        for d in ('remote', 'scratch'):
            os.makedirs(os.path.join(self.home, d), exist_ok=True)

    def use_clone_knowledge(self):
        """Point this process's AB_REMOTE at a runner-wide file, so the briefs' knowledge hints and skills
        (knowledge.home) are read from the runner's knowledge clone (main calls it; the agents get their card's
        own file)."""
        self.pull_knowledge()
        path = os.path.join(self.home, 'remote', 'runner.json')
        write_json(path, remote_cfg(self.cfg, self.cfg['name'], self.repo.path, knowledge=self.knowledge_path(),
                                    base=self.repo.base))
        os.environ[remote.ENV] = path

    def knowledge_path(self):
        return self.knowledge.path if self.knowledge else None

    def knowledge_worktree(self, cid):
        """R12075 -> (folder, base) the card's agent reads and writes knowledge in: its own worktree of the knowledge
        clone (KnowledgeRepo.worktree); (the clone, None) when that cannot be made (no clone yet: shown, the card
        goes on reading what there is, and writes no knowledge back); (None, None) without a knowledge_repo."""
        if not self.knowledge:
            return None, None
        if not os.path.isdir(os.path.join(self.knowledge.path, '.git')):
            return self.knowledge.path, None        # pull_knowledge said why already
        try:
            return self.knowledge.worktree(cid)
        except (RunnerError, OSError) as e:
            self.say('knowledge', f'could not open a knowledge worktree for {cid}: {e} (the card goes on; knowledge '
                                  'it writes is not sent back)')
            return self.knowledge.path, None

    def pull_knowledge(self):
        """R11202: clone / update the knowledge clone. Failing (offline, no access yet) is shown, never stops a
        card: its agent reads the knowledge the clone already has."""
        if not self.knowledge:
            self.say('knowledge', 'no knowledge clone: your cards run without the family\'s knowledge and skills')
            return
        try:
            self.knowledge.pull()
        except (RunnerError, OSError, subprocess.SubprocessError) as e:
            self.say('knowledge', f'could not update the knowledge clone {self.knowledge.path}: {e} (cards go on '
                                  'with what it has)')
            return
        self.clear('knowledge', 'the knowledge clone is up to date again')

    def check_identity(self):
        """R12041 (R11506-1): GitHub credits a commit to the account whose email it carries, so the member's cards
        count as theirs only with an email on their account; the GitHub noreply address keeps a private one out of
        the public history. Only shown (status and console), never changed for the member (R11506)."""
        try:
            email = self.repo.email()
        except (OSError, subprocess.SubprocessError):
            return
        if not email:
            self.say('identity', f'git has no user.email for the clone {self.repo.path}: your cards\' commits will '
                                 'not be credited to your GitHub account. Set your GitHub noreply address (GitHub > '
                                 'Settings > Emails, "<id>+<login>@users.noreply.github.com"): '
                                 'git config --global user.email <that address>')
        elif not NOREPLY_RE.match(email):
            self.say('identity', f'your cards\' commits carry user.email {email}: it becomes public in the '
                                 'repository\'s history, and GitHub credits them to you only when it is an email '
                                 'on your account. Recommended: your GitHub noreply address (GitHub > Settings > '
                                 'Emails, "<id>+<login>@users.noreply.github.com"): '
                                 'git config --global user.email <that address>')
        else:
            self.clear('identity', f'commits are signed {email}')

    # ---- what the member sees
    def say(self, key, msg):
        with self.lock:
            if self.problems.get(key) == msg:
                return
            self.problems[key] = msg
        self.out(f'[{time.strftime("%H:%M:%S")}] {msg}')
        self.save_status()

    def clear(self, key, msg=None):
        with self.lock:
            if key not in self.problems:
                return
            del self.problems[key]
        if msg:
            self.out(f'[{time.strftime("%H:%M:%S")}] {msg}')
        self.save_status()

    def save_status(self):
        """home/status.json, for `status` and the member's console (console_status). Rewritten at every poll, so
        its `t` says the runner is alive; every_s is the longest a poll takes, the console's staleness yardstick."""
        every = int(self.cfg['poll_s']) + max(0, int(self.cfg.get('hold_s') or 0)) + int(self.host.timeout or 0)
        every = max(every, self.status_every or 0)    # R14214: no poll while busy (heartbeats) or over budget
        with self.lock:
            st = {'t': self.clock(), 'url': self.cfg['url'], 'family': self.cfg['family'],
                  'problems': dict(self.problems), 'working': sorted(self.working),
                  'spent_today': self.spent_today(), 'usd_per_day': self.cfg['usd_per_day'],
                  'name': self.cfg['name'], 'pid': os.getpid(), 'started': self.started, 'every_s': every,
                  'contact': self.contact, 'stopped': self.stopped}
        tmp = os.path.join(self.home, 'status.json.tmp')
        with open(tmp, 'w', encoding='utf-8') as fh:
            json.dump(st, fh, ensure_ascii=False, indent=1)
        os.replace(tmp, os.path.join(self.home, 'status.json'))
        from . import wakeup
        wakeup.ring_console(self.home)   # R14211: the member's console tells its open page (it no longer asks)

    # ---- spend (this machine's own quota)
    def _spend_path(self):
        return os.path.join(self.home, 'spend.json')

    def _today(self):
        return datetime.date.fromtimestamp(self.clock()).isoformat()

    def spent_today(self):
        try:
            with open(self._spend_path(), encoding='utf-8') as fh:
                return float(json.load(fh).get(self._today()) or 0)
        except (OSError, ValueError, AttributeError):
            return 0.0

    def add_spend(self, usd):
        if not usd:
            return
        with FileLock(self._spend_path() + '.lock'):
            try:
                with open(self._spend_path(), encoding='utf-8') as fh:
                    data = json.load(fh)
            except (OSError, ValueError):
                data = {}
            day = self._today()
            data = {k: v for k, v in data.items() if k >= (datetime.date.fromisoformat(day)
                                                         - datetime.timedelta(days=31)).isoformat()}
            data[day] = round(float(data.get(day) or 0) + usd, 4)
            with open(self._spend_path(), 'w', encoding='utf-8') as fh:
                json.dump(data, fh)

    def over_budget(self):
        cap = self.cfg['usd_per_day']
        return cap is not None and self.spent_today() >= float(cap)

    # ---- one poll
    def contacted(self, ok, msg):
        """R10582: remember how the last call to the host went and rewrite status.json (also the alive signal)."""
        with self.lock:
            self.contact = {'t': self.clock(), 'ok': bool(ok), 'msg': msg}
        self.save_status()

    def inst(self, item_id):
        return f'{self.cfg["name"]}-{item_id}'[:32]

    def _busy(self):
        with self.lock:
            busy = {i for i, th in self.working.items() if th.is_alive()}
            self.working = {i: th for i, th in self.working.items() if i in busy}
        return busy

    def tick(self, hold=False):
        """Ask the host for this member's cards, show why nothing moves, start ready ones. -> the cards started.
        hold (R10318, `run`): with a free slot and under budget, ask the host to hold the call up to hold_s until
        a card is ready; sets next_wait: 0 when the host held it and nothing ready was left behind, else poll_s.
        R14214 (R14137 P7), with hold: no free slot -> the host is not asked, next_wait None (until a card's thread
        ends: wake; the heartbeats show the runner alive meanwhile); over budget -> not asked until tomorrow."""
        self.next_wait = int(self.cfg['poll_s'])
        self.status_every = None
        if hold and self.over_budget():
            self.budget_said()
            self.next_wait = self.until_tomorrow()
            self.status_every = self.next_wait + int(self.host.timeout or 0)
            self.save_status()
            return []
        free = int(self.cfg['max_concurrent_turns']) > len(self._busy())
        if hold and not free and int(self.cfg.get('hold_s') or 0) > 0:
            self.next_wait = None
            self.status_every = int(self.cfg['heartbeat_s']) + int(self.host.timeout or 0)
            self.save_status()
            return []
        free = free and not self.over_budget()
        hold_s = max(0, int(self.cfg.get('hold_s') or 0)) if hold and free else 0
        try:
            res = (self.host.call('/api/member/cards', {'hold_s': hold_s}, timeout=hold_s + self.host.timeout)
                   if hold_s else self.host.call('/api/member/cards'))
        except Unreachable as e:
            self.contacted(False, str(e))
            self.say('host', f'{e}; retrying every {self.cfg["poll_s"]} s (cards in hand go on)')
            return []
        except HostError as e:
            self.contacted(False, f'refused ({e.http}): {e.msg}')
            if not self.api_refused(e):
                self.say('host', f'the host board refused this runner ({e.http}): {e.msg}')
            return []
        self.contacted(True, 'answered')
        self.clear('host', f'the host board at {self.cfg["url"]} answers again')
        host = res.get('host') or {}
        held = bool(hold_s and res.get('hold_s'))   # the host holds (an older one answers without hold_s: keep polling)
        self.host_code(host.get('code'))
        if not host.get('cooperate', True):
            self.say('cooperate', 'the owner switched cooperate off: no new cards are claimed until they switch it '
                                  'on (cards in hand are finished and handed in)')
            if held:
                self.next_wait = 0     # R14214: the host holds while cooperate is off too
        else:
            self.clear('cooperate', 'cooperate is on again')
        merge = host.get('merge') or {}
        if merge.get('state') not in (None, 'running'):
            self.say('merge', f'the merge queue on the host is {merge["state"]}: {merge.get("why")} (your pushed '
                              'branches wait; work goes on)')
        else:
            self.clear('merge', 'the merge queue on the host runs again')
        if self.over_budget():
            self.budget_said()
            return []
        self.clear('budget')
        if not host.get('cooperate', True):
            return []
        busy = self._busy()
        slots = int(self.cfg['max_concurrent_turns']) - len(busy)
        started, left = [], False
        for card in res.get('ready') or ():
            if card['id'] in busy or not ID_RE.fullmatch(str(card.get('id'))):
                continue
            if slots <= 0 or not self.start(card):
                left = True       # a ready card not taken: asking again at once would only spin
                continue
            started.append(card['id'])
            slots -= 1
        if held and not left:
            self.next_wait = 0
        return started

    def budget_said(self):
        self.say('budget', f'today\'s spend ${self.spent_today():.2f} reached usd_per_day '
                           f'${float(self.cfg["usd_per_day"]):.2f} in {self.cfg.get("config_path") or "the config"}: '
                           'no new cards until tomorrow')

    def until_tomorrow(self):
        """-> whole seconds from now to just past local midnight, when today's spend starts again at 0."""
        now = datetime.datetime.fromtimestamp(self.clock())
        nxt = datetime.datetime.combine(now.date() + datetime.timedelta(days=1), datetime.time())
        return max(1, int((nxt - now).total_seconds()) + 1)

    def host_code(self, sha):
        """R14214 (R14137 P7): the host's reply names the sha of the code its members clone (memberwork.code_head).
        One the clone did not start on -> pull and restart on it now (check_update) when no card is in hand, once
        per sha (a runner whose `base` is another branch would otherwise pull at every reply). A host that names
        none (older) leaves the update_s check on."""
        if not isinstance(sha, str) or not sha:
            return
        self.host_announces = True
        if not self.started_head or sha in (self.started_head, self.checked_code):
            return
        with self.lock:
            if self.claiming or any(th.is_alive() for th in self.working.values()):
                return         # after the card: the next reply names it again
        self.checked_code = sha
        self.check_update()
        if 'update' in self.problems:     # the pull failed: try again at the next reply
            self.checked_code = None

    def start(self, card):
        with self.lock:
            if self.restarting:      # R10306-1: about to restart on a new master: no new claim
                return False
            self.claiming += 1
        try:
            inst = self.inst(card['id'])
            try:
                got = self.host.call('/api/member/claim', {'id': card['id'], 'instance': inst,
                                                           'lease_s': int(self.cfg['lease_s'])})
            except RunnerError as e:
                self.say(f'card {card["id"]}', f'could not claim {card["id"]}: {e}')
                return False
            card = dict(card, **(got.get('card') or {}))
            th = threading.Thread(target=self.work, args=(card, inst), name=f'card-{card["id"]}', daemon=True)
            with self.lock:
                self.working[card['id']] = th
            self.out(f'[{time.strftime("%H:%M:%S")}] claimed {card["id"]}: {card.get("title") or ""}')
            th.start()
            return True
        finally:
            with self.lock:
                self.claiming -= 1

    # ---- self-update (R10306-1): this child process runs the clone's brickyard; a new HEAD there -> restart
    restarting = False      # set once, under self.lock, when no card is in hand: start() claims nothing more
    claiming = 0            # start() calls between their check and the card's thread in self.working
    started_head = None     # the clone's HEAD this process started on; None: no self-update
    host_announces = False  # R14214: the host's cards reply names its code sha: no update_s check needed
    checked_code = None     # R14214: the last host sha host_code pulled for
    status_every = None     # R14214: set by tick when the next status write is further off than a poll

    @staticmethod
    def exit_process(code):
        sys.stdout.flush()
        os._exit(code)       # from the updater thread; no card is in hand, so nothing is cut off

    def enable_self_update(self):
        """Only when this process runs from the clone (the launcher started it so): -> whether it is on."""
        root = self.repo.code_root()
        if not root or os.path.normcase(os.path.abspath(root)) != os.path.normcase(PKG_ROOT):
            return False
        self.started_head = self.repo.head()
        return True

    def check_update(self):
        """With no card in hand: pull the clone; on a HEAD other than the one this process started on, restart
        (exit RESTART: the launcher starts the runner again on the new code). -> whether it restarts."""
        def idle():
            return not self.claiming and not any(th.is_alive() for th in self.working.values())
        if not self.started_head or self.restarting:
            return False
        with self.lock:
            if not idle():
                return False
        try:
            self.repo.pull()
            head = self.repo.head()
        except RunnerError as e:
            self.say('update', f'could not check the clone for a new master: {e} (retried in '
                               f'{self.cfg["update_s"]} s)')
            return False
        self.clear('update')
        if head == self.started_head:
            return False
        with self.lock:
            if not idle():      # a card came in meanwhile: after it
                return False
            self.restarting = True
        self.out(f'[{time.strftime("%H:%M:%S")}] new master {head[:8]} in the clone and no card in hand: '
                 'restarting on it')
        self.save_status()
        self.exit_process(RESTART)
        return True

    def api_refused(self, e):
        """R10306-3: the host refused this runner's api number (409): a newer host -> pull the clone now and restart
        on a new master (check_update, no card in hand); else say why it cannot. -> whether `e` was that refusal."""
        m = e.http == 409 and API_REFUSED_RE.search(e.msg or '')
        if not m:
            return False
        host_api, ours = int(m.group(1)), memberwork.API_VERSION
        head = f'the host board speaks api {host_api}, this runner api {ours}'
        if host_api < ours:
            self.say('host', f'{head}: the owner\'s brickyard is older than this runner; asked again every '
                             f'{self.cfg["poll_s"]} s until they update')
        elif not self.started_head:
            self.say('host', f'{head}: this runner does not run from its clone ({PKG_ROOT}), so it cannot update '
                             'itself: update brickyard on this machine and start the runner again')
        elif not self.check_update():      # True: it restarts on the new master
            self.say('host', f'{head}: pulled the clone, but no newer master there yet (or a card in hand); '
                             f'checked again every {self.cfg["poll_s"]} s and restarted on it')
        return True

    def start_updater(self):
        """The thread that runs check_update every update_s (main starts it in the launcher's child). R14214: only
        while the host has not named its code sha in a cards reply (an older host); after that host_code does it."""
        every = int(self.cfg.get('update_s') or 0)
        if not self.started_head or every <= 0:
            return None

        def loop():
            while not self.restarting and not self.host_announces:
                time.sleep(every)
                if self.host_announces:
                    return
                try:
                    self.check_update()
                except Exception as e:     # never stops the runner
                    self.say('update', f'checking the clone for a new master failed: {e}')
        th = threading.Thread(target=loop, name='self-update', daemon=True)
        th.start()
        return th

    def _heartbeat(self, inst, stop):
        while not stop.wait(int(self.cfg['heartbeat_s'])):
            try:
                self.host.call('/api/member/heartbeat', {'instance': inst})
                self.contacted(True, 'heartbeat answered')   # R14214: the alive signal while no cards call runs
            except Unreachable as e:
                self.say('host', f'{e}; retrying every {self.cfg["poll_s"]} s (cards in hand go on)')
            except HostError:
                pass

    def work(self, card, inst):
        """Work one claimed card to the hand-in (runs in its own thread)."""
        cid = card['id']
        stop = threading.Event()
        hb = threading.Thread(target=self._heartbeat, args=(inst, stop), daemon=True)
        hb.start()
        rpath = os.path.join(self.home, 'remote', f'{cid}.json')
        try:
            t0 = time.monotonic()
            self.repo.pull()
            self.pull_knowledge()
            self.check_identity()
            wt = self.repo.worktree(cid)
            kwt, kbase = self.knowledge_worktree(cid)
            # R10241-4: the segments the remote `ab done` hands in with the card (memberwork.TIMING)
            rcfg = dict(remote_cfg(self.cfg, inst, self.repo.path, wt, kwt, base=self.repo.base,
                                   knowledge_base=kbase),
                        pull_s=round(time.monotonic() - t0, 1))
            write_json(rpath, rcfg)
            scratch = os.path.join(self.home, 'scratch', cid)
            os.makedirs(scratch, exist_ok=True)
            pypath = os.pathsep.join(p for p in (self.repo.code_root() or PKG_ROOT,      # R10306-1: the clone's ab
                                                 os.environ.get('PYTHONPATH')) if p)
            env = dict(os.environ, BRICKYARD_CARD=cid, PYTHONPATH=pypath, **{remote.ENV: rpath})
            cmd = list(self.cfg['agent'] or self.repo.default_agent())
            prompt = start_brief(card, self.cfg, rcfg, scratch.replace('\\', '/'))
            # R12888-1: this member's own defaults, never the owner's pick; an adapter with no way to pass one
            # leaves it to the agent CLI's own default (no note: nothing anyone asked for is lost)
            spec = self.repo.pick_args()
            picks = {k: v for k, v in self.repo.own_picks().items()
                     if isinstance(spec.get(k), list) and all(isinstance(a, str) for a in spec[k])}
            dropped = []      # (model|effort, value, why): the agent runs on the CLI's own default instead
            while True:
                args = [a.replace('{}', v) for k, v in picks.items() for a in spec[k]]
                write_json(rpath, dict(rcfg, agent_t=time.time()))    # R10241-4: agent_s = its `ab done` - this
                rc, cost, tail = self.agent(cmd + args, pick_note(dropped) + prompt, wt, env,
                                            int(self.cfg['turn_timeout_s']))
                self.add_spend(cost)
                it = self.host.call('/api/member/show', {'id': cid}).get('item') or {}
                held = it.get('state') == 'claimed' and str(it.get('instance') or '').endswith('.' + inst)
                refused = [k for k in picks if held and refused_pick(spec, k, tail)]
                if not refused:
                    break
                for k in refused:     # this machine's own login cannot use it: again on the CLI default (R10226)
                    dropped.append((k, picks.pop(k), "this machine's agent refused it"))
                    self.out(f'[{time.strftime("%H:%M:%S")}] {cid}: {k} {dropped[-1][1]} refused here; '
                             f'again on the agent CLI\'s own default {k}')
            stop.set()
            if it.get('state') == 'claimed' and str(it.get('instance') or '').endswith('.' + inst):
                raise RunnerError(f'the agent ended (exit {rc}) without handing it in (`ab done {cid}`); its '
                                  f'output ends: {tail.strip()[-300:]}')
            self.repo.drop(cid)
            if kbase:
                self.knowledge.drop(cid)
            if it.get('state') == 'done':
                self.clear(f'card {cid}')
                self.out(f'[{time.strftime("%H:%M:%S")}] {cid} handed in by its agent')
            else:      # the lease ran out (offline too long) or the owner moved the card
                self.say(f'card {cid}', f'{cid} is no longer held by this runner ({it.get("state")}): what the agent '
                                        'did was not handed in')
        except Exception as e:     # one card's trouble never stops the runner
            self.say(f'card {cid}', f'{cid} failed and goes back to your queue: {e}')
            try:
                self.host.call('/api/member/release', {'id': cid, 'instance': inst})
            except RunnerError:
                pass       # the lease runs out by itself
        finally:
            stop.set()
            if os.path.exists(rpath):
                os.remove(rpath)      # it holds the token
            self.wake.set()           # R10318: a slot is free

    def wait_all(self, timeout=None):
        for th in list(self.working.values()):
            th.join(timeout)

    def run(self, rounds=None):
        """Tick until stopped (rounds: how many, for tests)."""
        self.out(f'brickyard runner {self.cfg["name"]}: board {self.cfg["family"]} at {self.cfg["url"]}, '
                 f'home {self.home}; up to {self.cfg["max_concurrent_turns"]} card(s) at a time')
        while rounds is None or rounds > 0:
            self.wake.clear()
            self.tick(hold=True)
            if self.next_wait is None:
                self.wake.wait()      # R14214: no free slot: until a card's thread ends
            elif self.next_wait:
                self.wake.wait(self.next_wait)
            rounds = None if rounds is None else rounds - 1


def show_status(home, out=print):
    try:
        with open(os.path.join(home, 'status.json'), encoding='utf-8') as fh:
            st = json.load(fh)
    except (OSError, ValueError):
        out('no status yet: the runner has not run in this home')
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


def console_status(config=None, clock=time.time):
    """R10582 (R10564-5): this machine's runner as the member's console shows it beside a shared board: the config
    it would run with (only its `home` is read: the console must not fail on a half-written config), the runner's
    status.json and whether it still runs (the file is rewritten at every poll: not older than two polls)."""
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
    every = st.get('every_s') if isinstance(st.get('every_s'), (int, float)) else DEFAULTS['poll_s']
    running = not st.get('stopped') and age <= 2 * every + 30
    return {'config': path, 'configured': configured, 'home': home, 'status': st, 'running': running,
            'age_s': round(age)}


def clone_deps(clone):
    """-> the [project] dependencies of the clone's pyproject.toml, sorted."""
    import tomllib
    with open(os.path.join(clone, 'pyproject.toml'), 'rb') as fh:
        deps = (tomllib.load(fh).get('project') or {}).get('dependencies') or []
    return sorted(str(d) for d in deps)


def pip_install(deps):
    return subprocess.call([sys.executable, '-m', 'pip', 'install', *deps], **quiet_kw())


def sync_deps(clone, home, install=pip_install, out=print):
    """R10306-1: install the clone's dependencies only when they differ from the ones installed last
    (home/deps.json). -> True installed / recorded, False unchanged, None failed or no pyproject."""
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
        out(f'runner: the clone\'s dependencies changed: pip install {" ".join(deps)}')
        rc = install(deps)
        if rc:
            out(f'runner: installing them failed (exit {rc}); going on, tried again at the next start')
            return None
    write_json(path, deps)
    return True


def supervise(cfg, argv, call=subprocess.call, out=print):
    """R10306-1, `run`: the launcher. Pull the clone and start the runner proper as a child on the clone's brickyard
    (else on this copy); its exit RESTART (a new master, no card in hand) starts it again (brickyard/launcher.py, the
    same launcher as the daemon's and the console's, R10306-4). -> the child's exit code."""
    repo = Repo(cfg['repo'], cfg['home'], cfg['base'], git_env(cfg))

    def command(n):
        try:
            repo.pull()
        except RunnerError as e:
            out(f'runner: could not update the clone ({e}); starting on what it has')
        root = repo.code_root() or PKG_ROOT
        if n:
            out(f'runner: restarting on the clone\'s new master ({root})')
        env = dict(os.environ, PYTHONPATH=os.pathsep.join(p for p in (root, os.environ.get('PYTHONPATH')) if p))
        os.makedirs(cfg['home'], exist_ok=True)
        # cwd = home: a brickyard folder in the member's current directory would come before PYTHONPATH
        return [sys.executable, '-m', 'brickyard.runner', *argv], env, cfg['home']
    return launcher.supervise(command, os.path.join(cfg['home'], 'launcher.lock'), call=call, out=out,
                              name='runner launcher')


def main(argv=None):
    p = argparse.ArgumentParser(prog='python -m brickyard.runner', description="A member's runner for a shared "
                                'board: claims your cards on the host, works them here on your own quota.')
    p.add_argument('--config', help=f'JSON config (default {CONFIG})')
    p.add_argument('cmd', nargs='?', default='run', choices=('run', 'once', 'status'))
    a = p.parse_args(argv)
    try:
        cfg = load_config(a.config, {})
    except (RunnerError, ValueError) as e:
        print(f'runner: {e}', file=sys.stderr)
        return 2
    cfg['config_path'] = os.path.expanduser(a.config or CONFIG)
    if a.cmd == 'status':
        return show_status(cfg['home'])
    child = launcher.child_of() is not None      # removed from the environment: the agents must not inherit it
    if a.cmd == 'run' and not child:
        return supervise(cfg, list(sys.argv[1:] if argv is None else argv))
    r = Runner(cfg)
    r.use_clone_knowledge()
    r.check_identity()
    if a.cmd == 'once':
        r.tick()
        r.wait_all()
        return 0
    if child and r.enable_self_update():
        sync_deps(r.repo.path, cfg['home'])
        from .daemon import briefs  # noqa: F401 -- loaded now: card starts pull new files under this process
        r.start_updater()
    try:
        r.run()
    except KeyboardInterrupt:
        r.stopped = True      # R10582: the console shows "stopped" now, not after the status goes stale
        r.save_status()
        return 0


if __name__ == '__main__':
    sys.exit(main())
