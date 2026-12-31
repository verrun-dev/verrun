"""Optional version details for the running engine, independent of the user's project."""
import subprocess
import tomllib

from .. import __version__, commit, core, metrics, rules
from ..core import ENGINE
from ..log_safety import diagnostic_line


def identity(*, verbose=False):
    """Identify the loaded code even when two installations share a version. Never start Git."""
    try:
        engine = metrics.engine_identity()
    except OSError:
        engine = "unavailable"
    location = " · " + diagnostic_line(str(ENGINE))[:240] if verbose else ""
    return f"{__version__} · engine {engine}{location}"


def _origin():
    # Only a source checkout has a meaningful branch. Never run Git in the caller's repository.
    source = ENGINE.parent.name == "src"
    root = ENGINE.parent.parent
    if source and (root / ".git").exists():
        try:
            revision = commit.text(root, "rev-parse", "--short=8", "HEAD", local_only=True)
            branch = commit.text(root, "rev-parse", "--abbrev-ref", "HEAD", local_only=True)
            name = "detached" if branch == "HEAD" else diagnostic_line(branch)[:80]
            return f"{revision} · {name}"
        except (OSError, subprocess.SubprocessError, core.Blocked):
            pass
    # A wheel carries no Git revision. Use the same code identity as the model-call records.
    return f"{'source' if source else 'wheel'} · engine {metrics.engine_identity()}"


def _engine_policy():
    """The engine part of the approval basis. A task also binds its project settings and documents."""
    with core.SETTINGS.open("rb") as stream:
        roles = tomllib.load(stream)["roles"]
    names = set(core.POLICY_DOCUMENTS) | {role["instructions"] for role in roles.values()}
    defaults = {name: core.sha(core.safe_path(core.DOCUMENTS, name).read_bytes()) for name in names}
    return core.json_sha([rules.guarded_sources(), defaults])[:8]


def details():
    try:
        policy = _engine_policy()
    except (OSError, ValueError, SyntaxError, KeyError, core.Blocked):
        policy = "unavailable"
    return f"{_origin()} · policy {policy}"
