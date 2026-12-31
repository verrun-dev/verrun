"""Route a direct resume of a named delivery through the ordinary feature command."""
from ..cli import cli
from ..core import require, safe_path
from ..features import names, receipts
from . import request_input


def resolve(root, cfg, args, parser):
    """Keep task IDs and keys authoritative, just as status does."""
    tasks = cfg["tasks"]
    if args.task in tasks or any(task["id"] == args.task for task in tasks.values()):
        return None
    local = safe_path(root, cfg["verrun"]["local_directory"])
    key = names.resolve(local, args.task, tasks.values())
    if not receipts.KEY.fullmatch(key):
        return None

    # Compare against the parser defaults so even --non-interactive and --max-calls 0
    # are explicit choices. Never drop a restriction meant for an individual task.
    defaults = vars(parser.parse_args(["resume", "--", args.task]))
    supported = ("auto", "subscription_only", "authorize_claude")
    options = []
    for name, value in vars(args).items():
        if value == defaults[name]:
            continue
        flag = "--non-interactive" if name == "interactive" and not value else "--" + name.replace("_", "-")
        require(name in supported,
                f"{flag} is for individual tasks. To continue the saved feature, use {cli()} feature --resume {key}.")
        options.append(flag)
    alias = parser.parse_args(["feature", "--resume", key, *options])
    request_input.resolve(alias, new_request=None, detect_file=False)
    return alias
