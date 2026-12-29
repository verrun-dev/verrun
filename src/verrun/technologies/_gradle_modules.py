"""Literal Gradle project paths and direct dependencies in Kotlin and Groovy build scripts."""
from pathlib import PurePosixPath
import re
import tomllib

from verrun.technologies._gradle import (GRADLE_BUILDS, GRADLE_REPORTS, GRADLE_SETTINGS, PROJECT_NAME, QUOTED,
                                         blanked, gradle_layout, gradle_reports, gradle_task_report,
                                         without_comments)
from verrun.technologies._jvm_adapter import JvmProject, propose
from verrun.technologies._maven_modules import nested_sources, with_layout
from verrun.technologies._pom import descriptor

LITERAL = re.compile(rf"""project\s*\(\s*(?:path\s*[=:]\s*)?({QUOTED})\s*\)""")
PATH = re.compile(rf":?{PROJECT_NAME}(?::{PROJECT_NAME})*")


def _edges(modules, scripts):
    graph = {module: set() for module in modules}
    for name, source in scripts.items():
        owner = name.rpartition("/")[0]
        text = without_comments(source)
        for call in re.finditer(r"\bproject\s*\(", blanked(text)):
            found = LITERAL.match(text, call.start())
            if not found or owner not in graph:
                raise ValueError("computed or root-level Gradle project dependencies need manual configuration")
            path = found[1][1:-1]
            target = path.removeprefix(":").replace(":", "/")
            if not PATH.fullmatch(path) or target not in graph:
                raise ValueError("a Gradle project dependency is not a declared module")
            graph[owner].add(target)
    return graph


def _nested_modules(settings):
    """Only standalone literal include statements and a literal name for the root."""
    text = without_comments(settings)
    statement = re.compile(rf"""include\s*(?:\(([^()]*)\)|([^()\n]+))|rootProject\.name\s*=\s*{QUOTED}""")
    modules = []
    while text.strip():
        text = text.lstrip()
        match = statement.match(text)
        if not match:
            raise ValueError("nested Gradle projects need literal include declarations")
        if (args := match[1] or match[2]):
            if not re.fullmatch(rf"\s*{QUOTED}(?:\s*,\s*{QUOTED})*\s*,?\s*", args):
                raise ValueError("computed Gradle project includes need manual configuration")
            for token in re.findall(QUOTED, args):
                name = token[1:-1]
                if not PATH.fullmatch(name):
                    raise ValueError("invalid nested Gradle project path")
                modules.append(name.removeprefix(":").replace(":", "/"))
        text = text[match.end():]
        if text and not re.match(r"[ \t]*(?:\r?\n|$)", text):
            raise ValueError("nested Gradle projects need standalone include declarations")
    return list(dict.fromkeys(modules))


def _regular(root, name):
    return (not any((root / p).is_symlink() for p in reversed(PurePosixPath(name).parents))
            and not (root / name).is_symlink() and (root / name).is_file())


def _nested(root, names, read, project, inventory, modules, settings, scripts, tasks, rules, wrapper):
    if any(name not in inventory or not _regular(root, name) for name in wrapper) or not (
            (root / "gradlew").stat().st_mode & 0o111):
        raise ValueError("nested Gradle projects need the executable Gradle wrapper")
    if ("pom.xml" in names or len(set(names).intersection(GRADLE_SETTINGS)) != 1
            or any(name.endswith(tuple("/" + s for s in GRADLE_SETTINGS)) for name in names)):
        raise ValueError("competing project descriptors need manual configuration")
    if any(re.search(r"multiplatform|com\.android\b|^\s*android\s*\{", text, re.I | re.M)
           for text in scripts.values()):
        raise ValueError("Android or Multiplatform projects need manual Gradle configuration")
    parents = {p.as_posix() for m in modules for p in PurePosixPath(m).parents if p.parts}
    if any(f"{p}/{script}" in inventory for p in parents.difference(modules) for script in GRADLE_BUILDS):
        raise ValueError("include each parent with its own Gradle build script explicitly")
    if any(re.search(r"(?:^|/)src/common(Main|Test)/|AndroidManifest[.]xml$", n) for n in inventory):
        raise ValueError("Android or Multiplatform projects need manual Gradle configuration")
    sources = nested_sources(modules, names, inventory)
    reports = gradle_reports(sources[2], tasks)
    runner = ["./gradlew", "--no-daemon", "--console=plain", "--no-build-cache"]
    extra = [":" + module.replace("/", ":") + ":" + task for module, task in tasks]
    parent_files = [name for name in scripts if name.rpartition("/")[0] in parents]
    return propose(JvmProject(
        tool="Gradle", root=root, name=project, names=names, inventory=inventory, read=read, modules=modules,
        sources=sources, build_files=(*settings, *GRADLE_BUILDS, "gradle.properties", "gradlew", *parent_files),
        build_directories=["build", ".gradle", ".kotlin"], cache_env="GRADLE_USER_HOME",
        red=[*runner, ":{module}:test", "--tests", "{suite}"], verify=[*runner, "clean", "build", *extra],
        report=GRADLE_REPORTS, reports={label.replace("/", "-"): value for label, value in reports.items()},
        prefixes=["gradle/", *(m + ("/src/" if m in parents else "/") for m in modules)],
        summary="Nested Gradle projects: " + ", ".join(modules),
        evidence=["Review nested project settings and migration locations before running checks"]), rules)


def gradle_proposal(root, names, read, project, tracked, ordinary, rules, wrapper):
    result = ordinary(root, names, read, project, tracked)
    settings = sorted(set(names).intersection(GRADLE_SETTINGS))
    if len(settings) != 1:
        return result
    build = getattr(names, "_read_build", read)
    inventory = set(names if tracked is None else tracked)
    try:
        if settings[0] not in inventory or (root / settings[0]).is_symlink():
            raise ValueError("the Gradle settings script needs to be in the project inventory")
        script = descriptor(build, settings[0])
        if isinstance(result, dict):
            modules = tomllib.loads(result["text"])["quality"].get("modules", [])
        elif isinstance(result, str) and re.search(rf"""["']:?(?:{PROJECT_NAME}:)+{PROJECT_NAME}["']""",
                                                  without_comments(script)):
            modules = _nested_modules(script)
            if not any("/" in m for m in modules):
                return result
        else:
            return result
        if not modules:
            return result
        scripts = {}
        readable = set(names)
        for module in ["", *modules]:
            base = module + "/" if module else ""
            files = [base + item for item in GRADLE_BUILDS if base + item in readable]
            if len(files) > 1 or (module and not files):
                location = module.replace("/", ":")
                raise ValueError(f"nested Gradle projects ({location}) need one build script each")
            for name in files:
                if name not in inventory or not _regular(root, name):
                    raise ValueError("Gradle modules need regular build scripts in the repository")
                scripts[name] = descriptor(build, name)
        graph = _edges(modules, scripts)
        tasks, _ = gradle_layout(modules, script, scripts, inventory)
        if any("/" in path for path in modules):
            result = _nested(root, names, read, project, inventory, modules, settings, scripts, tasks, rules, wrapper)
        # A separate Test task alone does not prove that it runs integration tests.
        integration = [(m, task) for m, task in tasks if task in {"integrationTest", "intTest"}]
        others = [(m, task, m + "/" + gradle_task_report(task)) for m, task in tasks
                  if (m, task) not in integration]
        return with_layout(result, graph, integration, others)
    except ValueError as error:
        return f"Gradle module discovery: {error}"
