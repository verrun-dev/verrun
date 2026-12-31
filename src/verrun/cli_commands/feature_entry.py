"""Dispatch a feature or refactoring after input and project settings have been checked."""


def first_request(root, args, *, command, ask):
    """Offer setup for a direct request only. Keep the parsed request in memory across setup."""
    from .. import initialize, ui
    from ..cli import cli
    from ..core import load_config, require
    from ..features.funnel import needs_composition
    from .automatic_run import permissions

    if args.command != "new" or args.interactive is False or ui.in_ci():
        return None
    planning = needs_composition(args)
    shared = root / initialize.SHARED
    if not shared.is_file():
        initialize.check_earlier_settings(root)
        step = "init"
    else:
        if args.subscription_only or initialize.context_only(root):
            return None
        cfg = load_config(shared)
        if not cfg["verrun"].get("interactive", True):
            return None
        step = None if permissions(cfg, args)[0] else "setup"
        if step is None and not planning:
            return None
        # An interrupted init may have written the starter before offering setup.
        personal = root / initialize.LOCAL_FILE
        if step and personal.is_file() and not initialize.untouched(root, personal.read_text()):
            return None
    if initialize.git_root(root) != root.resolve():
        return None
    if step:
        if planning and step == "init":
            print("A private plan needs shared settings committed to Git. You can commit them after setup.")
        question = f"Run {cli()} {step} in this trusted repository and continue this request"
        if not ui.ask_yes_no(ask, question, enter="stop"):
            print(f"No task registered. Run {cli()} {step} when ready.")
            return 1
        code = command([step], root, chained=True)
        if code:
            return code
        require(shared.is_file() and not initialize.context_only(root),
                f"No task registered. Configure the project checks with {cli()} init first.")
        cfg = load_config(shared)
    require(initialize.committed(root),
            "No task registered. Review and commit the initial project files, then repeat your request.")
    require(permissions(cfg, args)[0],
            f"No task registered. Review subscription permission with {cli()} setup before starting.")

    def shared_in_head():
        return bool(initialize.git(root, "ls-tree", "--name-only", "HEAD", "--", initialize.SHARED).stdout)

    if planning and not shared_in_head():
        print("Keep this terminal open. In a second terminal, review and commit the shared settings.")
        files = initialize.SHARED
        if (root / initialize.IGNORE_FILE).is_file():
            files += " " + initialize.IGNORE_FILE
        print(f"  git status --short\n  git add -- {files}")
        print(f'  git diff --cached -- {files}\n  git commit --only -m "Configure Verrun checks" -- {files}')
        print("Keep verrun.local.toml private. Answering y checks Git. You make the commit.")
        while ui.ask_yes_no(ask, "Continue after committing the shared settings", enter="stop"):
            if shared_in_head():
                break
            print(f"{initialize.SHARED} is still missing from HEAD. Your request is still open.")
            print("Finish the commit in the second terminal. Answer y here to check again.")
        else:
            print("Setup kept. No task registered.")
            return 1
    if step:
        print("Setup complete. Continuing your original request.")
    return None


def terminal_defaults(args):
    """Only a direct, interactive request for work may default to automatic approvals.

    After request_input.resolve, text and Markdown use new. An offline JSON plan, draft,
    preparation or resume keeps the feature command and its own explicit execution rules.
    """
    if args.command == "new":
        args.auto = True


def start(root, cfg, local, args, typed, *, command, ask, emit):
    """Return None only when the ordinary task registration flow should take over."""
    if args.command == "new":
        from ..features import funnel
        return funnel.try_run(root, cfg, local, args, typed, command=command, ask=ask)

    if args.resume is not None or args.auto:
        from ..features import runner
        from . import feature
        document = None if args.resume is not None else feature.read_document(args.file)
        return runner.run(root, cfg, args, typed, document, command=command, ask=ask)

    if args.draft_plan:
        from . import draft_plan as preview
    else:
        from . import feature as preview
    result = preview.run(root, cfg, args)
    emit(result) if args.json else print(preview.text(result))
    return 0
