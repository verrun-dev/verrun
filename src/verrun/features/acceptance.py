"""An independent program chosen by the local owner, never by the request or the planner."""
from .. import together
from ..cli_commands.request_input import checked
from ..core import Blocked, require
from ..provider_contract import redact


def selected(cfg, args):
    explicit = getattr(args, "acceptance", None)
    return cfg["verrun"].get("feature_acceptance") if explicit is None else explicit


def lock(root, cfg, path, start, *, keys=("F001",)):
    """Check before spending a planning call. Lock the actual order again before confirmation."""
    require(isinstance(path, str) and path and path.isprintable() and redact(path) == path, "Invalid acceptance path")
    try:
        together.usage(keys, checked(path))
        return together.acceptance_files(root, cfg, path, start)
    except together.Usage as exc:
        raise Blocked(str(exc)) from exc
