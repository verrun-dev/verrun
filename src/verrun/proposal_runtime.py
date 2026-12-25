"""Run installed proposal extensions in a disposable interpreter, never the judging process.

This is process separation, not an operating-system sandbox. Only reviewed installed
extensions are supported; their subprocess retains the user's OS permissions.
"""
from dataclasses import dataclass
from functools import cache
import json
import os
from pathlib import Path
import re
import stat
from subprocess import SubprocessError
import sys

from .core import Blocked, VerrunError, git_read, require, safe_path
from . import plugin_contract
from .source_reading import LIMITS, readable, text_of
from .providers import environment, redact, run_process

BOOTSTRAP = ("import sys; sys.path.insert(0, sys.argv[1]); "
             "from verrun.proposal_runtime import worker; worker()")
BUILD_METADATA_LIMIT = 131_072


def build_metadata_reader(root, names):
    """Give the built-in JVM readers a separate budget for complete build descriptors."""
    from .technologies._jvm_coverage import is_build_descriptor

    allowed = set(names)
    opened = set()

    def read(name):
        if name not in allowed or not readable(name) or not is_build_descriptor(name):
            return None
        if name not in opened and len(opened) >= LIMITS["names"]:
            return None
        opened.add(name)
        try:
            path = safe_path(root, name)
            if not stat.S_ISREG(path.lstat().st_mode):
                return None
            with path.open("rb") as source:
                data = source.read(BUILD_METADATA_LIMIT + 1)
            if len(data) > BUILD_METADATA_LIMIT:
                return f"\n[... cut at {BUILD_METADATA_LIMIT} bytes]"
            decoded = data.decode("utf-8-sig")
        except (OSError, VerrunError, UnicodeDecodeError):
            return None
        return decoded if "\0" not in decoded and redact(decoded) == decoded else None

    return read


