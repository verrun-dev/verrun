"""Dispatch a feature or refactoring after input and project settings have been checked."""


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
