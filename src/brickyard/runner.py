"""A member's runner (R9179, R9045-3; rule in knowledge shared-board-options, host API in member-runner-api).

Runs on a member's own machine, for one shared board served by its owner's console (memberwork's
/api/member/* over the public address, the member's token). Each member spends their own quota (R9072): the
agents it starts use this machine's own login. The agent command is the config's `agent`, else the
`runner_agent` of the adapter adapters/default_runtime.json names, read from the runner's clone.

Loop (`run`, every poll_s): ask the host for this member's cards; claim the ready ones up to
max_concurrent_turns and while today's spend is under usd_per_day (both from this machine's config, never the
host's); work each in a thread:
  1. pull the runner's own clone of the code repository (knowledge and family skills come with it, R9083);
  2. open a worktree on branch ab/<id> (from origin/ab/<id> when an earlier run pushed one, else origin/<base>);
  3. write the card's AB_REMOTE file (home/remote/<id>.json: url, family, token, instance, clone, worktree,
     base; brickyard.remote) and start the agent there with AB_REMOTE pointing at it, so its `ab show / post /
     done` reach the host's API; the brief on stdin is the daemon's start brief (daemon.briefs.start_brief)
     fed by remote.preclaim (the host's text of the card, knowledge hints matched on the clone) plus setup
     steps for a member's machine; heartbeats keep the claim alive meanwhile;
  4. the agent hands the card in itself (R9707): its `ab done` runs the checks, pushes ab/<id> when the
     branch has commits and posts the fields; the runner never hands in. Afterwards the runner asks the host
     whether the card is done: still claimed by this runner -> released (it goes back to the member's queue,
     the local branch is kept for the next try);
  5. remove the worktree and the AB_REMOTE file (it holds the token).
Only ab/<id> is ever pushed, never master: remote.delivery pushes only that refspec, and the runner's clone
carries a pre-push hook refusing any other ref (core.hooksPath set on the clone), in place of branch
protection, which a free private GitHub repository cannot have (R9061).

What the member sees (printed when it changes, and in home/status.json for `status`): the host board cannot
be reached (retried every poll), the owner switched cooperate off (no new claims; cards in hand finish), the
merge queue is stopped or blocked (the host's reason), today's spend reached usd_per_day, a card that failed.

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

from . import members, memberwork, remote
from .lock import FileLock
from .winproc import quiet_kw

CONFIG = os.path.join('~', '.brickyard', 'runner.json')
DEFAULTS = {
    'url': members.PUBLIC_URL,     # the owner's console, as members reach it
    'family': None,                # the board's family name on the host
    'token': None,                 # this member's token (abm_...)
    'family_dir': None,            # or: a family folder here that joined the board (url, token, family)
    'repo': None,                  # clone URL of the code repository (GitHub)
    'base': 'master',
    'home': os.path.join('~', '.brickyard', 'runner'),   # clone, worktrees, results, pending, status, spend
    'name': None,                  # this runner's name in instance ids (default: the host name)
    'max_concurrent_turns': 1,
    'usd_per_day': None,           # null: no cap
    'poll_s': 30,
    'heartbeat_s': 120,
    'lease_s': memberwork.MEMBER_LEASE_S,
    'turn_timeout_s': 3600,
    'agent': None,                 # the agent command (brief on stdin); null: Repo.default_agent
}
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
    missing = [k for k in ('url', 'token', 'family', 'repo') if not cfg.get(k)]
    if missing:
        raise RunnerError(f'{path}: set {", ".join(missing)} (the token and family name come with joining the '
                          'board; repo is the clone URL of the code repository)')
    cfg['home'] = os.path.abspath(os.path.expanduser(cfg['home']))
    cfg['name'] = re.sub(r'[^A-Za-z0-9_-]', '', cfg['name'] or socket.gethostname())[:20] or 'runner'
    return cfg


# ------------------------------------------------------------------ the host board
class Host:
    def __init__(self, url, family, token, timeout=20):
        self.url, self.family, self.token, self.timeout = url.rstrip('/'), family, token, timeout

    def call(self, path, body=None):
        from urllib.parse import quote
        data = dict(body or {}, api=memberwork.API_VERSION, family=self.family)
        req = urllib.request.Request(
            f'{self.url}{path}?family={quote(self.family)}', data=json.dumps(data).encode('utf-8'), method='POST',
            headers={'Content-Type': 'application/json', 'X-AB-UI': '1', 'X-AB-Member': '1',
                     'Authorization': f'Bearer {self.token}'})
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as r:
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
def git(args, cwd, timeout=600):
    p = subprocess.run(['git', *args], cwd=cwd, capture_output=True, text=True, encoding='utf-8',
                       errors='replace', timeout=timeout, **quiet_kw())
    if p.returncode:
        raise RunnerError(f'git {" ".join(args)}: {(p.stderr or p.stdout).strip()[:500]}')
    return p.stdout.strip()


class Repo:
    """The runner's own clone (home/repo) and one worktree per card (home/wt/<id>, branch ab/<id>)."""

    def __init__(self, url, home, base='master'):
        self.url, self.home, self.base = url, home, base
        self.path = os.path.join(home, 'repo')
        self.lock = threading.Lock()     # clone-wide git (fetch, worktree add/remove) one at a time

    def ensure(self):
        if not os.path.isdir(os.path.join(self.path, '.git')):
            os.makedirs(self.home, exist_ok=True)
            git(['clone', '--no-tags', self.url, self.path], cwd=self.home, timeout=1800)
        hooks = os.path.join(self.path, '.git', 'hooks')
        os.makedirs(hooks, exist_ok=True)
        with open(os.path.join(hooks, 'pre-push'), 'w', encoding='utf-8', newline='\n') as fh:
            fh.write(PRE_PUSH)
        git(['config', 'core.hooksPath', hooks.replace('\\', '/')], cwd=self.path)   # over a global hooksPath

    def pull(self):
        """Fetch origin and move the clone's checkout to origin/<base> (fast-forward only)."""
        with self.lock:
            self.ensure()
            git(['fetch', '--prune', 'origin'], cwd=self.path, timeout=1800)
            if git(['rev-parse', '--abbrev-ref', 'HEAD'], cwd=self.path) == self.base:
                git(['merge', '--ff-only', f'origin/{self.base}'], cwd=self.path)

    def _has(self, ref):
        try:
            git(['rev-parse', '--verify', '--quiet', ref + '^{commit}'], cwd=self.path)
            return True
        except RunnerError:
            return False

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

    def default_agent(self):
        """-> the `runner_agent` command of the adapter adapters/default_runtime.json names, from this clone."""
        try:
            with open(os.path.join(self.path, 'adapters', 'default_runtime.json'), encoding='utf-8') as fh:
                folder = os.path.dirname(json.load(fh)['adapter'].split(':')[0])
            with open(os.path.join(self.path, folder, 'adapter.json'), encoding='utf-8') as fh:
                cmd = json.load(fh)['runner_agent']
        except (OSError, ValueError, KeyError, TypeError, AttributeError) as e:
            raise RunnerError(f'no agent command: set "agent" in the config (the clone names none: {e!r})') from None
        if not (isinstance(cmd, list) and cmd and all(isinstance(x, str) for x in cmd)):
            raise RunnerError('the adapter\'s runner_agent is not a list of strings: set "agent" in the config')
        return cmd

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


