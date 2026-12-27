"""The permission to run project commands, and where they run.

A BuildPermit is the owner's consent for one command, held in memory: which repository, task and build setup
it covers, and which kinds of process it allows. It is never read from disk, so a new process starts without
one. A check that holds a permit is refused when the build setup it runs with is not the one the permit names.

A BuildExecution starts the processes and says how isolated they are. LocalExecution runs them as ordinary
processes of the owner, as Verrun always has, in scratch folders under a configurable root. Another executor,
such as one that runs inside enforced OS isolation, can resolve paths and runtime identity in its own
environment behind the same contract.
"""
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass, field
import os
from pathlib import Path
import re
import sys
import tempfile

from .kernel import ENGINE, ENGINE_FILES, Blocked, check_programs, json_sha, require

# The kinds of process a check starts. A permit names the ones it allows.
OPERATIONS = frozenset({"red", "check", "diff", "baseline", "derive", "prepare", "probe"})
MODES = frozenset({"local", "isolated"})


def setup_digest(cfg):
    """The build setup a permit is bound to: the [quality] settings the checks run with."""
    return json_sha(cfg.get("quality", {}))


@dataclass(frozen=True)
class BuildPermit:
    """The owner's yes to run project commands for one command, in memory only."""
    root: Path
    task_id: str
    setup_digest: str
    run_id: str
    execution_mode: str = "local"
    allowed_operations: frozenset = field(default=OPERATIONS)

    def __post_init__(self):
        require(isinstance(self.root, (Path, str)) and bool(self.root), "A build permit names its repository")
        require(isinstance(self.task_id, str) and self.task_id.strip(), "A build permit names its task")
        object.__setattr__(self, "root", Path(self.root).resolve())
        object.__setattr__(self, "allowed_operations", frozenset(self.allowed_operations))
        require(isinstance(self.setup_digest, str) and self.setup_digest, "A build permit names its build setup")
        require(isinstance(self.run_id, str) and self.run_id, "A build permit names the run it belongs to")
        require(self.execution_mode in MODES, f"Unknown build execution mode: {self.execution_mode}")
        require(self.allowed_operations and self.allowed_operations <= OPERATIONS,
                "A build permit allows only known operations")

    def validate(self, *, setup=None, operation=None, root=None, task_id=None, mode=None):
        """Refuse, before a process starts, anything this permit does not cover."""
        require(all(value is not None for value in (setup, operation, root, task_id, mode)),
                "Build permission requires repository, task, build setup, operation and execution mode")
        if setup != self.setup_digest:
            raise Blocked("The build setup changed after the permission to run checks was given; ask again")
        if operation not in self.allowed_operations:
            raise Blocked(f"The permission to run checks does not cover {operation}")
        if not isinstance(root, (Path, str)) or not root or Path(root).resolve() != self.root:
            raise Blocked("The permission to run checks was given for another repository")
        if task_id != self.task_id:
            raise Blocked("The permission to run checks was given for another task")
        if mode != self.execution_mode:
            raise Blocked(f"The permission to run checks was given for {self.execution_mode} execution")
        return True


class BuildExecution:
    """Where checks run. Subclasses start the process and say how isolated it is."""
    mode = "local"
    isolated = False

    def __init__(self, scratch_root=None):
        self.scratch_root = Path(tempfile.gettempdir() if scratch_root is None else scratch_root)

    @contextmanager
    def scratch(self, prefix):
        """A private folder for one process: its home and temporary files, removed afterwards."""
        self.scratch_root.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(prefix=prefix, dir=self.scratch_root) as temporary:
            yield Path(temporary)

    def run(self, argv, cwd, *, runner, **options):
        raise NotImplementedError

    def runtime_identity(self, quality, cwd):
        raise NotImplementedError


class LocalExecution(BuildExecution):
    """Ordinary processes of the owner on this machine. Not a sandbox."""
    mode = "local"
    isolated = False

    def __init__(self, scratch_root=None):
        super().__init__(scratch_root)
        self.tool_versions = {}

    def run(self, argv, cwd, *, runner, **options):
        return runner(argv, cwd, **options)

    def runtime_identity(self, quality, cwd):
        return quality.local_runtime_identity(cwd)


