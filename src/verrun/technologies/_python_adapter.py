"""The proposal unittest and pytest share. A plugin recognises its project and describes it as a PythonProject;
this module writes the settings. Nothing here refuses a project, runs a command or writes a file."""
from collections.abc import Sequence
from dataclasses import dataclass
import json
from pathlib import Path

from verrun.proposal_common import array, classification, existing, header

DIFF = ("git", "diff", "--check")
RED_REPORT = "build/red.xml"  # a plugin names these two in its argv, where its runner writes the JUnit XML
GREEN_REPORT = "build/tests.xml"


@dataclass(frozen=True, kw_only=True)
class PythonProject:
    """One recognised Python project, as its plugin describes it."""
    runner: str  # "pytest": the check is named PYTEST and the shape is "a Python project tested with pytest"
    root: Path
    name: str
    folder: str  # optional test directory, empty for root files alone
    production: Sequence[str]  # the top folders that hold the source
    workspace_files: Sequence[str]  # top-level files in their order; only existing ones are named
    build_directories: Sequence[str]
    red: Sequence[str]  # the argv that runs one test file and writes RED_REPORT
    green: Sequence[str]  # the argv that runs every test and writes GREEN_REPORT
    suite: str
    assertion: str
    example: str
    evidence: Sequence[str]
    failure_types: Sequence[str] = ()
    selector_kind: str = ""
    check_comment: Sequence[str] = ()  # whole comment lines above the argv of the check
    production_files: Sequence[str] = ()  # exact root modules
    test_patterns: Sequence[str] = ()  # recognise root tests among the explicitly selected files


def propose(project):
    """The proposal of a recognised project: shape, settings text, evidence and commands."""
    failure_types = [f"failure_types = {array(project.failure_types)}"] if project.failure_types else []
    selector_kind = [f"selector_kind = {json.dumps(project.selector_kind)}"] if project.selector_kind else []
    tests = [project.folder] if project.folder else []
    prefixes = [top + "/" for top in dict.fromkeys([*project.production, *tests])]
    lines = header(project.name) + [
        "[quality]", f"diff = {array(DIFF)}", f"build_directories = {array(project.build_directories)}", "",
        "[quality.red]", f"argv = {array(project.red)}", f"reports = {json.dumps(RED_REPORT)}",
        *failure_types, *selector_kind, f"suite = {json.dumps(project.suite)}",
        f"assertion = {json.dumps(project.assertion)}", f"example = '{project.example}'", "",
        "[[quality.checks]]", f"name = {json.dumps(project.runner.upper())}", *project.check_comment,
        f"argv = {array(project.green)}", f"reports = {{ tests = {json.dumps(GREEN_REPORT)} }}", "",
        "[workspace]", f"files = {array(existing(project.root, project.workspace_files))}",
        f"prefixes = {array(prefixes)}", "",
        *classification(project.root, [".py"], project.production, tests)]
    if project.production_files:
        lines.append(f"production_files = {array(project.production_files)}")
    if project.test_patterns:
        lines.append(f"test_patterns = {array(project.test_patterns)}")
    return {"shape": f"a Python project tested with {project.runner}", "text": "\n".join(lines) + "\n",
            "evidence": list(project.evidence), "commands": [" ".join(project.green)]}