# ------------------------------------------------------------------ the agent
PKG_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))   # the folder brickyard is imported from


def ab_cmd():
    """The `ab` command an agent on this machine types: this runner's Python with the brickyard it runs."""
    exe = sys.executable.replace('\\', '/')
    return (f'"{exe}"' if ' ' in exe else exe) + ' -m brickyard'


def remote_cfg(cfg, inst, clone, worktree=None):
    """-> the AB_REMOTE settings (brickyard.remote) for runner instance `inst`; `worktree` on a card's file."""
    out = {'url': cfg['url'], 'family': cfg['family'], 'token': cfg['token'], 'instance': inst,
           'clone': clone, 'base': f'origin/{cfg["base"]}'}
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
            '(AB_REMOTE is set for you) and `ab plan knowledge` reads this clone; other board commands (`ab wait`, '
            f'claim, ...) are not available here: post what is left as a card (`ab post --parent {cid}`) or say it '
            'in your `ab done` explain. Temp files go in ' + scratch + ', never in the worktree.',
            f'Commit on ab/{cid} in that worktree, message starting `{cid}: `. Never push, switch branch or touch '
            f'master: `ab done {cid} --fields-file <file>` checks the result, pushes ab/{cid} (only that branch) '
            'when it has commits, and hands the card in; when it refuses, fix what it names and run it again. A '
            'question that needs no change: commit nothing.']