_BACKENDS = {"darwin": "/usr/bin/sandbox-exec", "linux": "/usr/bin/bwrap"}
_COMMANDS = ("/usr/bin", "/bin")
_APPLE_COMMANDS = ("/opt/homebrew/bin", "/Library/Developer/CommandLineTools/usr/bin")
_APPLE_LIBRARIES = ("/System/Library", "/usr/lib", "/usr/share", "/opt/homebrew/Cellar",
                    "/opt/homebrew/lib", "/opt/homebrew/opt", "/Library/Developer/CommandLineTools/usr",
                    "/Library/Developer/CommandLineTools/Library")
_LINUX_LIBRARIES = ("/lib", "/lib64", "/usr/lib", "/usr/lib64", "/usr/share", "/etc/ld.so.cache")


@contextmanager
def _mac_terminals(command):
    """Open private terminals for the bundled runner before entering the sandbox."""
    from .verification.isolated_profiles import private_terminal_count
    with ExitStack() as stack:
        terminals = []
        for _ in range(private_terminal_count(command, ENGINE)):
            try:
                pair = os.openpty()
            except OSError as error:
                raise Blocked(f"Cannot allocate a private terminal for isolated tests: {error}") from error
            for fd in pair:
                stack.callback(os.close, fd)
            terminals.append(pair)
        yield terminals


def _mac_command(program, roots, readonly, terminals=(), tools=None):
    # User-controlled paths are sandbox parameters, never fragments of profile code.
    args = [program]
    profile = ['(version 1)', '(deny default)', '(import "dyld-support.sb")',
               # A check may have to reap its own process group after its leader has exited.
               '(allow process-fork)', '(allow signal (target same-sandbox))',
               # Python uses hw.ncpu for --jobs 0. /bin/sh consults this one system symlink.
               '(allow sysctl-read (sysctl-name "hw.ncpu"))',
               '(allow file-read-metadata (literal "/private/var/select/sh"))',
               # Let subprocess list its own descriptors for close_fds, never open arbitrary entries.
               '(allow file-read* (literal "/dev/fd"))',
               # Nested Git clients that clear GIT_* must still see no host system configuration.
               '(deny file-read* file-test-existence (with errno ENOENT)'
               ' (literal "/etc/gitconfig") (literal "/private/etc/gitconfig")'
               ' (literal "/etc/gitattributes") (literal "/private/etc/gitattributes"))',
               '(allow file-read* (literal "/dev/null") (literal "/dev/zero")'
               ' (literal "/dev/random") (literal "/dev/urandom") (literal "/private/etc/localtime"))',
               '(allow file-write-data (literal "/dev/null"))',
               '(allow file-read-metadata (literal "/") (literal "/dev") (literal "/private"))']
    if tools is not None:
        args += ["-D", f"TOOLS={tools}"]
        # HotSpot needs the page size to reserve its code cache.
        profile.append('(allow sysctl-read (sysctl-name "hw.pagesize_compat") (sysctl-name "hw.memsize") '
                       '(sysctl-name "hw.activecpu") (sysctl-name "hw.logicalcpu"))')
        profile.append('(allow file-read* process-exec (subpath (param "TOOLS")))')
        profile.append('(allow file-read-metadata (path-ancestors (param "TOOLS")))')
    for index, (_, slave) in enumerate(terminals):
        # Only a terminal allocated for this check. Never grant access to /dev/tty or other sessions.
        args += ["-D", f"TTY{index}={os.ttyname(slave)}"]
        profile.append(f'(allow file-ioctl (literal (param "TTY{index}")))')
        profile.append(f'(allow file-read* file-write-data (literal "/dev/fd/{slave}"))')
    for path in _COMMANDS + _APPLE_COMMANDS + _APPLE_LIBRARIES:
        profile.append(f'(allow file-read* process-exec (subpath "{path}"))')
        profile.append(f'(allow file-read-metadata (path-ancestors "{path}"))')
    for name, path in roots.items():
        args += ["-D", f"{name}={path}"]
        profile.append(f'(allow file-read* file-write* process-exec (subpath (param "{name}")))')
        profile.append(f'(allow file-read-metadata (path-ancestors (param "{name}")))')
    for index, path in enumerate(readonly):
        args += ["-D", f"INPUT{index}={path}"]
        kind = "subpath" if tools and path.is_dir() else "literal"
        profile.append(f'(allow file-read* ({kind} (param "INPUT{index}")))')
        profile.append(f'(allow file-read-metadata (path-ancestors (param "INPUT{index}")))')
    return [*args, "-p", "\n".join(profile)]


