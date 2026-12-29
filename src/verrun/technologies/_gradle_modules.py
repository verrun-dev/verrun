"""Literal Gradle project paths and direct dependencies in Kotlin and Groovy build scripts."""
from pathlib import PurePosixPath
import tomllib

from verrun.technologies._gradle import (GRADLE_BUILDS, GRADLE_REPORTS, GRADLE_SETTINGS, gradle_layout,
                                         gradle_modules, gradle_reports, gradle_task_report, nested_layout,
                                         project_edges)
from verrun.technologies._jvm_adapter import JvmProject, propose
from verrun.technologies._maven_modules import with_layout
from verrun.technologies._pom import descriptor


def _regular(root, name):
    return (not any((root / p).is_symlink() for p in reversed(PurePosixPath(name).parents))
            and not (root / name).is_symlink() and (root / name).is_file())


def _nested(root, names, read, project, inventory, modules, settings, scripts, tasks, rules, wrapper):
    if any(name not in inventory or not _regular(root, name) for name in wrapper) or not (
            (root / "gradlew").stat().st_mode & 0o111):
        raise ValueError("nested Gradle projects need the executable Gradle wrapper")
    parents, sources = nested_layout(names, inventory, modules, scripts)
    reports = gradle_reports(sources[2], tasks)
    runner = ["./gradlew", "--no-daemon", "--console=plain", "--no-build-cache"]
    extra = [":" + module.replace("/", ":") + ":" + task for module, task in tasks]
    # Custom tasks need a conventional language directory for class-to-report matching.
    test_roots = []
    for module, task in tasks:
        source = f"{module}/src/{task}"
        if task in {"integrationTest", "intTest"}:
            test_roots.append(source)
        else:
            test_roots.extend([source + "/java", source + "/kotlin"])
    parent_files = [name for name in scripts if name.rpartition("/")[0] in parents]
    return propose(JvmProject(
        tool="Gradle", root=root, name=project, names=names, inventory=inventory, read=read, modules=modules,
        sources=sources, build_files=(*settings, *GRADLE_BUILDS, "gradle.properties", "gradlew", *parent_files),
        build_directories=["build", ".gradle", ".kotlin"], cache_env="GRADLE_USER_HOME",
        red=[*runner, ":{module}:test", "--tests", "{suite}"], verify=[*runner, "clean", "build", *extra],
        report=GRADLE_REPORTS, reports=reports,
        test_roots=test_roots,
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
        else:
            modules = gradle_modules(script, nested_paths=True)
            if isinstance(modules, str) or not any("/" in m for m in modules):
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
        graph = project_edges(modules, scripts)
        tasks, _ = gradle_layout(modules, script, scripts, inventory)
        if any(task.casefold() == "main" for _, task in tasks):
            raise ValueError("a Gradle Test task cannot use src/main")
        if any("/" in path for path in modules):
            result = _nested(root, names, read, project, inventory, modules, settings, scripts, tasks, rules, wrapper)
        # A separate Test task alone does not prove that it runs integration tests.
        integration = [(m, task) for m, task in tasks if task in {"integrationTest", "intTest"}]
        others = [(m, task, m + "/" + gradle_task_report(task)) for m, task in tasks
                  if (m, task) not in integration]
        return with_layout(result, graph, integration, others)
    except ValueError as error:
        return f"Gradle module discovery: {error}"