def start_brief(card, cfg, rcfg, scratch):
    """The agent's brief: the daemon's start brief for the card, read from the host (remote.preclaim)."""
    from .daemon import briefs
    pre = remote.preclaim(rcfg, card['id'])
    ab = ab_cmd()
    clone = rcfg['clone'].replace('\\', '/')
    # the family as a folder inside the clone: its own skills are found under the clone's .brickyard (knowledge.home
    # goes to the AB_REMOTE clone), and its name is the board's family name
    return briefs.start_brief({}, {'ab': ab, 'handoff': ab, 'rules': None, 'lint': None},
                              setup_steps(card['id'], rcfg['worktree'], rcfg['base'], scratch),
                              os.path.join(rcfg['clone'], cfg['family']), card.get('to') or cfg['family'],
                              cfg['url'], clone, False, preclaim=pre)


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
        self.repo = repo or Repo(cfg['repo'], cfg['home'], cfg['base'])
        self.out = out or (lambda s: print(s, flush=True))
        self.home = cfg['home']
        self.problems = {}      # key -> message shown to the member
        self.working = {}       # card id -> thread
        self.lock = threading.RLock()
        for d in ('remote', 'scratch'):
            os.makedirs(os.path.join(self.home, d), exist_ok=True)

    def use_clone_knowledge(self):
        """Point this process's AB_REMOTE at a runner-wide file, so the briefs' knowledge hints and skills
        (knowledge.home) are read from the runner's clone (main calls it; the agents get their card's own file)."""
        path = os.path.join(self.home, 'remote', 'runner.json')
        write_json(path, remote_cfg(self.cfg, self.cfg['name'], self.repo.path))
        os.environ[remote.ENV] = path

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
        with self.lock:
            st = {'t': self.clock(), 'url': self.cfg['url'], 'family': self.cfg['family'],
                  'problems': dict(self.problems), 'working': sorted(self.working),
                  'spent_today': self.spent_today(), 'usd_per_day': self.cfg['usd_per_day']}
        tmp = os.path.join(self.home, 'status.json.tmp')
        with open(tmp, 'w', encoding='utf-8') as fh:
            json.dump(st, fh, ensure_ascii=False, indent=1)
        os.replace(tmp, os.path.join(self.home, 'status.json'))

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
    def inst(self, item_id):
        return f'{self.cfg["name"]}-{item_id}'[:32]

    def tick(self):
        """Ask the host for this member's cards, show why nothing moves, start ready ones. -> the cards started."""
        try:
            res = self.host.call('/api/member/cards')
        except Unreachable as e:
            self.say('host', f'{e}; retrying every {self.cfg["poll_s"]} s (cards in hand go on)')
            return []
        except HostError as e:
            self.say('host', f'the host board refused this runner ({e.http}): {e.msg}')
            return []
        self.clear('host', f'the host board at {self.cfg["url"]} answers again')
        host = res.get('host') or {}
        if not host.get('cooperate', True):
            self.say('cooperate', 'the owner switched cooperate off: no new cards are claimed until they switch it '
                                  'on (cards in hand are finished and handed in)')
        else:
            self.clear('cooperate', 'cooperate is on again')
        merge = host.get('merge') or {}
        if merge.get('state') not in (None, 'running'):
            self.say('merge', f'the merge queue on the host is {merge["state"]}: {merge.get("why")} (your pushed '
                              'branches wait; work goes on)')
        else:
            self.clear('merge', 'the merge queue on the host runs again')
        if self.over_budget():
            self.say('budget', f'today\'s spend ${self.spent_today():.2f} reached usd_per_day '
                               f'${float(self.cfg["usd_per_day"]):.2f} in {self.cfg.get("config_path") or "the config"}: '
                               'no new cards until tomorrow')
            return []
        self.clear('budget')
        if not host.get('cooperate', True):
            return []
        with self.lock:
            busy = {i for i, th in self.working.items() if th.is_alive()}
            self.working = {i: th for i, th in self.working.items() if i in busy}
        slots = int(self.cfg['max_concurrent_turns']) - len(busy)
        started = []
        for card in res.get('ready') or ():
            if slots <= 0:
                break
            if card['id'] in busy or not ID_RE.fullmatch(str(card.get('id'))):
                continue
            if self.start(card):
                started.append(card['id'])
                slots -= 1
        return started

    def start(self, card):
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

    def _heartbeat(self, inst, stop):
        while not stop.wait(int(self.cfg['heartbeat_s'])):
            try:
                self.host.call('/api/member/heartbeat', {'instance': inst})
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
            self.repo.pull()
            wt = self.repo.worktree(cid)
            rcfg = remote_cfg(self.cfg, inst, self.repo.path, wt)
            write_json(rpath, rcfg)
            scratch = os.path.join(self.home, 'scratch', cid)
            os.makedirs(scratch, exist_ok=True)
            pypath = os.pathsep.join(p for p in (PKG_ROOT, os.environ.get('PYTHONPATH')) if p)
            env = dict(os.environ, BRICKYARD_CARD=cid, PYTHONPATH=pypath, **{remote.ENV: rpath})
            cmd = list(self.cfg['agent'] or self.repo.default_agent())
            prompt = start_brief(card, self.cfg, rcfg, scratch.replace('\\', '/'))
            rc, cost, tail = self.agent(cmd, prompt, wt, env, int(self.cfg['turn_timeout_s']))
            self.add_spend(cost)
            stop.set()
            it = self.host.call('/api/member/show', {'id': cid}).get('item') or {}
            if it.get('state') == 'claimed' and str(it.get('instance') or '').endswith('.' + inst):
                raise RunnerError(f'the agent ended (exit {rc}) without handing it in (`ab done {cid}`); its '
                                  f'output ends: {tail.strip()[-300:]}')
            self.repo.drop(cid)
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

    def wait_all(self, timeout=None):
        for th in list(self.working.values()):
            th.join(timeout)

    def run(self, sleep=time.sleep):
        self.out(f'brickyard runner {self.cfg["name"]}: board {self.cfg["family"]} at {self.cfg["url"]}, '
                 f'home {self.home}; up to {self.cfg["max_concurrent_turns"]} card(s) at a time')
        while True:
            self.tick()
            sleep(int(self.cfg['poll_s']))


def show_status(home, out=print):
    try:
        with open(os.path.join(home, 'status.json'), encoding='utf-8') as fh:
            st = json.load(fh)
    except (OSError, ValueError):
        out('no status yet: the runner has not run in this home')
        return 1
    out(f'board {st["family"]} at {st["url"]} (as of {time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(st["t"]))})')
    out('working on: ' + (', '.join(st['working']) or 'nothing'))
    cap = st.get('usd_per_day')
    out(f'spent today: ${st["spent_today"]:.2f}' + (f' of ${float(cap):.2f}' if cap is not None else ''))
    for msg in st['problems'].values():
        out('! ' + msg)
    return 0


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
    r = Runner(cfg)
    r.use_clone_knowledge()
    if a.cmd == 'once':
        r.tick()
        r.wait_all()
        return 0
    try:
        r.run()
    except KeyboardInterrupt:
        return 0


if __name__ == '__main__':
    sys.exit(main())
