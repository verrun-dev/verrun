"""What the configured commands need from this machine and this repository, looked at without running a build.

A task that lacks a program, a wrapper script, a JDK or a module folder otherwise stops at RED or GREEN, after
the refiner, the planner and the reviewers were paid for. Everything here is known from .verrun/verrun.toml,
the listed source files and the machine, without a build.

Today one caller asks: the check before the first model call, to explain a check that failed. What only the
RED command lacks, its program or its JDK, fails no check and is therefore not yet said before the first
call: problems() finds it, and a caller that stops a task on it is the next step.

Each problem says what is missing, what needs it, where the engine looked and what to do. Nothing is started
but `java -version` of the JDKs found, as doctor does. Finding no problem proves nothing about the build:
`verrun check` and GREEN do that.
"""
import os
import shutil

from .cli import cli
from .core import build_output, check_programs


def commands(quality):
    """(where it is configured, the command) for every command the engine starts for a task."""
    found = [(f"[[quality.checks]] {item['name']}", item) for item in quality.get("checks", [])]
    if quality.get("red"):
        found.append(("[quality.red]", quality["red"]))
    found += [("[[quality.prepare]]", item) for item in quality.get("prepare", [])]
    found += [("[[quality.derived]]", item) for item in quality.get("derived", [])]
    return found


def _users(quality, program):
    """Where a program is configured: as the first word of a command, or as the tool a command uses."""
    from .core import BUILD_TOOLS
    users = [where for where, item in commands(quality)
             if item["argv"][0] == program or any(BUILD_TOOLS.get(tool) == program for tool in item.get("uses", []))]
    if program in quality.get("runtime_programs", []):
        users.append("[quality] runtime_programs")
    return list(dict.fromkeys(users))


def _listed(values, limit=4):
    values = list(values)
    return ", ".join(values[:limit]) + (f" and {len(values) - limit} more" if len(values) > limit else "")


def problems(root, cfg, names, *, which=None, runtimes=None, executable=None):
    """The setup problems of this project on this machine, most basic first. [] when none was found.

    names are the source files [workspace] selects, as core.enumerate_source lists them: the checks run in a
    copy of exactly those files, so a script outside them does not exist for a check.
    """
    quality, listed, found = cfg["quality"], set(names), []
    which = which or shutil.which
    if executable is None:
        def executable(path):
            return os.access(root / path, os.X_OK)

    for program in check_programs(quality):
        if which(program) is None:
            found.append({
                "missing": f"The program {program} is not on PATH.",
                "needed": _listed(_users(quality, program)) + " in .verrun/verrun.toml",
                "looked": "the PATH of this shell",
                "action": f"Install {program}, or open a shell that has it, and confirm with {cli()} doctor."})

    scripts = []
    for where, item in commands(quality):
        script = item["argv"][0]
        if "/" not in script or os.path.isabs(script):
            continue
        # The RED command may name a script of the module under test: it is looked for in every module.
        filled = [script.replace("{module}", module) for module in quality.get("modules", [])] \
            if "{module}" in script else [script]
        for script in dict.fromkeys(filled):
            path = os.path.normpath(script)
            # A script that a prepare step or the build writes is no source file, and is there when it is needed.
            if not ("{" in path or path.startswith("..") or build_output(path, quality.get("build_directories", []))):
                scripts.append((where, script, path))
    for where, script, path in scripts:
        if path not in listed:
            on_disk = (root / path).is_file()
            found.append({
                "missing": (f"The script {script} exists, but [workspace] does not select it or Git ignores it."
                            if on_disk else f"The script {script} does not exist in this repository."),
                "needed": f"{where} starts it, in a copy that holds only the selected source files",
                "looked": f"the {len(listed)} source files [workspace] selects",
                "action": (f"Add {path} to files in [workspace] of .verrun/verrun.toml and make sure Git tracks it."
                           if on_disk else f"Add the script and commit it, or change the command of {where}.")})
        elif not executable(path):
            found.append({
                "missing": f"The script {script} is not executable.",
                "needed": f"{where} starts it",
                "looked": f"the file mode of {path}",
                "action": f"Run chmod +x {path} and git update-index --chmod=+x {path}, then commit."})

    required = quality.get("java_versions", [])
    if not quality.get("require_all_java_versions", True):
        # The project lets a check pass over a JDK that is missing. RED starts on its JDK or not at all.
        required = [version for version in required if version == quality.get("red", {}).get("java")]
    if required:
        if runtimes is None:
            from .build_profiles import java_runtimes as runtimes
        installed = runtimes(root, required, quality.get("jdk_homes"))
        for version in required:
            if version not in installed:
                users = [where for where, item in commands(quality) if item.get("java") == version]
                found.append({
                    "missing": f"Java {version} is not installed.",
                    "needed": _listed(users) + f" run on Java {version}",
                    "looked": ("[quality.jdk_homes], JAVA_HOME, java on PATH, /usr/libexec/java_home, ~/.sdkman, "
                               "/usr/lib/jvm and the JDKs the build tool downloaded"),
                    "action": (f"Install a Java {version} JDK, or name its folder under [quality.jdk_homes] in "
                               f".verrun/verrun.local.toml, and confirm with {cli()} doctor.")})

    for module in quality.get("modules", []):
        if not any(name.startswith(module + "/") for name in listed):
            found.append({
                "missing": f"The module folder {module} holds no source file.",
                "needed": "[quality] modules: a test file must belong to a module, and RED runs the tests of one",
                "looked": f"the {len(listed)} source files [workspace] selects",
                "action": (f"Correct the name in modules, or add {module}/ to prefixes in [workspace] of "
                           ".verrun/verrun.toml.")})

    for layout in quality.get("migrations", []):
        master = layout.get("master")
        if master and master not in listed:
            found.append({
                "missing": f"The migration master file {master} is not among the source files.",
                "needed": "[[quality.migrations]]: a task that adds a migration must register it in this file",
                "looked": f"the {len(listed)} source files [workspace] selects",
                "action": "Correct master in [[quality.migrations]], or add the file to [workspace]."})
    return found


def described(found):
    """The problems as lines for the terminal: what is missing, what needs it, where it was looked for, what to do."""
    text = []
    for item in found:
        text += [f"  MISSING · {item['missing']}", f"    Needed by: {item['needed']}.",
                 f"    Looked in: {item['looked']}.", f"    Do: {item['action']}"]
    return text
