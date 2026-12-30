"""Turn explicit Markdown sections and file lists into an owner-editable feature plan, offline."""
import json
import os
from pathlib import Path
import re
import shlex
import tempfile

from .. import commit, feature_plan, intake
from ..cli import cli
from ..core import Blocked, require, safe_path
from ..features import dependencies
from ..kernel.fs import environment_path
from ..policy import approval_points
from .feature import proposal
from .request_input import LIMIT, checked, read_input


def _outline(text):
    intro, sections, fence = [], [], ""
    for line in text.split("\n"):
        item = line.strip()
        # An example is kept as text: a heading or a list inside it is neither a part nor a file.
        mark = re.match(r"`{3,}|~{3,}", item)
        if fence or mark:
            if not fence:
                fence = mark[0]
            elif mark and mark[0].startswith(fence) and mark[0] == item:
                fence = ""
            (sections[-1][2] if sections else intro).append(line)
        elif item.startswith("## "):
            sections.append((item[3:].strip(), [], []))
        elif item.startswith("- "):
            require(sections, "Start a part with ## Title before listing files with - path")
            path = item[2:].strip()
            if path.startswith("`") and path.endswith("`"):
                path = path[1:-1]
            require(path and not any(c in path for c in "`*?[]"), "List one exact repository path per - line")
            sections[-1][1].append(path)
        else:
            (sections[-1][2] if sections else intro).append(line)
    require(not fence, "Close the code block in the request")
    require(0 < len(sections) <= feature_plan.MAX_PARTS,
            f"Use one ## Title per part, up to {feature_plan.MAX_PARTS} parts")
    return "\n".join(intro).strip(), sections


def document(text, existing, rules):
    intro, sections = _outline(text)
    scopes = []
    for number, (_, paths, _) in enumerate(sections, 1):
        tests, files = [], []
        for path in paths:
            (tests if rules.writable_test(path) else files).append(path)
        require(tests and files, f"F{number:03} needs both implementation and test files. List each as - path")
        scopes.append((files, tests))
    try:
        # The owner's order is explicit: every part builds on the one before it, also without a shared file.
        derived = dependencies.derive([([number] if number else [], paths)
                                       for number, (_, paths, _) in enumerate(sections)],
                                      existing, appended=(intake.CHANGELOG,))
    except ValueError as exc:
        raise Blocked(str(exc)) from exc
    parts = []
    for number, ((title, _, notes), (files, tests), links) in enumerate(
            zip(sections, scopes, derived, strict=True), 1):
        part = {"id": links.id, "title": title, "requirements": [f"R{number}"],
                "implementation_files": files, "test_files": tests,
                "dependencies": links.dependencies, "requires_source": links.requires_source,
                "carries": links.carries}
        body = "\n\n".join(filter(None, (intro, "\n".join(notes).strip())))
        if body:
            part["description"] = body
        parts.append(part)
    return {"version": feature_plan.VERSION, "requirements": [part["requirements"][0] for part in parts],
            "parts": parts}


def run(root, cfg, args):
    output = args.draft_plan
    require(not output.is_absolute() or output.is_relative_to(root), "Write the draft inside this repository")
    name = output.relative_to(root) if output.is_absolute() else output
    require(name.suffix.lower() == ".json" and str(name).isprintable() and not str(name).startswith("-")
            and not any(p.startswith(".") for p in name.parts),
            "Choose a new .json file outside hidden folders")
    target = safe_path(root, checked(name.as_posix()))
    try:
        source = args.file.resolve()
    except (OSError, RuntimeError) as exc:
        raise Blocked("Choose a regular Markdown file") from exc
    require(not environment_path(str(source)) and not any(p.casefold() in feature_plan.CLOSED_ROOTS
                                                          for p in source.parts),
            "Choose a request outside protected folders")
    request = checked(read_input(args.file, LIMIT).replace("\r\n", "\n").replace("\r", "\n"))
    start = commit.text(root, "rev-parse", "--verify", "HEAD", local_only=True)
    tree = commit.tree(root, start, local_only=True)
    doc = document(request, tree, cfg["file_rules"])
    draft = name.as_posix().casefold()
    scope = (p.casefold() for part in doc["parts"] for p in part["implementation_files"] + part["test_files"])
    require(not any(p.casefold() == draft for p in tree)
            and not any(p == draft or p.startswith(draft + "/") for p in scope),
            "Choose a new draft file outside the planned scope")
    try:
        # Validate the exact bytes the owner will preview. Linking cannot replace a concurrent creation.
        with tempfile.NamedTemporaryFile(dir=target.parent, mode="w", encoding="utf-8") as temp:
            json.dump(doc, temp, ensure_ascii=False, indent=2)
            temp.write("\n")
            temp.flush()
            os.fsync(temp.fileno())
            plan = proposal(root, cfg, Path(temp.name), start)
            os.link(temp.name, target)
    except FileExistsError as exc:
        raise Blocked("Draft already exists. Choose a new .json file") from exc
    except OSError as exc:
        raise Blocked("Cannot write the draft. Choose an existing writable directory") from exc
    return {"draft": str(name), "kind": args.kind, "start": start, "part_count": len(plan["parts"]),
            "owner_review": feature_plan.owner_review(plan, approval_points.limit(cfg, feature_plan.OWNER_FILES)),
            "review_required": True}


def text(result):
    lines = [f"Draft written to {result['draft']} · {result['part_count']} parts · no model call or registration",
             "Review requirements, files, tests and order before preparing the plan."]
    if result["owner_review"]:
        lines.append("Owner review for size: " + ", ".join(result["owner_review"]))
    lines.append(f"  {cli()} feature --plan {shlex.quote(result['draft'])} --kind {result['kind']}")
    return "\n".join(lines)
