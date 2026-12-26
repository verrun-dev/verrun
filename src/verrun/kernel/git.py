"""Controlled Git environment and read-only subprocess execution."""
import os
import subprocess


GIT_SYSTEM_OFF = ("GIT_CONFIG_NOSYSTEM", "GIT_ATTR_NOSYSTEM")


def git_environment():
    """The environment of every Git call the engine makes. No GIT_ variable of the caller decides which repository,
    index or configuration Git reads. The two that only switch the system files off are kept: a sandbox that
    denies those files sets them, and without them Git stops there."""
    environment = {k: v for k, v in os.environ.items() if not k.startswith("GIT_") or k in GIT_SYSTEM_OFF}
    environment.update(GIT_OPTIONAL_LOCKS="0", GIT_TERMINAL_PROMPT="0")
    return environment


def git_read(root, *args):
    environment = git_environment()
    return subprocess.check_output(["git", "-c", "core.fsmonitor=false", *args], cwd=root, env=environment,
                                   timeout=30)
