"""Read literal build metadata without evaluating Maven profiles or fetching XML resources."""
from dataclasses import dataclass
import json
from pathlib import PurePosixPath
import re
from xml.etree import ElementTree as ET

from verrun.proposal_common import CUT, TOO_LONG
from verrun.technologies._jvm import jvm_sources, nested_sources, validate_graph


@dataclass(frozen=True)
class Project:
    modules: tuple[str, ...]
    version: int | None = None
    property_name: str | None = None
    failsafe: str | None = None  # bound, possible-inheritance, unbound, or absent
    skip_its: str | None = None
    testcontainers: bool = False
    coordinates: tuple[str, ...] = ()
    skip_property: str = "false"
    managed_failsafe: bool = False
    literal_failsafe: bool = False


FAILSAFE_PLUGIN = "maven-failsafe-plugin"
SUREFIRE_PLUGIN = "maven-surefire-plugin"
PHASES = ("validate initialize generate-sources process-sources generate-resources process-resources compile "
          "process-classes generate-test-sources process-test-sources generate-test-resources process-test-resources "
          "test-compile process-test-classes test prepare-package package pre-integration-test integration-test "
          "post-integration-test verify").split()


def plugins(root, path, artifact):
    return [plugin for plugin in root.findall(path)
            if plugin.findtext("artifactId", "").strip() == artifact
            and plugin.findtext("groupId", "org.apache.maven.plugins").strip() == "org.apache.maven.plugins"]


def _plain_build(root):
    """Restrict inheritance to direct local declarations, without profile or report overrides."""
    properties = {"maven.compiler.release", "maven.compiler.target", "project.build.sourceEncoding", "java.version"}
    overrides = ("profiles", "build/directory", "build/extensions", ".//configuration/reportsDirectory",
                 ".//configuration/skipTests", ".//configuration/skip", ".//configuration/skipITs")
    return (all(root.find(path) is None for path in overrides)
            and all(prop.tag in properties for prop in root.findall("properties/*")))


def _literal_failsafe(root, managed):
    """One local parent, one literal execution. Do not approximate Maven's configuration merging."""
    if (len(managed) != 1 or root.find("parent") is not None or root.findtext("packaging", "").strip() != "pom"
            or not _plain_build(root) or any("$" in value for value in coordinates(root))
            or plugins(root, "build/plugins/plugin", FAILSAFE_PLUGIN)):
        return False
    plugin = managed[0]
    configuration = plugin.findall("configuration/*")
    if (any(node.attrib for node in plugin.iter())
            or any(node.tag not in {"groupId", "artifactId", "version", "configuration", "executions"}
                   for node in plugin)
            or len({node.tag for node in plugin}) != len(plugin)
            or not re.fullmatch(r"3[.]\d+[.]\d+", plugin.findtext("version", "").strip())
            or [node.tag for node in plugin.findall("executions/*")] != ["execution"]
            or [node.tag for node in plugin.findall("executions/execution/*")] != ["goals"]):
        return False
    goals = plugin.findall("executions/execution/goals/*")
    allowed = {("forkCount", "0"), ("forkCount", "1"), ("failIfNoTests", "true")}
    return ([(goal.tag, (goal.text or "").strip()) for goal in goals]
            == [("goal", "integration-test"), ("goal", "verify")]
            and len({entry.tag for entry in configuration}) == len(configuration)
            and not any(len(node) for node in goals + configuration)
            and all((entry.tag, (entry.text or "").strip()) in allowed for entry in configuration))


