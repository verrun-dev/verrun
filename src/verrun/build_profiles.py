"""Trusted build profiles. Technology proposals supply data only, never runtime hooks."""
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
import os
from pathlib import Path
import re
import shutil
import stat
import warnings
import sys


from .kernel import BUILD_TOOLS
from .verification.isolated_profiles import (empty_maven_settings, isolated_profile_environment, maven_arguments,
                                             private_terminal_count)

INSTALL = {"mvn": "install Maven"}


def fetcher(item):
    """Maven is named only for a check that starts Maven; any other build says "The build"."""
    program = (item.get("command") or [""])[0]
    return "Maven" if Path(str(program)).name in {"mvn", "mvnw"} else "The build"


def gradle_javas(cwd):
    """Find Java in Gradle's user-level toolchains, including macOS bundles."""
    base = Path.home() / ".gradle/jdks"
    project = Path(cwd).resolve()
    excluded = project / ".gradle"

    def allowed(path):
        try:
            location = path.resolve()
        except (OSError, RuntimeError):
            return False
        return not location.is_relative_to(excluded) and (
            project == Path.home().resolve() or not location.is_relative_to(project))

    def directories(path):
        try:
            return sorted(child for child in path.iterdir() if allowed(child) and child.is_dir())
        except OSError:
            return []

    if not allowed(base):
        return
    for distribution in directories(base):
        for home in (distribution, *directories(distribution)):
            for java in (home / "bin/java", home / "Contents/Home/bin/java"):
                if allowed(java) and java.is_file():
                    yield java


_JAVA_VERSIONS = ContextVar("precheck_java_versions", default=None)


@contextmanager
def precheck_java_versions():
    """Share successful version probes only between the two checks of a single baseline restore."""
    token = _JAVA_VERSIONS.set({})
    try:
        yield
    finally:
        _JAVA_VERSIONS.reset(token)


def _jdk_stat(path):
    info = path.stat()
    return path, info.st_dev, info.st_ino, info.st_mode, info.st_size, info.st_mtime_ns, info.st_ctime_ns


def _jdk_stamp(candidate, cwd, environment):
    """Only direct modular JDKs qualify. Discovery and OS launchers always run again."""
    try:
        java = candidate.resolve(strict=True)
        home = java.parent.parent
        if java != home / "bin/java" or not candidate.is_absolute():
            return None
        suffix = ".dylib" if sys.platform == "darwin" else ".so"
        lib = home / "lib"
        launcher = lib / ("libjli" + suffix)
        if not launcher.exists():
            launcher = lib / "jli" / launcher.name
        files = (home, java, home / "release", lib / "modules", launcher,
                 lib / ("libjava" + suffix), lib / "server" / ("libjvm" + suffix))
        fingerprints = tuple(_jdk_stat(path) for path in files)
        # A shell wrapper might select another installation even while its bytes are unchanged.
        with java.open("rb") as stream:
            if stream.read(4) not in (b"\x7fELF", b"\xcf\xfa\xed\xfe", b"\xca\xfe\xba\xbe"):
                return None
        return candidate, cwd, tuple(sorted(environment().items())), fingerprints
    except (OSError, RuntimeError):
        return None


