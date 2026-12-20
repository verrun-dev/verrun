"""Run installed proposal extensions in a disposable interpreter, never the judging process.

This is process separation, not an operating-system sandbox. Only reviewed installed
extensions are supported; their subprocess retains the user's OS permissions.
"""
from dataclasses import dataclass
from functools import cache
import json
from pathlib import Path
import tempfile
import sys

from .core import Blocked
from . import plugin_contract
from .providers import environment, run_process

BOOTSTRAP = ("import sys; sys.path.insert(0, sys.argv[1]); "
             "from verrun.proposal_runtime import worker; worker()")


def request(operation, **values):
    command = [sys.executable, "-I", "-B", "-c", BOOTSTRAP, str(Path(__file__).resolve().parent.parent)]
    try:
        with tempfile.TemporaryDirectory(prefix="verrun-proposal-", dir="/tmp") as directory:
            home, scratch = Path(directory) / "home", Path(directory) / "tmp"
            home.mkdir(mode=0o700)
            scratch.mkdir(mode=0o700)
            env = {**environment(), "HOME": str(home), "TMPDIR": str(scratch), "PYTHONNOUSERSITE": "1"}
            completed = run_process(command, Path(directory), label="proposal", timeout=30, env=env,
                                    input_text=json.dumps({"operation": operation, **values}),
                                    progress=False, quiescent=True)
        if completed.code:
            raise Blocked("Installed proposal extension process failed")
        return plugin_contract.validate(operation, json.loads(completed.stdout,
                                         object_pairs_hook=plugin_contract.object_from_pairs))
    except (OSError, ValueError) as error:
        raise Blocked("Installed proposal extension process returned no valid result") from error


def worker():
    request = json.load(sys.stdin)
    operation = request["operation"]
    if operation in {"proposal", "proposals"}:
        from .initialize import LIMITS, readable, text_of
        from .proposal import propose, propose_all
        root = Path(request["root"])
        names = request["names"]
        allowed = set(names)
        # Limit actual file reads independently of the path inventory used to plan checks.
        opened = set()

        def read(name):
            if name not in allowed or not readable(name):
                return None
            if name not in opened and len(opened) >= LIMITS["names"]:
                return None
            opened.add(name)
            return text_of(root, name, LIMITS["document"])

        collect = propose_all if operation == "proposals" else propose
        result = collect(root, names, read, request["tracked"])
    else:
        from . import technologies
        if operation == "metadata":
            _, starters = technologies.discover()
            result = {"languages": technologies.script_languages(),
                      "starters": [(module.__name__, module.STARTER) for module in starters]}
        elif operation == "starter":
            _, starters = technologies.discover()
            module, = (module for module in starters if module.__name__ == request["module"])
            result = module.starter(request["project"], request["about"])
        else:
            raise ValueError("unknown proposal operation")
    print(json.dumps(result, ensure_ascii=True))


def run_proposal(root, names, tracked):
    """A unique proposal for callers without a choice prompt, including init --review-checks."""
    found = run_proposals(root, names, tracked)
    if isinstance(found, str):
        return found
    if len(found) > 1:
        return "multiple build configurations match (" + ", ".join(item["shape"] for item in found) + ")"
    return found[0]


def run_proposals(root, names, tracked):
    return request("proposals", root=str(Path(root).resolve()), names=list(names), tracked=list(tracked))


@cache
def metadata():
    return request("metadata")


def script_language(name):
    return next((language for suffix, language in metadata()["languages"] if name.endswith(suffix)), None)


@dataclass(frozen=True)
class Starter:
    module: str
    STARTER: str

    def starter(self, project, about):
        return request("starter", module=self.module, project=project, about=about)


def starters():
    return tuple(Starter(*entry) for entry in metadata()["starters"])