def _linux_command(program, roots, readonly, tools=None):
    # Bubblewrap starts with an empty tmpfs. Only these mounts exist in the new namespaces.
    args = [program, "--unshare-all", "--die-with-parent", "--new-session", "--cap-drop", "ALL",
            "--proc", "/proc", "--dev", "/dev"]
    for path in _COMMANDS + _LINUX_LIBRARIES:
        if Path(path).exists():
            args += ["--ro-bind", path, path]
    if tools is not None:
        args += ["--ro-bind", str(tools), str(tools)]
    for path in readonly:
        args += ["--ro-bind", str(path), str(path)]
    for path in roots.values():
        args += ["--bind", str(path), str(path)]
    return [*args, "--remount-ro", "/dev", "--remount-ro", "/proc", "--remount-ro", "/",
            "--chdir", str(roots["WORK"]), "--"]


class IsolatedExecution(BuildExecution):
    """Offline, including preparation. One private dependency cache per invocation."""

    isolated = True
    mode = "isolated"
    tools = None  # Only an explicitly provisioned executor has private launchers.

    @staticmethod
    def available():
        name = _BACKENDS.get(sys.platform)
        if not name:
            return False
        binary = Path(name)
        try:
            info = binary.stat()
            return (binary.is_file() and not binary.is_symlink() and os.access(binary, os.X_OK)
                    and info.st_uid == 0 and not info.st_mode & 0o022)
        except OSError:
            return False

    def __init__(self, scratch_root=None):
        require(self.available(), "No supported OS sandbox is available for isolated checks")
        self.system = sys.platform
        self.program = _BACKENDS[self.system]
        self.commands = (_APPLE_COMMANDS if self.system == "darwin" else ()) + _COMMANDS
        self._private = tempfile.TemporaryDirectory(prefix="verrun-isolated-", dir=scratch_root)
        super().__init__(Path(self._private.name).resolve())
        self.cache = self.scratch_root / "cache"
        self.cache.mkdir(mode=0o700)
        self.javas = {}
        self.java_checked = False

    def provision(self, plan):
        from .verification.isolated_java import stage
        self.tools, self.tools_digest = stage(plan, self.scratch_root, self.cache)

    def java_runtimes(self, runner):
        from .verification.isolated_java import probe
        require(self.tools is not None, "Isolated checks cannot probe host JDKs")
        if not self.javas:
            self.javas = probe(self, runner)
        return self.javas

    def cleanup(self):
        self._private.cleanup()

    def _program(self, name, cwd, java=None):
        if self.tools:
            if name in {"java", "javac"}:
                return str((java or self.tools.home(self.tools.versions[0])) / "bin" / name)
            if name == self.tools.builder:
                return str(self.tools.launcher)
        if "/" in name:
            candidate = (cwd / name).resolve()
            if not Path(name).is_absolute() and candidate.is_relative_to(cwd):
                if candidate.is_file() and os.access(candidate, os.X_OK):
                    return str(candidate)
            raise Blocked(f"Isolated check requires an executable in the workspace: {name}")
        for directory in self.commands:
            path = Path(directory) / name
            if not path.is_file() or not os.access(path, os.X_OK):
                continue
            locations = self.commands + (_APPLE_LIBRARIES if self.system == "darwin" else ())
            if any(path.resolve().is_relative_to(root) for root in locations):
                return str(path)
        raise Blocked(f"No {name} in the isolated command path")

    def runtime_identity(self, quality, cwd):
        # Do not run even a version probe on the host.
        programs = {"isolated": [self.program, Path(self.program).stat().st_mtime_ns]}
        for name in check_programs(quality.cfg["quality"]):
            path = self._program(name, Path(cwd).resolve())
            if self.tools and Path(path).is_relative_to(self.tools.root):
                # Both the private path and mtime change on every invocation. The digest binds the bytes.
                programs[name] = [Path(path).relative_to(self.tools.root).as_posix(), 1]
            else:
                programs[name] = [path, Path(path).stat().st_mtime_ns]
        if self.tools:
            programs["offline-tools"] = [self.tools_digest, 1]
            return [programs, {major: [f"jdk-{major}", version, 1]
                               for major, (_, version) in quality.runtimes(cwd, self.tools.versions).items()}]
        return [programs, {}]

    def _environment(self, env, work):
        require(env and "HOME" in env and "TMPDIR" in env, "Missing private command environment")
        home, tmp = Path(env["HOME"]), Path(env["TMPDIR"])
        scratch = home.parent
        require(scratch.parent == self.scratch_root and scratch != self.cache
                and home == scratch / "home" and tmp == scratch / "tmp"
                and all(path.is_dir() and path.resolve() == path for path in (home, tmp, self.cache)),
                "Isolated commands require private scratch and cache folders")
        clean = {"PATH": os.pathsep.join(self.commands), "HOME": str(home), "TMPDIR": str(tmp),
                 "PYTHONNOUSERSITE": "1", "LANG": "C", "PYTHONUTF8": "1", "GIT_CONFIG_NOSYSTEM": "1",
                 "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_ATTR_NOSYSTEM": "1",
                 "GIT_CEILING_DIRECTORIES": str(work.parent)}
        for key, value in env.items():
            if key in clean or not re.fullmatch(r"[A-Z][A-Z0-9_]*(?:CACHE|HOME|DIR|FOLDER|PACKAGES)", key):
                continue
            path = Path(value)
            if path.is_relative_to(self.cache):
                require(path.resolve() == path and path.is_dir(), "Invalid isolated dependency cache")
                clean[key] = str(path)
        from .verification.isolated_profiles import isolated_profile_environment
        clean.update(isolated_profile_environment(env, self.cache, home, tmp))
        if self.tools:
            homes = [self.tools.home(major) for major in self.tools.versions]
            java = next((home for home in homes if str(home) == env.get("JAVA_HOME")), homes[0])
            paths = [str(java / "bin")]
            if self.tools.builder:
                paths.append(str(self.tools.launcher.parent))
            clean.update(JAVA_HOME=str(java), PATH=os.pathsep.join([*paths, clean["PATH"]]),
                         JAVA_TOOL_OPTIONS=f"-Duser.home={home} -Djava.io.tmpdir={tmp} -XX:-UsePerfData")
        return clean, scratch

    def run(self, argv, cwd, *, runner, **options):
        require(self.available() and self.system == sys.platform and self.cache.is_dir(),
                "The isolated execution environment is unavailable")
        work = Path(cwd).resolve()
        require(work.is_dir() and not Path(cwd).is_symlink() and work != Path(work.anchor)
                and not Path.home().resolve().is_relative_to(work)
                and not self.scratch_root.is_relative_to(work), "Unsafe isolated workspace")
        options["env"], scratch = self._environment(options.get("env"), work)
        options["quiescent"] = True
        tools = self.tools.root if self.tools else None
        java = Path(options["env"]["JAVA_HOME"]) if tools else None
        if self.tools and (offline := self.tools.build.offline_command(argv)):
            options["env"].update(self.tools.private_environment(scratch / "home"))
            argv = offline
        command = [self._program(argv[0], work, java), *argv[1:]]
        readonly = [ENGINE / name for name in ENGINE_FILES.values() if str(ENGINE / name) in argv]
        if options.get("label", "").startswith("DIFF-"):
            require(argv[:-2] == ["git", "diff", "--check", "--no-index", "--no-ext-diff", "--"]
                    and Path(argv[-1]).resolve().is_relative_to(work), "Invalid isolated diff command")
            if argv[-2] != "/dev/null":
                source = Path(argv[-2])
                require(source.is_file() and not source.is_symlink(), "Invalid isolated diff source")
                readonly.append(source.resolve())
        roots = {"WORK": work, "SCRATCH": scratch}
        if self.tools and (self.tools.builder or self.tools.build.copies):
            # A build cannot change the offline dependencies used by a later check.
            readonly.append(self.cache)
        else:
            roots["CACHE"] = self.cache
        if self.system != "darwin":
            return runner([*_linux_command(self.program, roots, readonly, tools), *command], work, **options)
        with _mac_terminals(command) as terminals:
            for pair in terminals:
                command.extend(("--private-tty", *map(str, pair)))
            if terminals:
                options["pass_fds"] = tuple(fd for pair in terminals for fd in pair)
            return runner([*_mac_command(self.program, roots, readonly, terminals, tools), *command], work, **options)