def java_runtimes(cwd, required, configured=None):
    if not required:
        return {}
    from .providers import environment, metadata
    found = {}

    def candidates():
        yield from (Path(path).expanduser() / "bin/java" for path in (configured or {}).values())
        if home := environment().get("JAVA_HOME"):
            yield Path(home) / "bin/java"
        if java := shutil.which("java"):
            yield Path(java)
        if Path("/usr/libexec/java_home").is_file():
            for version in required:
                if version not in found:
                    result = metadata(["/usr/libexec/java_home", "-F", "-v", str(version)], cwd)
                    if result.code == 0 and result.stdout.strip():
                        yield Path(result.stdout.strip()) / "bin/java"
        for base in (Path.home() / ".sdkman/candidates/java", Path("/usr/lib/jvm")):
            yield from sorted(base.glob("*/bin/java"))
        yield from gradle_javas(cwd)

    seen = set()
    memo = _JAVA_VERSIONS.get()
    for candidate in candidates():
        if candidate in seen:
            continue
        seen.add(candidate)
        if not candidate.is_file():
            continue
        stamp = _jdk_stamp(candidate, cwd, environment) if memo is not None else None
        if stamp and stamp in memo:
            version, description = memo[stamp]
        else:
            proc = metadata([str(candidate), "-version"], cwd)
            lines = (proc.stderr or proc.stdout).splitlines()
            if proc.code or not lines or not (match := re.search(r'version "(\d+)', lines[0])):
                continue
            version, description = int(match.group(1)), lines[0]
            if stamp and stamp == _jdk_stamp(candidate, cwd, environment):
                memo[stamp] = (version, description)
        found.setdefault(version, (candidate.resolve().parent.parent, description))
        if all(version in found for version in required):
            break
    return found


def build_hint(output):
    """The first line of Maven's output that says why a dependency could not be used, if there is one."""
    return next((line.strip() for line in output.splitlines()
                 if "is invalid" in line or "Could not" in line), None)


# A failed Maven command could not fetch an artifact when Maven says so itself, at the start of a line it wrote:
# the help link names a resolution error as the reason the build stopped, or a goal failed on artifacts that
# could not be resolved, found or transferred. What a test or the application prints is never read for this:
# "Could not resolve placeholder" and an UnknownHostException in a test are failures for a writer, not for the owner.
MAVEN_RESOLUTION = re.compile(
    r"^\[ERROR\] \[Help \d+\] \S*/(Dependency|Plugin|PluginVersion)ResolutionException\s*$"
    r"|^\[ERROR\] \[Help \d+\] \S*/UnresolvableModelException\s*$"
    r"|^\[ERROR\] Failed to execute goal \S.*(artifacts? could not be resolved|Could not (find|transfer) artifact )",
    re.M)
COLOR = re.compile(r"\x1b\[[0-9;]*m")  # a project can tell Maven to colour its lines also when no terminal reads them


def maven_could_not_fetch(stdout, stderr):
    return bool(MAVEN_RESOLUTION.search(COLOR.sub("", stdout + "\n" + stderr)))


# Gradle says what stopped the build in blocks of its own, each from a line "* What went wrong:" to the next line
# that starts with "* ". Output of a test is never in one. A block is a failed download when Gradle could not
# resolve something because a request for it failed. A dependency that is not in a repository that answers has no
# failed request, only "Could not find". A plugin that cannot be fetched reads word for word like a plugin that does
# not exist ("was not found in any of the following sources"), so that stays a failure. So does a request that was
# refused, such as 401 or 403: some repositories answer so for what they do not have.
GRADLE_BLOCK = re.compile(r"^\* What went wrong:\n(.*?)(?=^\* |\Z)", re.M | re.S)
GRADLE_UNRESOLVED = re.compile(r"^(?:\s*> )?Could not resolve \S", re.M)
GRADLE_REQUEST = re.compile(r"^\s+> Could not (?:GET|HEAD) '[^'\n]*'\.(?! Received status code 4(?!08|29))", re.M)
# The wrapper fetches Gradle itself before any build starts: the JVM reports an exception thrown by its download.
GRADLE_WRAPPER = re.compile(r"^Exception in thread \"main\" \S.*\n(?:[ \t]+at .*\n)*?[ \t]+at org\.gradle\.wrapper\.Download\.", re.M)


def gradle_could_not_fetch(stdout, stderr):
    for text in (COLOR.sub("", stream).replace("\r\n", "\n") for stream in (stdout, stderr)):
        if GRADLE_WRAPPER.search(text) or any(GRADLE_UNRESOLVED.search(block) and GRADLE_REQUEST.search(block)
                                              for block in GRADLE_BLOCK.findall(text)):
            return True
    return False


