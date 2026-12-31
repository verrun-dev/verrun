"""CLI output for task inspection, saved reports and project summaries.

These commands do not advance the workflow. The caller holds the task lock
when saving REPORT.md.
"""
import json

from . import commit, diagnostics, metrics, ui
from .core import Blocked, State, VerrunError, safe_path


def emit(value):
    """The --json form of a view: one JSON document on standard output and nothing else."""
    print(json.dumps(value, indent=2, ensure_ascii=False))


def look(flow):
    """Check a task against the current source without changing anything. Returns what needs attention."""
    try:
        flow.prepare(write=False)
    except (Blocked, FileNotFoundError) as error:
        return str(error)
    return None


def describe(flow, *, attention=None, verbose=False, full=False, gap=True):
    """Print where the task is, why it stopped if it did, and the exact command that comes next."""
    from . import views

    info = views.status(flow, attention)
    text = views.status_text(info, views.technical(flow) if verbose else None, full=full, colour=ui.enabled())
    print("\n" * gap + ui.panel(text, "Task summary", rules_only=True), flush=True)
    return info


def show(flow, screen, args, *, dry=False):
    """The status block and one document: the specification, or with --plan the current plan."""
    from . import views

    attention = look(flow)
    wants_plan = getattr(args, "plan", False)
    try:
        plan = flow.read_artifact(flow.data["plan"]) if "plan" in flow.data else None
    except Blocked:
        plan = None
    specification = flow.spec_path.read_text() if flow.spec_path.is_file() else None
    advice = (flow.split_advice() if not attention and flow.data["stage"] == "REFINED"
              and "baseline" not in flow.data["approvals"] else None)
    if getattr(args, "json", False):
        emit({**views.status(flow, attention), **({"split_advice": advice} if advice else {}),
              "technical": views.technical(flow),
              "specification": specification, "plan": plan, "test_updates": flow.test_updates()})
        return 0
    describe(flow, attention=attention, verbose=getattr(args, "verbose", False), full=True, gap=False)
    if dry:
        print("\nDry run: no model was called and nothing was approved, built or changed.")
        return 0
    if advice:
        print("\n" + advice + ".")
    document = plan if wants_plan else specification
    if document is None:
        print("\nNo plan yet." if wants_plan else "\nThe specification file is missing.")
        return 0
    print(flush=True)
    screen.markdown(document)
    if flow.test_updates() and not wants_plan:
        print("\nExisting test lines that change with this task:")
        try:
            print("\n".join(views.test_update_lines(flow.root, flow.test_updates(), flow.test_updates(before_red=True))))
        except (VerrunError, OSError) as error:
            print(f"not shown: {error}")
    if plan and not wants_plan:
        print(f"\nThere is a plan: {views.command(flow, 'show', '--plan')}")
    return 0


def report(flow, screen, args):
    """Report the saved state and keep the report as REPORT.md. The task itself is never changed."""
    from . import views

    attention = look(flow)
    flow.collect_runs()
    info = views.status(flow, attention)
    text = views.report_markdown(flow, info, verbose=args.verbose)
    saved = (flow.state.directory / flow.artifact("REPORT.md", text)["path"]).relative_to(flow.root).as_posix()
    if args.json:
        emit({**info, "chosen_for_you": views.chosen_for_you(flow), "technical": views.technical(flow),
              **({"adoption": flow.data["adoption"]} if flow.data.get("adoption") else {}),
              "benchmark": views.measurements(flow, info),
              "runs": flow.data["runs"], "gates": flow.data["gates"], "events": flow.data["events"], "report": saved})
    else:
        screen.markdown(text)
        print(f"\nSaved as {ui.path(saved)}")
    return 0


def compare_commit(root, directory, task, args):
    """Read one saved state without constructing, preparing or locking a workflow."""
    data = State(directory, task, args.pipeline).data
    result = commit.compare(root, data, args.compare_commit)
    if args.json:
        emit(result)
    else:
        shown = result["commit"] or "unresolved commit"
        print(f"{task['id']} · {shown}")
        print(f"Content compared with saved candidate · {result['content']}")
        if "reason" in result:
            print(result["reason"])
        for difference in result["differences"]:
            path, reason = difference["path"], difference["reason"]
            print(f"  {path!r} · {reason}" if path is not None else f"  {reason}")
        tests = f" ({result['tests']} passing tests recorded)" if result["green"] == "recorded" else ""
        if result.get("skipped"):
            tests += f" · {result['skipped']} skipped"
        print(f"Saved candidate GREEN · {result['green'].replace('_', ' ')}{tests}")
        print(f"Saved candidate final review · {result['final_review'] or 'not recorded'}")
        print(f"Saved candidate final approval · {result['final_approval'].replace('_', ' ')}")
    return 0 if result["content"] == "match" and result["tests"] > 0 else 1


def debug_report(directory, task, args):
    result = diagnostics.snapshot(directory, task["id"])
    emit(result) if args.json else print("\n".join(diagnostics.lines(result, interactive=ui.terminal() and not ui.in_ci())))
    return 0


