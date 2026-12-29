"""Discover literal reactor dependencies. No POM resolution or project execution."""
from graphlib import CycleError, TopologicalSorter
import json
from pathlib import PurePosixPath
import re
import tomllib
from xml.etree import ElementTree as ET

from verrun.proposal_common import array
import verrun.technologies._pom as _pom
from verrun.technologies._jvm_adapter import JvmProject, propose


def with_layout(result, graph, integration_tasks, other_units=()):
    """Attach the same data to either JVM proposal, using only the reports actually configured."""
    if not isinstance(result, dict) or not graph:
        return result
    quality = tomllib.loads(result["text"])["quality"]
    try:
        TopologicalSorter(graph).prepare()
    except CycleError:
        raise ValueError("module dependencies form a cycle") from None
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


def nested_sources(modules, names, inventory):
    """Like jvm_sources, split at a source root instead of the first slash."""
    tests, languages, tested = [], set(), set()
    allowed, candidates = set(names), set(modules)
    for path in inventory:
        if "/src/" not in "/" + path or not path.endswith((".java", ".kt")):
            continue
        module = next((p.as_posix() for p in PurePosixPath(path).parents if p.as_posix() in candidates), None)
        if not module or not path.startswith(module + "/src/"):
            raise ValueError("nested JVM sources outside declared modules need manual configuration")
        if path.startswith(module + "/src/test/"):
            tested.add(module)
            if path in allowed:
                tests.append(path)
        if path in allowed:
            languages.add(PurePosixPath(path).suffix)
    if not tests:
        raise ValueError("the modules have no Java or Kotlin tests under src/test")
    if len({name.replace("/", "-") for name in modules}) != len(modules):
        raise ValueError("ambiguous nested JVM module report labels")
    return sorted(tests), sorted(languages), sorted(tested)


def _reactor(root, names, read):
    """Walk only declared, in-tree child descriptors. A parent with no sources is an aggregate."""
    pending, descriptors = [""], {}
    for module in pending:
        name = (module + "/" if module else "") + "pom.xml"
        path = root / name
        if (name not in names or any((root / p).is_symlink() for p in reversed(PurePosixPath(name).parents))
                or path.is_symlink() or module and not path.is_file()):
            raise ValueError("a declared Maven module needs a readable pom.xml in the project inventory")
        pom = ET.fromstring(_pom.descriptor(read, name), parser=ET.XMLParser(target=_pom._ProjectTree()))
        ns = pom.tag.removesuffix("project")
        if ns in {"{http://maven.apache.org/POM/4.0.0}", "{http://maven.apache.org/POM/4.1.0}"}:
            for item in pom.iter():
                item.tag = item.tag.removeprefix(ns)
        if pom.tag != "project":
            raise ValueError("unsupported root element in pom.xml")
        if pom.find("subprojects") is not None or pom.find("subProjects") is not None:
            raise ValueError("Maven 4 subprojects need manual module configuration")
        if pom.find("profiles/profile/modules") is not None:
            raise ValueError("its Maven profiles may change the module list")
        for child in pom.findall("modules/module"):
            part = (child.text or "").strip()
            target = f"{module}/{part}" if module else part
            if (len(child) or not re.fullmatch(r"[A-Za-z0-9][\w.-]*(?:/[A-Za-z0-9][\w.-]*)*", part)
                    or target in pending):
                raise ValueError("ambiguous or invalid module path in pom.xml")
            pending.append(target)
        descriptors[module] = pom
    return descriptors