# Saved compiler output is untrusted. Recognise only missing punctuation corroborated by
# the new test source. A type error, an unresolved name or a test path alone proves nothing.
MAVEN_LOCATION = re.compile(
    r"\[ERROR\] (?:file://)?(?:/[^:]+/candidate/)?(?P<path>[^:]+\.(?:java|kt)):"
    r" ?(?P<place>\[\d+, ?\d+\]|\(\d+, ?\d+\)|\d+:\d+)(?: Syntax error:)? (?P<why>.+?)\.?")
MAVEN_ENVELOPE = re.compile(
    r"\[ERROR\]|\[ERROR\] (?:\d+ errors?|"
    r"To see the full stack trace of the errors, re-run Maven with the -e switch\.|"
    r"Re-run Maven using the -X switch to enable full debug logging\.|"
    r"For more information about the errors and possible solutions, please read the following articles:|"
    r"\[Help \d+\] https?://cwiki\.apache\.org/confluence/display/MAVEN/(?:MojoFailureException|CompilationFailureException))|"
    r"\[ERROR\] (?:COMPILATION ERROR :|-> \[Help \d+\]|"
    r"Failed to execute goal \S+:(?:test-compile|testCompile) (?:\([^)]+\) )?on project \S+: "
    r"Compilation (?:failure|error):? ?)")


def has_test_syntax_error(record, tests):
    """All visible diagnostics must agree with a parser error in the supplied new test files."""
    if not record.get("command") or build_profile(record["command"]).summary_kind != "maven":
        return False
    from .technologies._jvm_diagnostics import matches_test_source
    return matches_test_source(record.get("build_said") or (), tests, envelope=MAVEN_ENVELOPE, location=MAVEN_LOCATION)


def _python(path, text, row, why):
    """Independent local syntax check without execution or import resolution."""
    from .technologies._compiler_diagnostics import Diagnostic
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            compile(text, path, "exec", dont_inherit=True)
    except SyntaxError as error:
        if row == error.lineno and type(error).__name__ == why and (error.offset or 0) > 0:
            return Diagnostic(path, row, error.offset, why)
    except (ValueError, OverflowError, MemoryError, RecursionError):
        pass
    return None


def local_compiler_error(record, tests):
    """A technology parses the diagnostic. A compiler check stays in the trusted profile."""
    from .technologies._compiler_diagnostics import local_error
    profile = build_profile(record["command"]).summary_kind
    error = local_error(record, tests, profile=profile, maven_location=MAVEN_LOCATION)
    if error and error.path.endswith(".py"):
        return _python(error.path, tests[error.path], error.row, error.message)
    return error


def type_errors(record, path, text):
    """A developer objection also needs complete compiler evidence for the test file."""
    from .technologies import _compiler_diagnostics
    command = record.get("command")
    return bool(command) and _compiler_diagnostics.type_errors(
        record, path, text, profile=build_profile(command).summary_kind, maven_location=MAVEN_LOCATION)


def _file_identity(path):
    try:
        resolved = Path(path).resolve(strict=True)
        info = resolved.stat()
        if not stat.S_ISREG(info.st_mode) or not os.access(resolved, os.X_OK):
            return None
        return (str(resolved), info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns)
    except (OSError, RuntimeError):
        return None


def _maven_cache_key(execution, cwd, env):
    from .build_execution import LocalExecution
    if type(execution) is not LocalExecution:
        return None
    search = env.get("PATH", os.defpath)
    if any(not Path(part).is_absolute() for part in search.split(os.pathsep)):
        return None
    mvn = shutil.which("mvn", path=search)
    home = env.get("JAVA_HOME")
    java = str(Path(home) / "bin/java") if home and Path(home).is_absolute() else None
    if not mvn or not java or not (launcher := _file_identity(mvn)) or not (jdk := _file_identity(java)):
        return None
    # Maven can also read project JVM and command configuration.
    project = Path(cwd).resolve()
    config = []
    for parent in (project, *project.parents):
        for name in ("maven.config", "jvm.config", "extensions.xml"):
            path = parent / ".mvn" / name
            try:
                info = path.stat() if path.is_file() else None
                config.append((str(path), (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns,
                                           info.st_ctime_ns) if info else None))
            except OSError:
                return None
    return (str(project), launcher, jdk, home, search, env.get("MAVEN_OPTS"), tuple(config))


