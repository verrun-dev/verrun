"""Trusted build profiles. Technology proposals supply data only, never runtime hooks."""
from dataclasses import dataclass
import os
from pathlib import Path
import re
import shutil
import stat


BUILD_TOOLS = {"maven": "mvn"}
INSTALL = {"mvn": "install Maven"}


def private_terminal_count(command, engine):
    """Only the bundled Python test runner uses a private terminal per parallel slot."""
    if Path(command[0]).name != "python3" or command[1:3] != ["-B", str(engine / "unittest_junit.py")]:
        return 0
    if "--jobs" not in command:
        return 1
    try:
        jobs = int(command[command.index("--jobs") + 1])
    except (IndexError, ValueError):
        return 0  # The runner reports a malformed job count.
    return min(jobs or os.cpu_count() or 1, 16)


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
    for candidate in candidates():
        if candidate in seen:
            continue
        seen.add(candidate)
        if not candidate.is_file():
            continue
        proc = metadata([str(candidate), "-version"], cwd)
        description = (proc.stderr or proc.stdout).splitlines()
        if proc.code == 0 and description and (match := re.search(r'version "(\d+)', description[0])):
            version = int(match.group(1))
            found.setdefault(version, (candidate.resolve().parent.parent, description[0]))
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
    r"\[Help \d+\] https?://cwiki\.apache\.org/confluence/display/MAVEN/MojoFailureException)|"
    r"\[ERROR\] (?:COMPILATION ERROR :|-> \[Help \d+\]|"
    r"Failed to execute goal \S+:(?:test-compile|testCompile) (?:\([^)]+\) )?on project \S+: "
    r"Compilation (?:failure|error):? ?)")


def has_test_syntax_error(record, tests):
    """All visible diagnostics must agree with a parser error in the supplied new test files."""
    if not record.get("command") or build_profile(record["command"]).summary_kind != "maven":
        return False
    found = False
    for line in record.get("build_said") or ():
        if MAVEN_ENVELOPE.fullmatch(line):
            continue
        error = MAVEN_LOCATION.fullmatch(line)
        if not error or error["path"] not in tests:
            return False
        text = tests[error["path"]]
        lines = text.splitlines()
        row, column = map(int, re.findall(r"\d+", error["place"]))
        if not 1 <= row <= len(lines) or not 1 <= column <= len(lines[row - 1]) + 1:
            return False
        why = error["why"]
        if why == "';' expected" and error["path"].endswith(".java"):
            source = lines[row - 1]
            # A line ending in ')' can continue on the next line. Require a closing brace in code.
            if any(token in text for token in ('"""', "/*", "\\u")) or "//" in source:
                return False
            if not source[:column - 1].rstrip().endswith(")") or source[column - 1:].strip() != "}":
                return False
        else:
            # Do not use delimiters inside comments or strings as corroboration.
            if error["path"].endswith(".kt"):
                text = re.sub(r"`[^`\r\n]+`", "identifier", text)
            if any(token in text for token in ('"""', "/*", "`", "\\u")):
                return False
            code = re.sub(r'//[^\n]*|"(?:[^"\\\n]|\\.)*"|\'(?:[^\'\\\n]|\\.)\'', "", text)
            if '"' in code or "'" in code:
                return False
            if not any(why in (f"Expecting '{end}'", f"'{end}' expected") and code.count(start) > code.count(end)
                       for start, end in ("()", "[]", "{}")):
                return False
        found = True
    return found


def maven_arguments(settings, repo=None):
    """Maven's launcher expands MAVEN_ARGS as shell words without preserving quotes."""
    from .core import Blocked
    for path in (settings, *([repo] if repo else [])):
        if (not Path(path).is_absolute() or ".." in Path(path).parts
                or not re.fullmatch(r"[A-Za-z0-9_./-]+", str(path))):
            raise Blocked("Maven settings and cache paths must be absolute and contain only letters, "
                          "digits, '/', '.', '_' or '-' without parent traversal; move the scratch or cache directory")
    return f"-s {settings}" + (f" -Dmaven.repo.local={repo}" if repo else "")