def failsafe_settings(root, skip_property, inherited_management, literal_failsafe):
    path = "build/plugins/plugin"
    management = "build/pluginManagement/plugins/plugin"
    active = plugins(root, path, FAILSAFE_PLUGIN)
    managed = plugins(root, management, FAILSAFE_PLUGIN)
    problem = "Maven Failsafe bindings need manual report configuration"
    for profile in root.findall("profiles/profile"):
        if (plugins(profile, path, FAILSAFE_PLUGIN) or (active and plugins(profile, management, FAILSAFE_PLUGIN))
                or (active and profile.find("properties/skipITs") is not None)):
            raise ValueError(problem + " because Maven profiles may change them")
    if not active:
        return None, None
    if inherited_management:
        if (literal_failsafe and len(active) == 1 and not managed and _plain_build(root)
                and not any(node.attrib for node in active[0].iter())
                and len({node.tag for node in active[0]}) == len(active[0])
                and all(node.tag in {"groupId", "artifactId"} and not len(node) for node in active[0])):
            return "bound", None
        raise ValueError(problem + " because the reactor parent declares Failsafe in pluginManagement. "
                         "Check inherited integration-test and verify goals and each module's Surefire and "
                         "Failsafe report paths before configuring .verrun/verrun.toml")
    if len(active) > 1 or len(managed) > 1:
        raise ValueError(problem)
    plugin = active[0]
    managed_plugin = managed[0] if managed else ET.Element("plugin")
    parent_executions = managed_plugin.findall("executions/execution")
    executions = plugin.findall("executions/execution")
    if executions and parent_executions:
        raise ValueError(problem + " because pluginManagement also declares executions")
    executions = executions or parent_executions
    plugin_skip = plugin.findtext("configuration/skipITs", managed_plugin.findtext("configuration/skipITs"))
    bound, skips = set(), set()
    for execution in executions:
        goals = {goal.text.strip() for goal in execution.findall("goals/goal") if goal.text}
        goals &= {"integration-test", "verify"}
        if not goals:
            continue
        phase = execution.findtext("phase")
        if phase is not None and phase.strip() not in PHASES:
            raise ValueError(problem + " because an execution phase is outside the known verify lifecycle")
        bound.update(goals)
        if "integration-test" in goals:
            setting = execution.findtext("configuration/skipITs", plugin_skip)
            value = setting.strip() if setting is not None else "${skipITs}"
            if value == "${skipITs}":
                value = skip_property
                origin = "property"
            else:
                origin = "literal"
            if value.lower() == "true":
                skips.add(origin)
            elif value.lower() != "false":
                raise ValueError(problem + " because skipITs is computed")
    if not bound:
        # A parent (notably spring-boot-starter-parent) may supply both goals. Its effective
        # bindings and output path cannot be proved from a local declaration alone.
        state = "possible-inheritance" if root.find("parent") is not None else "unbound"
        return (state if not executions else None), None
    if bound != {"integration-test", "verify"}:
        raise ValueError(problem + " because both integration-test and verify must be bound")
    report_plugins = [plugin, managed_plugin, *plugins(root, path, SUREFIRE_PLUGIN),
                      *plugins(root, management, SUREFIRE_PLUGIN)]
    if any(item.find(".//configuration/reportsDirectory") is not None for item in report_plugins):
        raise ValueError(problem + " because a report directory is customised")
    return "bound", "literal" if "literal" in skips else "property" if skips else None


class _ProjectTree(ET.TreeBuilder):
    def doctype(self, name, pubid, system):
        raise ValueError("its pom.xml declares a document type")


def coordinates(element, parent=None):
    return tuple(element.findtext(key, parent.findtext(key, "") if parent is not None else "").strip()
                 for key in ("groupId", "artifactId", "version"))


def project_metadata(text, reactor=None):
    """Return literal root declarations or refuse an ambiguous module inventory."""
    try:
        root = ET.fromstring(text, parser=ET.XMLParser(target=_ProjectTree()))
    except (ET.ParseError, LookupError, ValueError) as error:
        raise ValueError("its pom.xml needs well-formed XML without a document type") from error
    if root.tag not in ("project", "{http://maven.apache.org/POM/4.0.0}project"):
        raise ValueError("its pom.xml does not have a supported project root")
    ns = root.tag.removesuffix("project")
    if ns:
        for item in root.iter():
            item.tag = item.tag.removeprefix(ns)
    if root.find("profiles/profile/modules") is not None:
        raise ValueError("its Maven profiles may change the module list")
    modules = {}
    for item in root.findall("modules/module"):
        name = (item.text or "").strip()
        # One literal folder is also one -pl argument. Reject options, lists and selectors.
        if len(item) or not re.fullmatch(r"\w[\w.-]*", name) or name in modules:
            raise ValueError("its Maven modules are not folders at the top of the repository")
        modules[name] = None
    parent = root.find("parent")
    inherits = (reactor is not None and parent is not None and all(reactor.coordinates)
                and coordinates(parent) == reactor.coordinates
                and parent.findtext("relativePath", "../pom.xml").strip() in {"..", "../", "../pom.xml"})
    skip_property = root.findtext("properties/skipITs", reactor.skip_property if inherits else "false").strip()
    managed = plugins(root, "build/pluginManagement/plugins/plugin", FAILSAFE_PLUGIN)
    failsafe, skip_its = failsafe_settings(root, skip_property, inherits and reactor.managed_failsafe,
                                           inherits and reactor.literal_failsafe)
    testcontainers = any(dependency.findtext("groupId", "").strip() == "org.testcontainers"
                         for dependency in root.findall("dependencies/dependency")
                         + root.findall("profiles/profile/dependencies/dependency"))
    version, property_name = None, None
    for tag in ("maven.compiler.release", "java.version", "maven.compiler.target"):
        value = root.findtext(f"properties/{tag}", "").strip()
        if value.isascii() and value.isdecimal() and len(value) <= 3 and int(value) >= 11:
            version, property_name = int(value), tag
            break
    return Project(tuple(modules), version, property_name, failsafe, skip_its, testcontainers,
                   coordinates(root, parent), skip_property,
                   bool(managed), _literal_failsafe(root, managed))


