"""Who am I, and which board? Vendor-neutral: adapters supply names via config.

Resolution order (first hit wins):
  board    : --board, $AB_BOARD, derived from the plan dir
  plan dir : $AB_PLAN_DIR, output of config `plan_cmd`
  workload : --as, $AB_WORKLOAD, derived from the plan dir name
  instance : --instance, $AB_INSTANCE, last line of config `instance_cmd`, the env var named by config `instance_env`

Config file: $AB_CONFIG, else ~/.config/brickyard/config.toml. Keys:
  instance_env = "<NAME OF ENV VAR HOLDING THE AGENT'S INSTANCE ID>"
  instance_cmd = "<command whose last output line is a stable instance id>"  (wins over instance_env)
  plan_cmd     = "<command printing the absolute plan dir>"

Plan-dir convention: <root>/.planning/<family>--<workload>/ (or <family>/ for the
family's top plan, whose workload name is the family name). The family board is
<root>/.planning/<family>/_board/.
"""
import os
import subprocess

from .winproc import quiet_kw

try:
    import tomllib
except ImportError:  # pragma: no cover
    tomllib = None


def load_config():
    p = os.environ.get('AB_CONFIG') or os.path.join(os.path.expanduser('~'), '.config', 'brickyard', 'config.toml')
    if tomllib and os.path.isfile(p):
        with open(p, 'rb') as fh:
            return tomllib.load(fh)
    return {}


def split_plan_name(name):
    if '--' in name:
        fam, wl = name.split('--', 1)
        return fam, wl
    return name, name


def _last_line(cmd):
    try:
        out = subprocess.run(cmd, shell=True, capture_output=True, text=True, timeout=20, stdin=subprocess.DEVNULL,
                             **quiet_kw()).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return None
    lines = [x.strip() for x in out.splitlines() if x.strip()]
    return lines[-1] if lines else None


def plan_dir(cfg):
    d = os.environ.get('AB_PLAN_DIR')
    if d:
        return d
    cmd = cfg.get('plan_cmd')
    if cmd:
        try:
            out = subprocess.run(cmd, shell=True, capture_output=True, text=True, timeout=20, stdin=subprocess.DEVNULL,
                                 **quiet_kw()).stdout.strip()
            return out.splitlines()[-1].strip() if out else None
        except (OSError, subprocess.SubprocessError):
            return None
    return None


def board_for_plan(pdir):
    pdir = os.path.normpath(pdir)
    fam, _ = split_plan_name(os.path.basename(pdir))
    return os.path.join(os.path.dirname(pdir), fam, '_board')


def resolve(board=None, workload=None, instance=None):
    """-> dict(board, workload, instance, plan_dir); missing values are None."""
    cfg = load_config()
    pdir = None
    need_plan = not (board or os.environ.get('AB_BOARD')) or not (workload or os.environ.get('AB_WORKLOAD'))
    if need_plan:
        pdir = plan_dir(cfg)
    b = board or os.environ.get('AB_BOARD') or (board_for_plan(pdir) if pdir else None)
    w = workload or os.environ.get('AB_WORKLOAD') or (split_plan_name(os.path.basename(os.path.normpath(pdir)))[1] if pdir else None)
    i = instance or os.environ.get('AB_INSTANCE')
    if not i and cfg.get('instance_cmd'):
        i = _last_line(cfg['instance_cmd'])
    if not i and cfg.get('instance_env'):
        i = os.environ.get(cfg['instance_env'])
    return {'board': b, 'workload': w, 'instance': i, 'plan_dir': pdir}
