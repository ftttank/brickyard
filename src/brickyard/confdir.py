"""The per-user settings folder: ~/.config/brickyard (accounts, policy, config.toml, API key files)."""
import os

NAME = 'brickyard'


def config_dir(home=None):
    return os.path.join(home or os.path.expanduser('~'), '.config', NAME)


def config_path(*parts, home=None):
    return os.path.join(config_dir(home), *parts)
