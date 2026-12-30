"""Validate proposal-only extension results in the engine, not the extension interpreter."""
import os
import re
from pathlib import Path
import tempfile
import tomllib

from .core import Blocked, load_config, relative_path, require
from .evidence import DEFAULT_FORMAT, REPORT_SUFFIXES
from .kernel.config_primitives import project_roles


def temporary_directory(prefix):
    """Keep workers and validation inside the build's private scratch area when supplied."""
    try:
        return tempfile.TemporaryDirectory(prefix=prefix, dir=os.environ.get("TMPDIR") or None)
    except OSError as error:
        number = f" (errno {error.errno})" if error.errno is not None else ""
        raise Blocked(f"Cannot create a proposal directory: {type(error).__name__}{number}. "
                      "Check that TMPDIR exists and is writable.") from error


def object_from_pairs(pairs):
    """JSON objects with repeated keys are ambiguous, not last-writer-wins."""
    result = {}
    for key, value in pairs:
        require(key not in result, "Duplicate key in installed proposal extension result")
        result[key] = value
    return result


def line(value):
    return isinstance(value, str) and bool(value.strip()) and value.isprintable()


def lines(value):
    return isinstance(value, list) and bool(value) and all(line(item) for item in value)


def proposal(value):
    if line(value):
        return value
    require(isinstance(value, dict) and set(value) == {"shape", "text", "evidence", "commands"},
            "Proposal must contain only shape, text, evidence and commands")
    require(line(value["shape"]) and isinstance(value["text"], str) and lines(value["evidence"])
            and lines(value["commands"]), "Invalid proposal text or evidence")
    try:
        # A proposal describes checks and file ownership, never providers, policy or approvals.
        project = tomllib.loads(value["text"])
        # [discovery] names layers for the refiner's unapproved examples. It grants nothing and may be left out.
        require(set(project) - {"discovery"} == {"schema_version", "project", "quality", "workspace", "classification"},
                "Proposal may configure only quality, workspace, classification and discovery")
        project_roles(project)
        require(line(project["project"]), "Invalid proposal project name")
        require(isinstance(project["workspace"], dict) and set(project["workspace"]) == {"files", "prefixes"},
                "Invalid proposal workspace")
        with temporary_directory("verrun-validate-") as directory:
            path = Path(directory) / "verrun.toml"
            path.write_text(value["text"], encoding="utf-8")
            config = load_config(path, include_local=False)
        quality = config["quality"]
        require(any(check.get("reports") for check in quality["checks"]),
                "Proposal requires test reports for GREEN")
        for item in [quality["red"], *quality["checks"]]:
            suffixes = REPORT_SUFFIXES[item.get("report_format", DEFAULT_FORMAT)]
            paths = [item["reports"]] if item is quality["red"] else item.get("reports", {}).values()
            require(all(path.endswith(suffixes) for path in paths),
                    "Proposal reports must match the declared report format")
        require(value["commands"] == [" ".join(check["argv"]) for check in quality["checks"]],
                "Proposal commands must match configured GREEN checks")
    except (KeyError, TypeError, AttributeError, ValueError, OSError) as error:
        raise Blocked("Invalid installed proposal configuration") from error
    return value


def proposals(value):
    if line(value):
        return value
    require(isinstance(value, list) and value and all(isinstance(item, dict) for item in value),
            "Expected a nonempty list of installed proposals")
    return [proposal(item) for item in value]


def nonempty(value):
    require(isinstance(value, list) and value, "Invalid installed technology metadata")
    return value


def metadata(value):
    require(isinstance(value, dict) and set(value) == {"languages", "starters"},
            "Invalid installed technology metadata")
    for key in ("languages", "starters"):
        entries = value[key]
        require(isinstance(entries, list), "Invalid installed technology metadata")
        seen = set()
        pattern = r"\.[A-Za-z0-9._+-]+" if key == "languages" else r"verrun\.technologies\.[A-Za-z_]\w*"
        for entry in entries:
            require(isinstance(entry, list) and len(entry) in ((2,) if key == "languages" else (2, 3, 4))
                    and all(line(item) for item in entry[:3])
                    and all(isinstance(question, list) and len(question) == 2 and all(line(item) for item in question)
                            for question in (nonempty(entry[3]) if len(entry) == 4 else ()))
                    and re.fullmatch(pattern, entry[0]) and entry[0] not in seen,
                    "Invalid or duplicate installed technology metadata")
            seen.add(entry[0])
    return value


def starter(value):
    require(isinstance(value, list) and len(value) == 2, "Invalid installed starter result")
    own, files = value
    require(lines(own) and isinstance(files, dict) and files and len(set(own)) == len(own)
            and set(own) <= set(files), "Invalid installed starter ownership")
    paths = set()
    for name, text in files.items():
        require(line(name) and isinstance(text, str), "Invalid installed starter file")
        path = relative_path(name)
        require(path.parts and ".verrun" not in path.parts, "Starter may not write engine state")
        paths.add(path)
        try:
            text.encode("utf-8")
        except UnicodeError as error:
            raise Blocked("Invalid installed starter text") from error
    require(not any(parent in paths for path in paths for parent in path.parents),
            "Starter file paths overlap")
    return value


def validate(operation, value):
    validators = {"proposal": proposal, "proposals": proposals, "metadata": metadata, "starter": starter}
    require(operation in validators, "Unknown installed proposal operation")
    return validators[operation](value)