VITEST_REPORT = "target/vitest-reports/TEST-frontend.xml"


def frontend_report(label, path) -> str | None:
    """Return the module owning a dedicated frontend test report."""
    if isinstance(path, str) and path.endswith("/" + VITEST_REPORT):
        module = path.removesuffix("/" + VITEST_REPORT)
        if module and label == module.replace("/", "-") + "-vitest":
            return module
    return None


@dataclass(frozen=True)
class NpmFrontend:
    module: str
    stack: str
    tested: bool

    tools = (("node", "Node.js"), ("npm", "npm"))
    programs = tuple(dict(tools))
    hint = "Install Node.js with npm or add both programs to PATH."

    @property
    def reports(self):
        if not self.tested:
            return {}
        return {self.module.replace("/", "-") + "-vitest": self.module + "/" + VITEST_REPORT}

    @property
    def summary(self):
        checks = "Vitest tests required" if self.tested else "build only, no separate test evidence"
        return f"Frontend in {self.module}/ · {self.stack} · npm via Maven · {checks}"


def _staged_commands(pom):
    """Read literal npm executions in one clean build directory, in lifecycle order."""
    if any(pom.find(tag) is not None for tag in ("profiles", "build/directory", "properties/exec.skip")):
        return []
    bound = [p for p in pom.findall("build/plugins/plugin")
             if p.findtext("artifactId", "").strip() == "exec-maven-plugin"
             and p.findtext("groupId", "").strip() == "org.codehaus.mojo"]
    if len(bound) != 1:
        return []
    plugin, commands = bound[0], []
    for execution in plugin.findall("executions/execution"):
        phase = execution.findtext("phase", "").strip()
        if phase not in PHASES or "exec" not in [g.text for g in execution.findall("goals/goal")]:
            continue

        def setting(key, fallback=""):
            key = "configuration/" + key
            return execution.findtext(key, plugin.findtext(key, fallback)).strip()

        if (setting("executable") != "npm" or setting("skip", "false") != "false"
                or setting("workingDirectory") != "${project.build.directory}/ui"
                or any(e.find("configuration/arguments") is not None for e in (plugin, execution))):
            continue
        commands.append((PHASES.index(phase), setting("commandlineArgs").split()))
    return sorted(commands, key=lambda pair: pair[0])