@dataclass(frozen=True)
class BuildProfile:
    summary_kind: str = "tail"
    settings: bool = False
    virtual_home: bool = False
    environment_error: re.Pattern | None = None

    def configure(self, env, runtime, home, scratch, cwd, execution, runner):
        version = build_tool = None
        if runtime:
            runtime_home, version = runtime
            env["JAVA_HOME"] = str(runtime_home)
            env["PATH"] = str(runtime_home / "bin") + os.pathsep + env.get("PATH", os.defpath)
        if runtime or self.virtual_home:
            env["JAVA_TOOL_OPTIONS"] = f"-Duser.home={home} -Djava.io.tmpdir={scratch}"
        if self.settings:
            # Never read local repository credentials. The version probe uses the same executor.
            path = home.parent / "settings.xml"
            args = maven_arguments(path, env.get("MAVEN_REPO_LOCAL"))
            empty_maven_settings(path)
            env.update(MAVEN_ARGS=args, MAVEN_SKIP_RC="true")
            key = _maven_cache_key(execution, cwd, env)
            if key is not None and key in execution.tool_versions:
                build_tool = execution.tool_versions[key]
            else:
                probe = execution.run([BUILD_TOOLS["maven"], "-version"], cwd, runner=runner, label="mvn-version",
                                      timeout=25, env=env, progress=False, quiescent=True)
                build_tool = next(iter(probe.stdout.splitlines()), None)
                if (key is not None and probe.code == 0 and build_tool
                        and key == _maven_cache_key(execution, cwd, env)):
                    execution.tool_versions[key] = build_tool
        return {"jdk": version, "maven": build_tool, "maven_settings": "empty user settings" if self.settings else None}

    def before_reports(self, record, result):
        if self.settings and result.code and maven_could_not_fetch(result.stdout, result.stderr):
            record["environment_failure"] = True

    def after_reports(self, record, result):
        if (self.summary_kind == "maven" and record.get("gate") == "MAVEN-RED"
                and result.code == 1 and record.get("tests") == 0 and not record.get("environment_failure")):
            from .technologies._jvm_diagnostics import empty_project
            streams = (COLOR.sub("", text) for text in (result.stdout, result.stderr))
            if project := empty_project(streams, envelope=MAVEN_ENVELOPE):
                record["empty_project"] = project
        if (self.environment_error and result.code and not record.get("tests")
                and any(self.environment_error.search(COLOR.sub("", text)) for text in (result.stdout, result.stderr))):
            record["environment_failure"] = True
        if (self.summary_kind == "gradle" and result.code and not record.get("tests")
                and gradle_could_not_fetch(result.stdout, result.stderr)):
            record["environment_failure"] = True

    def hint(self, output):
        return build_hint(output) if self.settings else None

    def red_diagnostic(self, streams, files):
        if self.summary_kind not in ("maven", "gradle"):
            return None
        from .technologies._jvm_diagnostics import red_diagnostic
        return red_diagnostic(streams, files, location=MAVEN_LOCATION, gradle=self.summary_kind == "gradle")

    def complete_diagnostics(self, result, summary):
        """A short error summary may have omitted compiler output on either stream."""
        streams = [COLOR.sub("", text) for text in (result.stdout, result.stderr)]
        return bool(summary) and self.syntax_diagnostics(streams) == summary

    def production_compile_failure(self, streams, root, changed):
        if self.summary_kind == "gradle" and changed:
            from .technologies._jvm_diagnostics import gradle_compile_failure
            return gradle_compile_failure(streams, root, changed)
        if self.summary_kind != "maven" or not changed:
            return False
        from .technologies._jvm_diagnostics import production_compile_failure
        return production_compile_failure(streams, root, changed, envelope=MAVEN_ENVELOPE)

    def syntax_diagnostics(self, streams):
        """Keep only complete, bounded parser locations. Do not trust the clipped display summary."""
        if self.summary_kind == "gradle":
            from .technologies._jvm_diagnostics import gradle_test_diagnostics
            return gradle_test_diagnostics(streams)
        if self.summary_kind != "maven":
            from .technologies._compiler_diagnostics import other_diagnostics
            return other_diagnostics(streams)
        from .technologies._jvm_diagnostics import syntax_diagnostics
        return syntax_diagnostics(streams, envelope=MAVEN_ENVELOPE, location=MAVEN_LOCATION)

    def summary(self, streams, limit):
        def lines(text):
            return [" ".join(line.split()) for line in text.split("\n") if line.strip()]

        if self.summary_kind == "maven":
            return [line for text in streams for line in lines(text) if line.startswith("[ERROR] ")][:limit]
        if self.summary_kind == "gradle":
            block = next((match[1] for text in streams if (match := GRADLE_BLOCK.search(text))), "")
            from .technologies._jvm_diagnostics import gradle_locations
            return (gradle_locations(streams[1].partition("FAILURE:")[0]) + lines(block))[:limit]
        return (lines(streams[1]) or lines(streams[0]))[-limit:]