def _feature_head(root, items):
    """Read HEAD once for open plans. The actual resume rechecks the entire approval basis."""
    if any(item["stage"] != "COMPLETED" for item in items):
        return commit.text(root, "rev-parse", "--verify", "--quiet", "HEAD", check=False, local_only=True)
    return None


def feature_view(root, local, args):
    """Present a whole managed request as one task without opening the private clone."""
    from .features import names, receipts

    try:
        item = receipts.read(local, args.task)
    except receipts.ERRORS as error:
        raise Blocked(f"No readable local receipt for {args.task}. Check the original checkout.") from error
    if getattr(args, "debug", False) or getattr(args, "compare_commit", None) or getattr(args, "plan", False):
        raise Blocked(f"Use report {args.task} to see the individual commits and plans.")
    reference = None
    if not args.json and item.get("slug") and item["stage"] != "COMPLETED":
        reference = names.branch_refs(receipts.records(local)).get(item["id"])
    if args.command == "status":
        head = _feature_head(root, [item])
        if args.json:
            emit({"tasks": [receipts.entry(item, head=head)]})
        else:
            print(ui.panel("\n".join(receipts.summary(item, head=head, reference=reference)), "Task status", rules_only=True))
    elif getattr(args, "json", False):
        emit(item)
    else:
        print(receipts.markdown(item, head=_feature_head(root, [item]), reference=reference))
        if item["stage"] == "COMPLETED":
            print(f"Local documents in .verrun/local/features/{args.task}/")
    return 0


def list_tasks(root, cfg, local, args):
    from . import views

    from .features import receipts
    entries = list(views.task_list(root, cfg, local))
    items = list(receipts.records(local))
    head = _feature_head(root, items)
    managed = [receipts.entry(item, head=head) for item in items]
    if args.json:
        emit({"tasks": entries + managed})
    else:
        lines = [views.list_text(entries)] if entries or not managed else []
        for item in managed:
            lines.append(item["title"])
            branch = "  ·  verrun/" + item["slug"] if "slug" in item and item["stage"] != "COMPLETED" else ""
            lines.append(f"  {item['status']}{branch}")
            lines.append(f"  Request ID: {item['id']}")
        print(ui.panel("\n".join(lines), "Tasks"))
    return 0


def report_stats(local, args):
    result = metrics.stats(local, last=args.last)  # local history only, no network, model or Git
    emit(result) if args.json else print("\n".join(metrics.stats_lines(result)))
    return 0


def backlog(root, cfg, local, screen):
    from . import views

    backlog = root / ".verrun/BACKLOG.md"  # optional: a project's own list of recommendations
    if backlog.is_file():
        screen.markdown(backlog.read_text())
    print("\n" + ui.panel(views.list_text(list(views.task_list(root, cfg, local))), "Tasks"))
    return 0


def status(root, cfg, local, args, selected, *, flow_for, emit_json):
    """Inspect one task or show waiting tasks before open ones. JSON includes every selected task."""
    from . import views

    blocks = []
    kinds = []
    order = {entry["id"]: index for index, entry in enumerate(views.task_list(root, cfg, local))}
    tasks = [selected] if args.task else sorted(cfg["tasks"].values(), key=lambda item: order[item["id"]])
    for task in tasks:
        flow = flow_for(root, cfg, task, State(safe_path(local, task["id"]), task), args)
        flow.collect_runs()  # count every finished call, also while a live command waits for an answer
        info = views.status(flow, look(flow), settled=True)
        detail = views.technical(flow) if args.verbose or args.json else None
        blocks.append({**info, "technical": detail} if args.json
                      else ui.panel(views.status_text(info, detail, colour=ui.enabled()), "Task status", rules_only=True))
        if not args.json and not args.task:
            kinds.append(views.openness(flow, info))
    if not args.task:
        from .features import names, receipts
        items = list(receipts.records(local))
        head = _feature_head(root, items)
        refs = {} if args.json else names.branch_refs(items, cfg["tasks"].values())
        for item in items:
            if args.json:
                blocks.append(receipts.entry(item, head=head))
            else:
                lines = receipts.summary(item, head=head, reference=refs.get(item["id"]))
                blocks.append(ui.panel("\n".join(lines), "Task status", rules_only=True))
            kinds.append({"COMPLETED": "finished", "PAUSED": "waiting"}.get(item["stage"], "open"))
    if args.json:
        emit_json({"tasks": blocks})
        return 0
    if args.task:
        print("\n\n".join(blocks))
        return 0
    shown = [text for kind in ("waiting", "open") for text, own in zip(blocks, kinds) if own == kind]
    if shown:
        print("\n\n".join(shown))
    elif blocks:
        print("No open tasks.")
    else:
        print(views.list_text([]))
    if finished := kinds.count("finished"):
        print(("\n" if shown else "") + views.finished_line(finished))
    if not shown and items:
        from .cli import cli
        latest = max(items, key=lambda item: item["updated"])
        branch = "verrun/" + latest.get("slug", latest["id"])
        reference = refs.get(latest["id"], latest["id"])
        print(f"Last recorded delivery · {latest['title']} · {branch} at {latest['tip'][:12]}")
        print(f"  {cli()} report {reference}")
    section = views.quota_section(local)
    if section:
        print("\n" + section)
    return 0
