"""Operator-approved JVM inputs. Discover files only during setup and never run host launchers."""
from contextlib import contextmanager
from dataclasses import dataclass
import hashlib
import os
from pathlib import Path
import re
import shutil
import stat
import sys
import tempfile

from . import offline_profile
from ..kernel import Blocked, check_programs, json_sha, require
from ..technologies._jvm_workspace import OfflineBuild, isolation_problem, offline_builder


VARIABLE = "VERRUN_ISOLATED_TOOLS"
PREVIEW = "Offline tool files found. The isolated VM and dependencies will be checked before model calls."
HELP = (f"Isolated checks cannot probe host JDKs. Set {VARIABLE} to an offline tool directory "
        "outside the project with jdk-<major> and, if needed, the build tool and repository/. "
        "For supported builds, try verrun config sandbox. Or run one task in an interactive terminal.")


class UnsupportedBuild(Blocked):
    """The configured build cannot run under this backend even with a host JDK."""


@dataclass(frozen=True)
class Tools:
    root: Path
    versions: tuple
    build: OfflineBuild
    sources: dict | None = None
    approved: str | None = None

    def source(self, name):
        return self.sources[name] if self.sources is not None else self.root / name

    @property
    def builder(self):
        return self.build.launcher

    @property
    def launcher(self):
        return self.source(self.build.directory) / "bin" / self.builder

    def home(self, major):
        return self.source(f"jdk-{major}")

    def names(self):
        for major in self.versions:
            yield f"jdk-{major}"
        if self.builder:
            yield self.build.directory
            if not self.build.copies:
                yield "repository"
        for source, _ in self.build.copies:
            yield source

    def private_environment(self, home):
        """Give a build writable lock files without sharing state with the next command."""
        if not self.build.copies:
            return {}
        target = home / "build-cache"
        try:
            target.mkdir(mode=0o700)
            for source, relative in self.build.copies:
                shutil.copytree(self.root / source, target / relative)
        except OSError as error:
            raise Blocked("Cannot prepare a private offline build cache") from error
        return {self.build.home_variable: str(target)}


def _requirements(options):
    if problem := isolation_problem(options, sys.platform):
        raise UnsupportedBuild(problem)
    versions = tuple(options.get("java_versions", ()))
    require(all(type(v) is int and v > 0 for v in versions), "Invalid Java version")
    try:
        return versions, offline_builder(check_programs(options), options) if versions else None
    except ValueError as error:
        raise Blocked(str(error)) from error


def _layout(tools, project):
    if tools.sources is not None:
        require(tools.build.home_variables and set(tools.sources) == set(tools.names()), offline_profile.CHANGED)
        for name, path in tools.sources.items():
            if name == "repository":
                require(offline_profile.project_cache(project, path), offline_profile.INVALID)
            else:
                require(offline_profile.outside(path, project), offline_profile.INVALID)
    for major in tools.versions:
        home = tools.home(major)
        for name in ("release", "bin/java", "bin/javac"):
            path = home / name
            require(path.is_file() and path.resolve() == path and path.stat().st_nlink == 1 and
                    (name == "release" or os.access(path, os.X_OK)), f"Missing safe jdk-{major}/{name}. {HELP}")
        require(offline_profile.java_major(home) == major, f"Wrong Java version in jdk-{major}/release. {HELP}")
    if tools.builder:
        launcher = tools.launcher
        require(launcher.is_file() and launcher.resolve() == launcher and os.access(launcher, os.X_OK),
                f"Offline {tools.build.directory}/bin/{tools.builder} missing. {HELP}")
    packages = [source for source, _ in tools.build.copies]
    if tools.builder and not packages:
        packages.append("repository")
    for name in packages:
        folder = tools.source(name)
        require(folder.is_dir() and folder.resolve() == folder and any(folder.iterdir()),
                f"Offline {name}/ missing or empty. {HELP}")


def _validate(tools, project):
    _layout(tools, project)
    return _snapshot(tools)


def needs_local_builds(options, project=None):
    """A new private clone cannot inherit the source checkout's offline profile.

    An operator-selected tool directory or existing profile always goes through
    the isolated checks. A rejected or broken input never triggers a fallback.
    """
    if not options.get("java_versions") or VARIABLE in os.environ:
        return False
    return project is None or not os.path.lexists(offline_profile.location(project.resolve()))


def _explicit_tools(project, versions, builder):
    root = Path(os.environ[VARIABLE])
    require(offline_profile.outside(root, project), HELP)
    return Tools(root, versions, builder)


def preflight_private(project, options):
    """Check explicit inputs before planning without walking the offline dependency trees."""
    if VARIABLE not in os.environ or not options.get("java_versions"):
        return False
    try:
        project = project.resolve()
        _layout(_explicit_tools(project, *_requirements(options)), project)
    except Blocked as error:
        raise Blocked(f"No model call was started. Check {VARIABLE}. {error}") from error
    except (OSError, RuntimeError, ValueError) as error:
        raise Blocked(f"No model call was started. {HELP}") from error
    return True


def plan(project, options):
    """Preview and dispatch share the same checks. An explicit directory always takes precedence."""
    versions, builder = _requirements(options)
    if not versions:
        return None
    try:
        project = project.resolve()
        if VARIABLE in os.environ:
            tools = _explicit_tools(project, versions, builder)
        else:
            profile = offline_profile.load(project) if builder.home_variables else None
            require(profile, HELP)
            tools = Tools(offline_profile.location(project).parent, versions, builder, *profile)
        _validate(tools, project)
        return tools
    except (OSError, RuntimeError, ValueError) as error:
        raise Blocked(HELP) from error