def npm_frontends(descriptors, names, read):
    """The proposal and repository evidence checks use the same reactor and manifest."""
    result = []
    for module, pom in descriptors.items():
        base = module + "/"
        manifest = base + "package.json"
        if (not module or pom.find("modules") is not None or manifest not in names
                or base + "package-lock.json" not in names):
            continue
        commands = _staged_commands(pom)
        if not commands:
            continue
        try:
            package = json.loads(read(manifest) or "{}")
        except (ValueError, RecursionError):
            continue
        if not isinstance(package, dict) or not isinstance(package.get("scripts"), dict):
            continue
        scripts = package["scripts"]
        deps = {dep for group in ("dependencies", "devDependencies") if isinstance(package.get(group), dict)
                for dep in package[group]}
        if not isinstance(scripts.get("build"), str) or not scripts["build"].strip():
            continue
        installed = built = tested = False
        for phase, argv in commands:
            if argv[:1] == ["ci"]:
                installed, built, tested = True, False, False
            elif installed and argv == ["run", "build"]:
                built = True
            elif (built and phase >= PHASES.index("test")
                  and argv == ["run", "test", "--", "--reporter=junit",
                               "--outputFile=../" + VITEST_REPORT.removeprefix("target/")]):
                tested = True
        if not built:
            continue
        files = [n for n in names if n.startswith(base + "src/")]
        test = scripts.get("test")
        tested = (tested and "vitest" in deps and isinstance(test, str)
                  and bool(re.fullmatch(r"vitest run(?: --[\w=-]+)*", test))
                  and any(re.search(r"\.(?:test|spec)\.[jt]sx?$", n) for n in files))
        stack = [title for dep, title in (("react", "React"), ("typescript", "TypeScript"), ("vite", "Vite"))
                 if dep in deps]
        result.append(NpmFrontend(module, " + ".join(stack) or "JavaScript", tested))
    return result


SUREFIRE = "target/surefire-reports/TEST-*.xml"
FAILSAFE = "target/failsafe-reports/TEST-*.xml"
SKIP_PROPERTY = ("Maven Failsafe has skipITs=true. Review and explicitly approve -DskipITs=false "
                 "in the Maven verification command to enable integration tests")
SKIP_LITERAL = "Maven Failsafe has a literal skipITs=true. Review the POM and enable integration tests"
MANUAL_MAVEN = "Maven Failsafe is bound and needs manual report configuration"


def descriptor(read, name):
    text = read(name)
    if text is None:
        raise ValueError(f"its {name} could not be read as text")
    if CUT.search(text):
        raise ValueError(TOO_LONG.format(name=name))
    return text


def maven_layout(names, read):
    root = project_metadata(descriptor(read, "pom.xml"))
    projects = {"": root}
    for module in root.modules:
        name = f"{module}/pom.xml"
        if name not in names:
            raise ValueError("a declared Maven module needs a readable pom.xml in the project inventory")
        child = project_metadata(descriptor(read, name), reactor=root)
        if child.modules:
            raise ValueError("nested Maven modules need explicit test reports")
        projects[f"{module}/"] = child
    return projects


def module_tests(names, base, directory):
    prefix = base + directory
    return [name[len(prefix):] for name in names if name.startswith(prefix) and name.endswith((".java", ".kt"))]


def maven_reports(projects, names):
    """An enterprise check needs separate reports, including each reactor module that has unit tests."""
    integration = [base for base, project in projects.items() if project.failsafe == "bound"]
    bases = list(projects)[1:] or [""]
    for base in bases:
        nested = base and any("/src/it/" in path or "/src/test/" in path
                              for path in names if path.startswith(base) and not path[len(base):].startswith("src/")
                              and path.endswith((".java", ".kt")))
        if nested or (base not in integration and module_tests(names, base, "src/it/")):
            raise ValueError("nested Maven tests or integration tests need explicit reports")
    if not integration:
        return {}
    if len(projects) > 1 and "" in integration:
        raise ValueError(MANUAL_MAVEN + " because a reactor root may pass executions to its modules")
    units = [base for base in bases if any(
        base not in integration or not re.fullmatch(r"(?:IT.*|.*IT|.*ITCase)\.(?:java|kt)", PurePosixPath(path).name)
        for path in module_tests(names, base, "src/test/"))]
    if not units:
        raise ValueError(MANUAL_MAVEN + " because no separate unit test sources were identified")
    return {**{base.replace("/", "-") + "unit": base + SUREFIRE for base in units},
            **{base.replace("/", "-") + "integration": base + FAILSAFE for base in integration}}


def failsafe_caution(projects):
    if any(project.failsafe in {"possible-inheritance", "unbound"} for project in projects.values()):
        return ("Maven Failsafe is declared without local executions. Check inherited bindings and "
                "register the integration reports if the build runs integration tests")
    return None


