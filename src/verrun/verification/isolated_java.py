"""Operator-provided JVM tools. No command discovery or execution in the host environment."""
from dataclasses import dataclass
import hashlib
import os
from pathlib import Path
import re
import shutil
import stat
import sys

from ..kernel import Blocked, check_programs, json_sha, require
from ..technologies._jvm_workspace import OfflineBuild, isolation_problem, offline_builder


VARIABLE = "VERRUN_ISOLATED_TOOLS"
PREVIEW = "Offline tool files found. The isolated VM and dependencies will be checked before model calls."
HELP = (f"Isolated checks cannot probe host JDKs. Set {VARIABLE} to an offline tool directory "
        "outside the project with jdk-<major> and, if needed, the build tool and repository/. "
        "Or run one task in an interactive terminal.")


class UnsupportedBuild(Blocked):
    """The configured build cannot run under this backend even with a host JDK."""


@dataclass(frozen=True)
class Tools:
    root: Path
    versions: tuple
    build: OfflineBuild

    @property
    def builder(self):
        return self.build.launcher

    @property
    def launcher(self):
        return self.root / self.build.directory / "bin" / self.builder

    def home(self, major):
        return self.root / f"jdk-{major}"

    def inputs(self):
        for major in self.versions:
            yield self.home(major)
        if self.builder:
            yield self.root / self.build.directory
            if not self.build.copies:
                yield self.root / "repository"
        for source, _ in self.build.copies:
            yield self.root / source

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


def plan(project, options):
    """The same filesystem-only check for queue preview and dispatch. No host PATH or project overrides."""
    if problem := isolation_problem(options, sys.platform):
        raise UnsupportedBuild(problem)
    versions = tuple(options.get("java_versions", ()))
    if not versions:
        return None
    root = Path(os.environ.get(VARIABLE, ""))
    try:
        require(root.is_absolute() and root.resolve(strict=True) == root and root.is_dir()
                and not root.is_relative_to(project.resolve()) and not project.resolve().is_relative_to(root),
                HELP)
        try:
            builder = offline_builder(check_programs(options), options)
        except ValueError as error:
            raise Blocked(str(error)) from error
        tools = Tools(root, versions, builder)
        for major in versions:
            require(type(major) is int and major > 0, "Invalid Java version")
            home = tools.home(major)
            for name in ("release", "bin/java", "bin/javac"):
                path = home / name
                require(path.is_file() and path.resolve() == path and path.stat().st_nlink == 1 and
                        (name == "release" or os.access(path, os.X_OK)), f"Missing safe jdk-{major}/{name}. {HELP}")
            with (home / "release").open("rb") as stream:
                version = re.search(rb'^JAVA_VERSION="(\d+)[."]', stream.read(65536), re.M)
            require(version and int(version[1]) == major, f"Wrong Java version in jdk-{major}/release. {HELP}")
        if tools.builder:
            launcher = tools.launcher
            require(launcher.is_file() and launcher.resolve() == launcher and os.access(launcher, os.X_OK),
                    f"Offline {builder.directory}/bin/{tools.builder} missing. {HELP}")
        packages = [source for source, _ in builder.copies]
        if tools.builder and not packages:
            packages.append("repository")
        for name in packages:
            folder = root / name
            require(folder.is_dir() and folder.resolve() == folder and any(folder.iterdir()),
                    f"Offline {name}/ missing or empty. {HELP}")
        for source in tools.inputs():
            _tree(source)
        return tools
    except (OSError, RuntimeError, ValueError) as error:
        raise Blocked(HELP) from error


def _copy_file(parent, source, target):
    """Copy regular files only. Never follow a link or let a special file block a copy."""
    with os.fdopen(os.open(source, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parent), "rb") as stream:
        info = os.fstat(stream.fileno())
        require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1, "Irregular or linked offline JVM input")
        with open(target, "xb") as output:
            shutil.copyfileobj(stream, output, 1024 * 1024)
        os.chmod(target, 0o700 if info.st_mode & 0o111 else 0o600)


def _tree(source, target=None, manifest=None, parent=None):
    """Inspect the same tree at preview and dispatch. Open each level relative to its known parent."""
    fd = os.open(source, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent)
    try:
        if target is not None:
            target.mkdir(mode=0o700, exist_ok=True)
        for name in sorted(os.listdir(fd)):
            dest = target / name if target is not None else None
            info = os.stat(name, dir_fd=fd, follow_symlinks=False)
            if stat.S_ISDIR(info.st_mode):
                _tree(name, dest, manifest, fd)
                continue
            require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1, "Irregular or linked offline JVM input")
            if dest is not None:
                _copy_file(fd, name, dest)
                with dest.open("rb") as stream:
                    digest = hashlib.file_digest(stream, "sha256").hexdigest()
                manifest.append((dest, os.access(dest, os.X_OK), digest))
    finally:
        os.close(fd)


def stage(tools, private, cache):
    """Snapshot an explicit tool set. Expose only its private copies to the sandbox."""
    copy = Tools(private / "tools", tools.versions, tools.build)
    manifest = []
    try:
        copy.root.mkdir(mode=0o700)
        for source in tools.inputs():
            target = cache if source.name == "repository" else copy.root / source.name
            _tree(source, target, manifest)
    except (OSError, RecursionError) as error:
        raise Blocked(f"Cannot stage offline JVM tools. {HELP}") from error
    return copy, json_sha([(name.relative_to(private).as_posix(), mode, digest)
                          for name, mode, digest in manifest])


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