def _edges(descriptors, modules):
    by_name = {}
    for module in modules:
        pom = descriptors[module]
        group, artifact, version = _pom.coordinates(pom, pom.find("parent"))
        if "$" in group + artifact:
            raise ValueError("computed Maven reactor coordinates need manual configuration")
        if group and artifact:
            if (group, artifact) in by_name:
                raise ValueError("duplicate Maven reactor coordinates")
            by_name[group, artifact] = module, version
    graph = {module: set() for module in modules}
    for module in modules:
        pom = descriptors[module]
        group, _, version = _pom.coordinates(pom, pom.find("parent"))
        if pom.find("profiles/profile/dependencies/dependency") is not None:
            raise ValueError("Maven profiles can change module dependencies")
        for dep in pom.findall("dependencies/dependency"):
            namespace, artifact, wanted = _pom.coordinates(dep)
            if namespace == "${project.groupId}":
                namespace = group
            if wanted == "${project.version}":
                wanted = version
            if "$" in namespace + artifact:
                raise ValueError("computed Maven dependency coordinates need manual configuration")
            if (namespace, artifact) in by_name:
                target, actual = by_name[namespace, artifact]
                if wanted and wanted != actual:
                    raise ValueError("Maven reactor dependency version needs manual configuration")
                graph[module].add(target)
    return graph


def _nested(root, names, read, project, inventory, descriptors, rules, kotlin_option):
    parents = {m for m, p in descriptors.items() if p.find("modules/module") is not None}
    if any(m and descriptors[m].findtext("packaging", "").strip() != "pom" for m in parents):
        raise ValueError("nested Maven parent modules need pom packaging")
    modules = [m for m in descriptors if m and m not in parents]
    sources = nested_sources(modules, names, inventory)
    # Aggregation has already been read and validated. Reuse the same plugin, profile and skip checks.
    metadata = {}
    for name, pom in descriptors.items():
        if (section := pom.find("modules")) is not None:
            pom.remove(section)
        data = _pom.project_metadata(ET.tostring(pom, encoding="unicode"), reactor=metadata.get(""))
        if data.skip_its:
            raise ValueError(_pom.SKIP_LITERAL if data.skip_its == "literal" else _pom.SKIP_PROPERTY)
        if name in parents and (data.failsafe or data.managed_failsafe):
            raise ValueError("nested Maven parents with Failsafe need manual integration reports")
        if not name or name not in parents:
            metadata[name + "/" if name else ""] = data
    reports = _pom.maven_reports(metadata, inventory)
    if not reports:
        reports = {m.replace("/", "-"): m + "/" + _pom.SUREFIRE for m in sources[2]}
    runner = ["mvn", "-B", "-ntp", *([kotlin_option] if ".kt" in sources[1] else [])]
    return propose(JvmProject(
        tool="Maven", root=root, name=project, names=names, inventory=inventory, read=read, modules=modules,
        sources=sources, build_files=["pom.xml", *sorted(m + "/pom.xml" for m in parents if m)],
        build_directories=["target"], cache_env="MAVEN_REPO_LOCAL",
        red=[*runner, "-pl", "{module}", "-am", "-Dsurefire.failIfNoSpecifiedTests=false", "clean", "test",
             "-Dtest={class}"], verify=[*runner, "clean", "verify"], report=_pom.SUREFIRE, reports=reports,
        java=metadata[""].version, uses=["maven"], red_output=["BUILD FAILURE", "There are test failures"],
        summary="Nested Maven modules: " + ", ".join(modules),
        evidence=["Review nested project settings and migration locations before running checks"]), rules)


def maven_proposal(root, names, read, project, tracked, ordinary, rules, kotlin_option):
    if "pom.xml" not in names:
        if any(name.endswith("/pom.xml") for name in names):
            return "a Maven pom.xml outside the repository root needs manual module configuration"
        return None
    inventory = set(names if tracked is None else tracked)
    try:
        descriptors = _reactor(root, set(names) & inventory, getattr(names, "_read_build", read))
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
        graph = _edges(descriptors, modules)
        reports = quality["checks"][0]["reports"].values()
        sources = [(m, source) for m in modules if m + "/" + _pom.FAILSAFE in reports
                   for source in ("it", "test")]
        return with_layout(result, graph, sources)
    except (ValueError, LookupError, ET.ParseError) as error:
        return f"Maven module discovery: {error}"