def can_configure(options):
    """Show the optional setting only for a build with supported local inputs."""
    try:
        versions, builder = _requirements(options)
        return bool(versions and builder.home_variables)
    except Blocked:
        return False


def configure_profile(project, options, cache, *, confirm, out=print, remove=False):
    """One terminal decision. No host launchers, downloads, project writes or build permission."""
    if confirm is None:
        out("Use an interactive terminal to change the offline profile.")
        return 1
    project = project.resolve()
    try:
        profile = offline_profile.location(project)
        if remove:
            if not confirm("Forget this checkout's profile and keep all tool and dependency files? [y/N] "):
                return 1
            profile.unlink(missing_ok=True)
            out("Offline profile removed.")
            return 0
        require(VARIABLE not in os.environ, f"Unset {VARIABLE} before saving a local profile.")
        versions, builder = _requirements(options)
        require(versions and builder.home_variables, "This setup needs a supported build and explicit Java version.")
        sources = offline_profile.discover(project, versions, cache, builder)
        digest = _validate(Tools(profile.parent, versions, builder, sources), project)
        out("Offline files for " + ascii(str(project)))
        for name, source in sources.items():
            out(f"  {name}  {ascii(str(source))}")
        out("Project code can read every copied file. Check for private settings and credentials first.")
        out("Save only paths and a fingerprint outside the checkout. Enter leaves settings unchanged.")
        if not confirm(f"Trust these exact files for isolated {builder.directory} checks in this checkout? [y/N] "):
            return 1
        offline_profile.save(project, sources, digest)
        out("Saved. No build permission granted. Preview with verrun run-all --isolated --dry-run.")
        return 0
    except (OSError, RuntimeError, ValueError) as error:
        raise Blocked("Cannot inspect or save the local offline profile. Check paths and permissions.") from error


def _file(parent, source, target):
    """Read regular files only, fingerprinting the actual copy when staging."""
    with os.fdopen(os.open(source, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parent), "rb") as stream:
        info = os.fstat(stream.fileno())
        require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1, "Irregular or linked offline JVM input")
        executable = bool(info.st_mode & 0o111)
        if target is None:
            return executable, hashlib.file_digest(stream, "sha256").hexdigest()
        with open(target, "xb") as output:
            shutil.copyfileobj(stream, output, 1024 * 1024)
        os.chmod(target, 0o700 if executable else 0o600)
    with target.open("rb") as stream:
        return os.access(target, os.X_OK), hashlib.file_digest(stream, "sha256").hexdigest()


def _tree(source, relative, target, manifest, parent=None):
    """Open each level relative to its known parent, without following symlinks."""
    fd = os.open(source, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent)
    try:
        if target is not None:
            target.mkdir(mode=0o700, exist_ok=True)
        for name in sorted(os.listdir(fd)):
            dest = target / name if target is not None else None
            info = os.stat(name, dir_fd=fd, follow_symlinks=False)
            if stat.S_ISDIR(info.st_mode):
                _tree(name, relative / name, dest, manifest, fd)
                continue
            require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1, "Irregular or linked offline JVM input")
            if manifest is not None:
                manifest.append(((relative / name).as_posix(), *_file(fd, name, dest)))
    finally:
        os.close(fd)


def _snapshot(tools, private=None, cache=None):
    """Profile checks hash the same logical paths and bytes that the sandbox receives."""
    manifest = [] if private is not None or tools.sources is not None else None
    for name in tools.names():
        relative = Path("cache") if name == "repository" else Path("tools") / name
        target = None if private is None else (cache if name == "repository" else private / relative)
        _tree(tools.source(name), relative, target, manifest)
    digest = json_sha(manifest) if manifest is not None else None
    if tools.approved is not None:
        require(digest == tools.approved, offline_profile.CHANGED)
    return digest


@contextmanager
def integration_cache(project, options, cache, *, managed):
    """Give the combined check a fresh copy of the explicitly supplied offline repository."""
    if not managed or VARIABLE not in os.environ or not options.get("java_versions"):
        yield cache
        return
    tools = plan(project, options)
    if not tools or not tools.builder or tools.build.copies:
        yield cache
        return
    with tempfile.TemporaryDirectory(prefix="verrun-combined-") as folder:
        target = Path(folder).resolve() / "repository"
        try:
            _tree(tools.source("repository"), Path("repository"), target, [])
        except (OSError, RecursionError) as error:
            raise Blocked("Cannot stage the combined check's offline repository. " + HELP) from error
        yield target


def stage(tools, private, cache):
    """Expose only private copies to the sandbox."""
    copy = Tools(private / "tools", tools.versions, tools.build)
    try:
        copy.root.mkdir(mode=0o700)
        return copy, _snapshot(tools, private, cache)
    except (OSError, RecursionError) as error:
        raise Blocked(f"Cannot stage offline JVM tools. {HELP}") from error


def probe(executor, runner):
    """Verify the actual VM in an empty, isolated work directory before running any project command."""
    found = {}
    for major in executor.tools.versions:
        home = executor.tools.home(major)
        with executor.scratch("jdk-probe-") as scratch:
            for name in ("home", "tmp", "work"):
                (scratch / name).mkdir(mode=0o700)
            env = {"HOME": str(scratch / "home"), "TMPDIR": str(scratch / "tmp"), "JAVA_HOME": str(home)}
            result = executor.run(["java", "-version"], scratch / "work", runner=runner,
                                  label="jdk-version", env=env, timeout=25, progress=False)
        match = re.search(r'^(?:java|openjdk) version "(\d+)[."][^\r\n]*', result.stderr or result.stdout, re.M)
        require(not result.code and match and int(match[1]) == major,
                f"Could not verify isolated JDK {major}. Check the offline tools and sandbox.")
        found[major] = (home, match[0])
    return found
