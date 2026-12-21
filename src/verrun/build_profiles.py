"""Trusted build profiles. Technology proposals supply data only, never runtime hooks."""
from dataclasses import dataclass
import os
from pathlib import Path
import re
import shutil

BUILD_TOOLS = {"maven": "mvn"}
INSTALL = {"mvn": "install Maven"}


def fetcher(item):
    """Maven is named only for a check that starts Maven; any other build says "The build"."""
    program = (item.get("command") or [""])[0]
    return "Maven" if Path(str(program)).name in {"mvn", "mvnw"} else "The build"


def java_runtimes(cwd, required, configured=None):
    if not required:
        return {}
    from .providers import environment, metadata
    candidates = [Path(path).expanduser() / "bin/java" for path in (configured or {}).values()]
    env = environment()
    if home := env.get("JAVA_HOME"):
        candidates.append(Path(home) / "bin/java")
    if java := shutil.which("java"):
        candidates.append(Path(java))
    if Path("/usr/libexec/java_home").is_file():
        for version in required:
            result = metadata(["/usr/libexec/java_home", "-F", "-v", str(version)], cwd)
            if result.code == 0:
                candidates.append(Path(result.stdout.strip()) / "bin/java")
    for base in (Path.home() / ".sdkman/candidates/java", Path("/usr/lib/jvm")):
        candidates.extend(sorted(base.glob("*/bin/java")))
    found = {}
    for candidate in dict.fromkeys(candidates):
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
            path.write_text("<settings/>\n")
            env.update(MAVEN_ARGS=f"-s {path}", MAVEN_SKIP_RC="true")
            probe = execution.run([BUILD_TOOLS["maven"], "-version"], cwd, runner=runner, label="mvn-version",
                                  timeout=25, env=env, progress=False, quiescent=True)
            build_tool = next(iter(probe.stdout.splitlines()), None)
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
