"""The permission to run project commands, and where they run.

A BuildPermit is the owner's consent for one command, held in memory: which repository, task and build setup
it covers, and which kinds of process it allows. It is never read from disk, so a new process starts without
one. A check that holds a permit is refused when the build setup it runs with is not the one the permit names.

A BuildExecution starts the processes and says how isolated they are. LocalExecution runs them as ordinary
processes of the owner, as Verrun always has, in scratch folders under a configurable root. Another executor,
such as one that runs inside enforced OS isolation, can resolve paths and runtime identity in its own
environment behind the same contract.
"""
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
import tempfile

from .core import Blocked, json_sha, require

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

    def __init__(self, scratch_root="/tmp"):
        self.scratch_root = Path(scratch_root)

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

    def run(self, argv, cwd, *, runner, **options):
        return runner(argv, cwd, **options)

    def runtime_identity(self, quality, cwd):
        return quality.local_runtime_identity(cwd)