# An inaccessible package feed or incompatible SDK cannot be repaired by rewriting a test.
DOTNET = BuildProfile(environment_error=re.compile(r"(?:^|:)[ \t]*error (?:NU1301|NETSDK1045):", re.M))
PROFILES = {"dotnet": DOTNET, "dotnet.exe": DOTNET,
            "mvn": BuildProfile("maven"), "mvnw": BuildProfile("maven"),
            "gradle": BuildProfile("gradle"), "gradlew": BuildProfile("gradle")}


def build_profile(argv, uses=()):
    if "maven" in uses:
        return BuildProfile("maven", settings=True, virtual_home=True)
    return PROFILES.get(Path(argv[0]).name, BuildProfile(virtual_home="gradle" in uses))


def red_dependencies(root, names, options, module):
    """Resolve only the approved source inventory, never an inferred project name from a build log."""
    from .technologies._pom import reactor, reactor_edges, validate_graph
    from .proposal_runtime import build_metadata_reader
    from .technologies._jvm_workspace import standard_selector, strict_dependencies

    modules = options.get("modules", ())
    if module not in modules or len(modules) < 2 or not standard_selector(options):
        return {}
    try:
        poms = reactor(root, names, build_metadata_reader(root, names))
        if not set(modules) <= poms.keys():
            return {}
        graph = reactor_edges(poms, modules)
        validate_graph(graph)
    except (OSError, ValueError):
        return {}

    return strict_dependencies(poms, graph, module)


def red_setup_problem(root, names, options, record):
    project = record.pop("empty_project", None)
    command = record.get("command", ())
    if not project or "-pl" not in command or len(command) <= command.index("-pl") + 1:
        return None
    module = command[command.index("-pl") + 1]
    if project in red_dependencies(root, names, options, module):
        return (f"RED could not reach the selected module. The test filter left dependency {project} "
                "without tests and its build requires tests. Review [quality.red] with verrun init --review-checks.")
    return None


def describe_repository_coverage(names, read, coverage):
    from .technologies import _gradle, _pom
    try:
        _pom.describe_coverage(names, read, coverage)
        _gradle.describe_coverage(names, read, coverage, descriptor=_pom.descriptor, module_tests=_pom.module_tests)
    except ValueError as error:
        coverage.problem = coverage.problem or str(error)
    return coverage