def installed_allowlist():
    """Only the owner's environment may opt into external packages, never project settings."""
    setting = os.environ.get("VERRUN_TECHNOLOGIES", "").strip()
    requested = [item.strip() for item in setting.split(",")] if setting else []
    require(len(requested) == len(set(requested)) and all(
        re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*:[A-Za-z0-9][A-Za-z0-9._-]*", item) for item in requested),
        "VERRUN_TECHNOLOGIES expects unique distribution:entry names separated by commas")
    return requested


def installed_recognisers(root, requested):
    """Worker only. Check the origin of each package before any of its top-level code runs."""
    if not requested:
        return ()
    from importlib.machinery import PathFinder
    from importlib.metadata import entry_points

    entries = entry_points(group="verrun.technologies")
    result = []
    for key in requested:
        distribution, name = key.split(":")
        entry, = (ep for ep in entries if ep.name == name and ep.dist.name == distribution)
        location = Path(entry.dist.locate_file("")).resolve()
        require(not location.is_relative_to(root), "A technology cannot be installed in the project")
        # Resolve dotted modules without importing their parents. Reject shadows, editable
        # installs and symlinks, including a package linking back to untrusted repository code.
        search = None
        parts = entry.module.split(".")
        for index in range(1, len(parts) + 1):
            spec = PathFinder.find_spec(".".join(parts[:index]), search)
            require(spec is not None and spec.origin, "Missing installed technology source")
            origin = Path(spec.origin)
            require(origin.resolve() == origin and origin.is_relative_to(location)
                    and not origin.is_relative_to(root), "Unexpected installed technology location")
            search = spec.submodule_search_locations
            require(search is not None or index == len(parts), "Expected a technology package")
        recognise = entry.load()
        require(callable(recognise), "A technology entry point must be callable")
        result.append(recognise)
    return tuple(result)


def request(operation, **values):
    if operation in {"proposal", "proposals"}:
        values["external"] = installed_allowlist()
    command = [sys.executable, "-I", "-B", "-c", BOOTSTRAP, str(Path(__file__).resolve().parent.parent)]
    try:
        with plugin_contract.temporary_directory("verrun-proposal-") as directory:
            home, scratch = Path(directory) / "home", Path(directory) / "tmp"
            home.mkdir(mode=0o700)
            scratch.mkdir(mode=0o700)
            env = {**environment(), "HOME": str(home), "TMPDIR": str(scratch), "PYTHONNOUSERSITE": "1"}
            completed = run_process(command, Path(directory), label="proposal", timeout=30, env=env,
                                    input_text=json.dumps({"operation": operation, **values}),
                                    progress=False, quiescent=True)
        if completed.code:
            requested = ", ".join(values.get("external", []))
            hint = f". Check installed VERRUN_TECHNOLOGIES entries ({requested})" if requested else ""
            raise Blocked("Installed proposal extension process failed" + hint)
        return plugin_contract.validate(operation, json.loads(completed.stdout,
                                         object_pairs_hook=plugin_contract.object_from_pairs))
    except (OSError, ValueError) as error:
        raise Blocked("Installed proposal extension process returned no valid result") from error


class _ProposalNames(list):
    def __init__(self, names, read_indexed, indexed_regular, read_sample, read_build):
        super().__init__(names)
        self._read_indexed = read_indexed
        self._indexed_regular = indexed_regular
        self._read_sample = read_sample
        self._read_build = read_build


def worker():
    request = json.load(sys.stdin)
    operation = request["operation"]
    if operation in {"proposal", "proposals"}:
        from .proposal import _proposals
        root = Path(request["root"])
        names = request["names"]
        allowed = set(names)
        # Limit actual file reads independently of the path inventory used to plan checks.
        opened = set()

        @cache
        def indexed_configs():
            if "tsconfig.json" not in allowed:
                return set()
            try:
                paths = git_read(root, "ls-files", "-z", "--cached", "--", ":(top,glob)tsconfig*.json")
            except (OSError, SubprocessError):
                return set()
            return {os.fsdecode(path) for path in paths.split(b"\0") if path}

        @cache
        def indexed_regular(name):
            # The proposal inventory also includes untracked paths. Check the exact index entry.
            if name not in allowed or not readable(name):
                return False
            try:
                path = safe_path(root, name)
                if not stat.S_ISREG(path.stat(follow_symlinks=False).st_mode):
                    return False
                if not os.access(path, os.R_OK, follow_symlinks=False):
                    return False
                entry = git_read(root, "ls-files", "--stage", "-z", "--", f":(top,literal){name}")
            except (OSError, VerrunError, SubprocessError, NotImplementedError):
                return False
            metadata, _, indexed_name = entry.partition(b"\t")
            return (indexed_name == os.fsencode(name) + b"\0"
                    and metadata.startswith((b"100644 ", b"100755 ")) and metadata.endswith(b" 0"))

        def read(name, *, indexed=False):
            if name not in allowed or not readable(name) or (indexed and name not in indexed_configs()):
                return None
            if name not in opened and len(opened) >= LIMITS["names"]:
                return None
            opened.add(name)
            limit = LIMITS["document"]
            if not indexed:
                return text_of(root, name, limit)
            try:
                path = safe_path(root, name)
                if not stat.S_ISREG(path.lstat().st_mode):
                    return None
                with path.open("rb") as source:
                    data = source.read(limit + 1)
                if len(data) > limit or b"\0" in data:
                    return None
                text = data.decode("utf-8-sig")
            except (OSError, VerrunError, UnicodeDecodeError):
                return None
            return text if redact(text) == text else None

        names = _ProposalNames(names, lambda name: read(name, indexed=True), indexed_regular, read,
                               build_metadata_reader(root, names))
        result = _proposals(root, names, read, request["tracked"], first=operation == "proposal",
                            external=installed_recognisers(root, request.get("external", [])))
    else:
        from . import technologies
        if operation == "metadata":
            _, starters = technologies.discover()
            result = {"languages": technologies.script_languages(),
                      "starters": [(module.__name__, module.STARTER, *(getattr(module, key) for key in
                                                                      ("STARTER_SUBJECT", "STARTER_QUESTIONS")
                                                                      if hasattr(module, key)))
                                   for module in starters]}
        elif operation == "starter":
            _, starters = technologies.discover()
            module, = (module for module in starters if module.__name__ == request["module"])
            result = module.starter(request["project"], request["about"],
                                    *([request["subject"]] if request.get("subject") else []),
                                    *([tuple(request["options"])] if hasattr(module, "STARTER_QUESTIONS") else []))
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
    subject: str = ""  # the default of a starter that asks what its example is about
    questions: tuple = ()  # (key, yes or no question) for the parts it leaves out unless the owner wants them

    def starter(self, project, about, subject="", options=()):
        return request("starter", module=self.module, project=project, about=about,
                       subject=subject or self.subject, options=list(options))


def starters():
    return tuple(Starter(*entry) for entry in metadata()["starters"])