def reactor(root, names, read):
    """Walk only declared, in-tree child descriptors. A parent with no sources is an aggregate."""
    pending, descriptors = [""], {}
    for module in pending:
        name = (module + "/" if module else "") + "pom.xml"
        # In verification, the metadata reader enforces inventory and path safety on the snapshot.
        if name not in names or root is not None and (
                any((root / p).is_symlink() for p in reversed(PurePosixPath(name).parents))
                or (root / name).is_symlink() or module and not (root / name).is_file()):
            raise ValueError("a declared Maven module needs a readable pom.xml in the project inventory")
        try:
            pom = ET.fromstring(descriptor(read, name), parser=ET.XMLParser(target=_ProjectTree()))
        except (LookupError, ET.ParseError) as error:
            raise ValueError(f"{name} needs well-formed XML") from error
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


def reactor_edges(descriptors, modules):
    by_name = {}
    for module in modules:
        pom = descriptors[module]
        group, artifact, version = coordinates(pom, pom.find("parent"))
        if "$" in group + artifact:
            raise ValueError("computed Maven reactor coordinates need manual configuration")
        if group and artifact:
            if (group, artifact) in by_name:
                raise ValueError("duplicate Maven reactor coordinates")
            by_name[group, artifact] = module, version
    graph = {module: set() for module in modules}
    for module in modules:
        pom = descriptors[module]
        group, _, version = coordinates(pom, pom.find("parent"))
        if pom.find("profiles/profile/dependencies/dependency") is not None:
            raise ValueError("Maven profiles can change module dependencies")
        for dep in pom.findall("dependencies/dependency"):
            namespace, artifact, wanted = coordinates(dep)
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


def nested_layout(descriptors, names, inventory):
    """Discover leaves and reports identically at proposal and verification time."""
    parents = {m for m, p in descriptors.items() if p.find("modules/module") is not None}
    if any(m and descriptors[m].findtext("packaging", "").strip() != "pom" for m in parents):
        raise ValueError("nested Maven parent modules need pom packaging")
    modules = [m for m in descriptors if m and m not in parents]
    if any(m.startswith(other + "/") for m in modules for other in modules):
        raise ValueError("nested Maven source modules with overlapping folders need manual configuration")
    sources = nested_sources(modules, names, inventory)
    # Aggregation has already been read and validated. Reuse the same plugin, profile and skip checks.
    metadata = {}
    for name, pom in descriptors.items():
        if (section := pom.find("modules")) is not None:
            pom.remove(section)
        data = project_metadata(ET.tostring(pom, encoding="unicode"), reactor=metadata.get(""))
        if name in parents and (data.failsafe or data.managed_failsafe or data.skip_property != "false"):
            raise ValueError("nested Maven parents with Failsafe need manual integration reports")
        if not name or name not in parents:
            metadata[name + "/" if name else ""] = data
    reports = maven_reports(metadata, inventory)
    if not reports:
        reports = {m.replace("/", "-"): m + "/" + SUREFIRE for m in sources[2]}
    return modules, parents, metadata, sources, reports


def describe_coverage(names, read, found):
    if "pom.xml" in names:
        descriptors = reactor(None, names, read)
        if any("/" in path for path in descriptors):
            modules, _, projects, _, reports = nested_layout(descriptors, names, names)
            validate_graph(reactor_edges(descriptors, modules))
        else:
            projects = maven_layout(names, read)
            reports = maven_reports(projects, names)
            if not reports and len(projects) > 1:
                _, _, tested = jvm_sources(names, None, projects[""].modules)
                reports = {module: module + "/" + SUREFIRE for module in tested}
        found.signals.append("Maven Surefire")
        if any(project.testcontainers for project in projects.values()):
            found.signals.append("Testcontainers dependency")
        if caution := failsafe_caution(projects):
            found.signals.append(caution)
        if any(project.failsafe in {"bound", "possible-inheritance"} for project in projects.values()):
            found.signals.append("Maven Failsafe")
        if any(project.skip_its == "literal" for project in projects.values()):
            found.problem = SKIP_LITERAL
        found.skip_override = [base + FAILSAFE for base, project in projects.items()
                               if project.skip_its == "property"]
        found.required.update(reports)
        for frontend in npm_frontends(descriptors, names, read):
            found.signals.append(frontend.summary)
            if frontend.reports.keys() & found.required.keys():
                raise ValueError("ambiguous Maven frontend report group")
            found.required.update(frontend.reports)
