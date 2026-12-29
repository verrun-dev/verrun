"""Discover literal reactor dependencies. No POM resolution or project execution."""
import json
import tomllib

from verrun.proposal_common import array
import verrun.technologies._pom as _pom
from verrun.technologies._jvm import validate_graph
from verrun.technologies._jvm_adapter import JvmProject, propose


def with_layout(result, graph, integration_tasks, other_units=()):
    """Attach the same data to either JVM proposal, using only the reports actually configured."""
    if not isinstance(result, dict) or not graph:
        return result
    quality = tomllib.loads(result["text"])["quality"]
    validate_graph(graph)
    patterns = {module: [] for module in graph}
    for pattern in quality["checks"][0]["reports"].values():
        owner = max((m for m in graph if pattern.startswith(m + "/")), key=len)
        patterns[owner].append(pattern)
    lines = [""]
    for module in quality["modules"]:
        unit = quality["red"]["reports"].replace("{module}", module)
        extra = {pattern: "src/" + task for owner, task, pattern in other_units if owner == module}
        units = [p for p in patterns[module] if p == unit or p in extra]
        additional = [p for p in patterns[module] if p not in units]
        unit_roots = ["src/test", *extra.values()]
        sources = ["src/" + task for owner, task in integration_tasks if owner == module]
        lines.extend(["[[quality.module_layout]]", f"path = {json.dumps(module)}",
                      f"unit_sources = {array(unit_roots)}", f"integration_sources = {array(sources)}",
                      f"unit_reports = {array(units)}",
                      f"integration_reports = {array(additional)}",
                      f"depends_on = {array(sorted(graph[module]))}", ""])
    return dict(result, text=result["text"] + "\n".join(lines))


def integration_options(projects):
    """Only a property can be overridden. Init requires explicit approval before saving it."""
    skips = {metadata.skip_its for metadata in projects.values()}
    if "literal" in skips:
        raise ValueError(_pom.SKIP_LITERAL)
    return ["-DskipITs=false"] if "property" in skips else []


def _nested(root, names, read, project, inventory, descriptors, rules, kotlin_option):
    modules, parents, metadata, sources, reports = _pom.nested_layout(descriptors, names, inventory)
    integration = integration_options(metadata)
    runner = ["mvn", "-B", "-ntp", *([kotlin_option] if ".kt" in sources[1] else [])]
    return propose(JvmProject(
        tool="Maven", root=root, name=project, names=names, inventory=inventory, read=read, modules=modules,
        sources=sources, build_files=["pom.xml", *sorted(m + "/pom.xml" for m in parents if m)],
        build_directories=["target"], cache_env="MAVEN_REPO_LOCAL",
        red=[*runner, "-pl", "{module}", "-am", "-Dsurefire.failIfNoSpecifiedTests=false", "clean", "test",
             "-Dtest={class}"], verify=[*runner, *integration, "clean", "verify"], report=_pom.SUREFIRE, reports=reports,
        java=metadata[""].version, uses=["maven"], red_output=["BUILD FAILURE", "There are test failures"],
        test_roots=[m + "/src/it" for m in modules if m + "/" + _pom.FAILSAFE in reports.values()],
        summary="Nested Maven modules: " + ", ".join(modules),
        evidence=["Review nested project settings and migration locations before running checks"]), rules)


def maven_proposal(root, names, read, project, tracked, ordinary, rules, kotlin_option):
    if "pom.xml" not in names:
        if any(name.endswith("/pom.xml") for name in names):
            return "a Maven pom.xml outside the repository root needs manual module configuration"
        return None
    inventory = set(names if tracked is None else tracked)
    try:
        descriptors = _pom.reactor(root, set(names) & inventory, getattr(names, "_read_build", read))
        if any("/" in path for path in descriptors):
            result = _nested(root, names, read, project, inventory, descriptors, rules, kotlin_option)
        else:
            result = ordinary(root, names, read, project, tracked)
        if not isinstance(result, dict) or len(descriptors) == 1:
            return result
        quality = tomllib.loads(result["text"])["quality"]
        modules = quality["modules"]
        if not any("/" in m or descriptors[m].findtext("artifactId") for m in modules):
            return result  # No reactor identities to infer a dependency graph from.
        graph = _pom.reactor_edges(descriptors, modules)
        reports = quality["checks"][0]["reports"].values()
        sources = [(m, source) for m in modules if m + "/" + _pom.FAILSAFE in reports
                   for source in ("it", "test")]
        return with_layout(result, graph, sources)
    except ValueError as error:
        return f"Maven module discovery: {error}"
