"""The proposal Maven and Gradle share. A plugin recognises its build and describes it as a JvmProject; this
module applies the JVM rules both follow and writes the settings. Nothing here runs a command or writes a file.

The plugin supplies language and source discovery conventions through JvmRules."""
from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import dataclass
import json
from pathlib import Path

from verrun.proposal_common import ROOT_FILES, array, classification, existing, header, report_lines

DIFF = ("git", "diff", "--check")
FAILURE_TYPES = ("org.opentest4j.AssertionFailedError", "java.lang.AssertionError")
SUITE = "the fully qualified test class, package.ClassName"


@dataclass(frozen=True)
class JvmRules:
    """The helpers of _jvm, _jvm_test_rules and _spring_liquibase, the same for every JVM build tool."""
    languages: Mapping[str, str]
    red_notes: Mapping[str, tuple[str, str]]
    resources: Callable
    class_rules: Callable
    migrations: Callable
    contracts: Callable | None = None


@dataclass(frozen=True, kw_only=True)
class JvmProject:
    """One recognised JVM build, as its plugin describes it. Patterns and folders are relative to a module."""
    tool: str  # "Maven": the check is named MAVEN and the shape is "a Maven project"
    root: Path
    name: str
    names: Collection[str]  # the files init may read
    inventory: Collection[str]  # every file Git tracks or would track
    read: Callable[[str], str | None]  # reads a source or resource file
    modules: Sequence[str]
    sources: tuple[Sequence[str], Sequence[str], Sequence[str]]  # jvm_sources: tests, extensions, tested modules
    build_files: Sequence[str]  # workspace files at the top, before ROOT_FILES; only existing ones are named
    build_directories: Sequence[str]
    cache_env: str
    red: Sequence[str]
    verify: Sequence[str]
    report: str  # where one module writes its unit test reports
    summary: str  # the first line of evidence
    evidence: Sequence[str]  # after the line about the test files
    frontends: Sequence = ()
    ui_sources: Sequence[str] = ()
    closing_evidence: Sequence[str] = ()  # after the notes about migrations and resources
    java: int | None = None
    prefixes: Sequence[str] = ()  # workspace prefixes, when they are not the modules or src/
    reports: Mapping[str, str] | None = None  # named reports of the check, in place of one per tested module
    uses: Sequence[str] = ()
    red_output: Sequence[str] = ()
    input_roots: Sequence[str] = ()  # extra test sources already covered by the build
    test_roots: Sequence[str] = ()  # extra test sources in modules with a separate report


def optional(key, values):
    return [f"{key} = {array(values)}"] if values else []


def propose(project, rules):
    """The proposal of a recognised project: shape, settings text, evidence and commands."""
    modules, check = project.modules, project.tool.upper()
    tests, extensions, tested = project.sources
    bases = [module + "/" for module in modules] or [""]
    added, said = rules.resources(project.names, bases)
    assertion, example = rules.red_notes[".kt" if ".kt" in extensions else ".java"]
    units = {module: module for module in tested} if modules else {"": "tests"}
    if project.reports:
        units = {pattern.removesuffix(project.report).rstrip("/"): label
                 for label, pattern in project.reports.items() if pattern.endswith(project.report)}
    test_classes, note = rules.class_rules(tests, project.inventory, project.read, check, units)
    migrations, migration_notes = rules.migrations(bases, project.inventory, project.names, project.read)
    java = [f"java = {project.java}"] if project.java else []
    uses = optional("uses", project.uses)
    reports = dict(project.reports or {})
    if any(ui.reports for ui in project.frontends):
        if not reports:
            reports = {m: m + "/" + project.report for m in tested}
        for ui in project.frontends:
            if reports.keys() & ui.reports.keys():
                raise ValueError("ambiguous frontend report group")
            reports.update(ui.reports)
    named = [f"reports.{json.dumps(label)} = {json.dumps(pattern)}"
             for label, pattern in reports.items()]
    # Classification's '*' is exactly one directory. Do not open undeclared siblings at deeper levels.
    roots = bases if any("/" in module for module in modules) else ["*/"] if modules else [""]
    test_roots = [base + "src/test" for base in roots] + list(project.test_roots)
    inputs = (*project.test_roots, *project.input_roots)
    contracts = rules.contracts(project.names, bases, inputs) if rules.contracts else []
    lines = header(project.name) + [
        "[quality]", f"diff = {array(DIFF)}", *optional("modules", modules),
        f"build_directories = {array(project.build_directories)}",
        *optional("runtime_programs", dict.fromkeys(name for ui in project.frontends for name in ui.programs)),
        f"cache_env = {json.dumps(project.cache_env)}", "",
        "[quality.red]", 'selector_kind = "jvm_class"', f"argv = {array(project.red)}",
        f"reports = {json.dumps(('{module}/' if modules else '') + project.report)}", *java, *uses,
        f"failure_types = {array(FAILURE_TYPES)}", *optional("output", project.red_output),
        f"suite = {json.dumps(SUITE)}", f"assertion = {json.dumps(assertion)}", f"example = '{example}'", "",
        "[[quality.checks]]", f"name = {json.dumps(check)}", f"argv = {array(project.verify)}", *java, *uses,
        *(named or report_lines(tested, project.report)), "",
        *test_classes, *migrations,
        "[workspace]", f"files = {array(existing(project.root, (*project.build_files, *ROOT_FILES, *contracts)))}",
        f"prefixes = {array(project.prefixes or (bases if modules else ['src/']))}", "",
        *classification(project.root, [*extensions, *added], [base + "src/main" for base in roots], test_roots),
        *optional("production_sources", project.ui_sources)]
    counted = (f"{len(tests)} {' and '.join(rules.languages[extension] for extension in extensions)} test "
               f"file{'s' * (len(tests) > 1)} under src/test, such as {tests[0]}{note}")
    evidence = [project.summary, *(ui.summary for ui in project.frontends), counted, *project.evidence, *migration_notes, *([said] if said else []),
                *([f"Tests reference {', '.join(contracts)} as read-only workspace input"] if contracts else []),
                *project.closing_evidence]
    shape = f"a {project.tool} project"
    if project.frontends:
        shape += " with " + ", ".join(dict.fromkeys(ui.stack for ui in project.frontends))
    return {"shape": shape, "text": "\n".join(lines) + "\n", "evidence": evidence,
            "commands": [" ".join(project.verify)]}