def isolated_profile_environment(env, cache, home, tmp):
    """Reconstruct only the profile arguments bound to this executor's private directories."""
    from .core import require
    if env.get("MAVEN_SKIP_RC") != "true":
        return {}
    result = {}
    repo = env.get("MAVEN_REPO_LOCAL")
    if repo is not None:
        path = Path(repo)
        require(path.is_relative_to(cache) and path.resolve() == path and path.is_dir(),
                "Invalid isolated dependency cache")
        result["MAVEN_REPO_LOCAL"] = str(path)
    args = maven_arguments(home.parent / "settings.xml", repo)
    require(env.get("MAVEN_ARGS") == args, "Invalid isolated Maven arguments")
    result.update(MAVEN_ARGS=args, MAVEN_SKIP_RC="true",
                  JAVA_TOOL_OPTIONS=f"-Duser.home={home} -Djava.io.tmpdir={tmp}")
    return result


def empty_maven_settings(path):
    """Create the private settings file without following or overwriting existing files."""
    from .core import Blocked
    try:
        try:
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        except FileExistsError:
            fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
            with os.fdopen(fd, "rb") as stream:
                info = os.fstat(stream.fileno())
                if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_uid != os.getuid()
                        or info.st_mode & 0o077 or stream.read(32) != b"<settings/>\n"):
                    raise Blocked("Unsafe Maven settings file; use a fresh private scratch directory")
            return
        with os.fdopen(fd, "wb") as stream:
            stream.write(b"<settings/>\n")
    except OSError as error:
        raise Blocked("Cannot create safe Maven settings; use a fresh private scratch directory") from error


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
        if (self.environment_error and result.code and not record.get("tests")
                and any(self.environment_error.search(COLOR.sub("", text)) for text in (result.stdout, result.stderr))):
            record["environment_failure"] = True
        if (self.summary_kind == "gradle" and result.code and not record.get("tests")
                and gradle_could_not_fetch(result.stdout, result.stderr)):
            record["environment_failure"] = True

    def hint(self, output):
        return build_hint(output) if self.settings else None

    def complete_diagnostics(self, result, summary):
        """A short error summary may have omitted compiler output on either stream."""
        streams = [COLOR.sub("", text) for text in (result.stdout, result.stderr)]
        return bool(summary) and self.syntax_diagnostics(streams) == summary

    def syntax_diagnostics(self, streams):
        """Keep only complete, bounded parser locations. Do not trust the clipped display summary."""
        if self.summary_kind != "maven":
            return []
        locations = {}
        for stream in streams:
            for raw in stream.splitlines():
                line = " ".join(raw.split())
                if not line or line.startswith(("[INFO] ", "[WARNING] ", "Picked up JAVA_TOOL_OPTIONS:",
                                                "OpenJDK 64-Bit Server VM warning: Sharing is only supported")):
                    continue
                if MAVEN_ENVELOPE.fullmatch(line):
                    continue
                if len(line) > 600 or not MAVEN_LOCATION.fullmatch(line):
                    return []
                locations[line] = None
                if len(locations) > 8:
                    return []
        return list(locations)

    def summary(self, streams, limit):
        def lines(text):
            return [" ".join(line.split()) for line in text.split("\n") if line.strip()]

        if self.summary_kind == "maven":
            return [line for text in streams for line in lines(text) if line.startswith("[ERROR] ")][:limit]
        if self.summary_kind == "gradle":
            block = next((match[1] for text in streams if (match := GRADLE_BLOCK.search(text))), "")
            return lines(block)[:limit]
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


def describe_repository_coverage(names, read, coverage):
    from .technologies import _gradle, _pom
    try:
        _pom.describe_coverage(names, read, coverage)
        _gradle.describe_coverage(names, read, coverage, descriptor=_pom.descriptor, module_tests=_pom.module_tests)
    except ValueError as error:
        coverage.problem = coverage.problem or str(error)
    return coverage
