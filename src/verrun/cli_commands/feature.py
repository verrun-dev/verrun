"""Preview an owner's feature plan or register it in a new private, offline clone."""
import json
import os
from pathlib import Path
import shlex
from uuid import uuid4

from .. import commit, feature_plan, intake, progress
from ..cli import cli
from ..core import Blocked, load_config, require, safe_path, sha, write_json
from ..log_safety import read_regular
from ..features import acceptance
from ..policy import approval_points
from .request_input import checked, read_input


def _unique(items):
    require(len(dict(items)) == len(items), "Duplicate JSON key in the feature plan")
    return dict(items)


def _request(part):
    files = [p for p in part["implementation_files"] if not (part.get("implicit_note") and p == intake.CHANGELOG)]
    lines = [part["title"], part.get("description", ""), "Requirements: " + ", ".join(part["requirements"]),
             "Use exactly this file scope.",
             "Implementation: " + ", ".join(files),
             "Tests: " + ", ".join(part["test_files"])]
    if part.get("deletes"):
        lines.append("Delete: " + ", ".join(part["deletes"]))
    return "\n".join(lines)


def proposal(root, cfg, file, start):
    """Check both the proposed graph and the project's real writer boundaries before creating anything."""
    return validate(root, cfg, read_document(file), start)


def read_document(file):
    try:
        return json.loads(read_input(file, 2_000_000), object_pairs_hook=_unique)
    except (UnicodeError, json.JSONDecodeError, RecursionError) as exc:
        raise Blocked("Use one UTF-8 JSON feature plan") from exc


def preview(root, cfg, document, start):
    """Show a prospective scaffold before approval. Only the prepared clone can validate its new writer rules."""
    try:
        document = feature_plan.normalized(document)
        if "scaffold" not in document:
            return document, validate(root, cfg, document, start), ()
        from ..features import scaffold
        files, settings = scaffold.preview(root, document["scaffold"])
        tree = set(commit.tree(root, start, local_only=True)) | set(files)
        plan = feature_plan.plan(document, tree)
    except ValueError as exc:
        raise Blocked(str(exc)) from exc
    for part in plan["parts"]:
        checked(_request(part))
        _reserve_note(root, settings, part, tree)
    _check_sources(plan)
    return {key: value for key, value in document.items() if key != "scaffold"}, plan, files


def _reserve_note(root, cfg, part, tree):
    """Include an automatically reserved changelog in the preview, approval and final pin."""
    files = part["implementation_files"]
    reserved = intake.with_changelog(root, cfg, files)
    if reserved != files:
        require(intake.CHANGELOG in tree, "Commit the changelog before including it in a feature")
        part["implicit_note"] = True
        part["implementation_files"] = reserved


def validate(root, cfg, doc, start):
    """A composer and a hand-written plan must pass exactly the same checks."""
    tree = commit.tree(root, start, local_only=True)
    try:
        plan = feature_plan.plan(doc, set(tree))
    except ValueError as exc:
        raise Blocked(str(exc)) from exc
    require("scaffold" not in plan, "A module scaffold needs a managed feature. Add --auto instead of --prepare")
    seen, titles = {}, set()
    names = {name.casefold(): name for name in tree}
    for part in plan["parts"]:
        key = part["id"]
        title = intake.title_key(part["title"].lstrip("# ").strip()[:140])
        require(title and title not in titles, "Use distinct readable titles within the first 140 characters")
        titles.add(title)
        files = part["implementation_files"]
        require(files, "Every part needs an implementation file")
        if part.get("deletes"):
            require(all(cfg["file_rules"].writable_production(p) for p in part["deletes"]),
                    "Only production sources can be removed in the last part")
            choice = approval_points.gates(cfg)
            require(not choice or choice.accepts_verification("preserve"),
                    "Deleting files requires preserve verification, which this profile excludes")
        checked(_request(part))
        detail = {**part, "paths": [], "verification": "green"}
        if part.get("deletes"):
            detail["verification"] = "preserve"
            # A prior part may create the source. Only its committed predecessor can validate it then.
            existing = [path for path in part["deletes"] if path in tree and path not in seen]
            if existing:
                detail["delete_files"] = existing
        intake.validate_scope(root, cfg, detail)
        for path in part["test_files"] + part["implementation_files"]:
            require(not any(parent.as_posix() in seen or parent.as_posix() in tree
                            for parent in Path(path).parents), "A feature file conflicts with a parent file")
            require(path not in seen or seen[path] in part["requires_source"], "Missing source dependency")
            require(names.setdefault(path.casefold(), path) == path, "Use consistent file name casing")
            target = safe_path(root, path)
            require((path in tree and target.is_file()) or (path not in tree and not target.exists()),
                    "A proposed file is untracked, missing or already a directory")
            seen[path] = key
        _reserve_note(root, cfg, part, tree)
    require(not any(parent.as_posix() in seen for name in seen for parent in Path(name).parents),
            "A feature file cannot contain another file")
    _check_sources(plan)
    return plan


def _check_sources(plan):
    """An explicit changelog is exact source. Only a controller-reserved note allows later additions."""
    note = intake.CHANGELOG
    implicit = {part["id"] for part in plan["parts"] if part.get("implicit_note")}
    last = {}
    written = {}
    for part in plan["parts"]:
        for predecessor in part["requires_source"]:
            if predecessor not in implicit and note in written[predecessor] and last[note] != predecessor:
                raise Blocked(f"{part['id']} needs the exact {predecessor} version of {note}, "
                              f"but {last[note]} writes it later. Use the latest source or omit {note} "
                              "from the file lists if the project adds release notes automatically.",
                              code="feature_note_replaced")
            require(all(last[p] == predecessor for p in written[predecessor] if p != note),
                    "A required file has a later writer. Require the latest source instead")
        key = part["id"]
        written[key] = part["test_files"] + part["implementation_files"]
        last.update(dict.fromkeys(written[key], key))


def _delivery_settings(root, target):
    """Snapshot only the owner's effective commit preferences for the private batch repository."""
    def read(repo, key):
        setting = commit.git(repo, "config", "--get", key, local_only=True, check=False)
        if setting.returncode == 1 and not setting.stderr:
            return None
        require(setting.returncode == 0, f"Cannot read Git setting {key}", code="git_config")
        return os.fsdecode(setting.stdout).removesuffix("\n")

    def set_local(key, value):
        commit.git(target, "config", "--local", key, value, local_only=True)

    sign = commit.preference(root, "commit.gpgSign", False)
    set_local("commit.gpgSign", str(sign).lower())
    set_local("verrun.coAuthor", str(commit.preference(root, "verrun.coAuthor", True)).lower())
    # A private repository can have different includeIf rules. Never copy a config file or key material.
    keys = ("user.name", "user.email")
    if sign:
        keys += ("user.signingKey", "gpg.format", "gpg.program", "gpg.openpgp.program",
                 "gpg.ssh.program", "gpg.x509.program")
    for key in keys:
        value = read(root, key)
        if value == read(target, key):
            continue
        require(value and value.isprintable() and "PRIVATE KEY" not in value,
                f"Check Git setting {key} before preparing the private batch", code="git_config")
        if key.endswith(".program"):
            require(os.path.isabs(value) or "/" not in value,
                    f"Use an absolute path or a program on PATH for {key}", code="git_config")
        set_local(key, value)


def _clone(root, target, start, branch):
    require(not os.path.lexists(target) and not target.resolve().is_relative_to(root.resolve()),
            "Choose a new directory outside this repository for the private clone")
    # No inherited remotes, tracking branches, local settings or shared task refs.
    target.mkdir(mode=0o700)
    commit.git(target, "init", "-q", "--template=", "-b", branch, local_only=True)
    commit.git(target, "-c", "protocol.allow=never", "-c", "protocol.file.allow=always",
               "-c", "core.hooksPath=/dev/null", "fetch", "--no-tags", "--no-write-fetch-head",
               "--no-recurse-submodules", str(root.resolve()), start)
    commit.git(target, "-c", "core.hooksPath=/dev/null", "checkout", "-q", "-B", branch, start, local_only=True)
    require(not commit.text(target, "remote", local_only=True), "Unexpected remote in private clone")
    _delivery_settings(root, target)


def _register(root, cfg, local, part, kind, ids):
    key, created = intake.register(root, cfg, _request(part), kind, "P1",
                                   [ids[k] for k in part["dependencies"]],
                                   requires_source=[ids[k] for k in part["requires_source"]])
    require(created, "Use a distinct title for each part")
    ids[part["id"]] = key
    folder = safe_path(local, f"tasks/{key}")
    entry = {"id": key, "part": part["id"], "dependencies": [ids[k] for k in part["dependencies"]],
             "requires_source": [ids[k] for k in part["requires_source"]],
             "test_files": part["test_files"], "implementation_files": part["implementation_files"],
             "requirements": part["requirements"], "spec": sha(read_regular(folder / "SPEC.md")),
             "intake": sha(read_regular(folder / "intake.json"))}
    if part.get("deletes"):
        entry["delete_files"] = part["deletes"]  # pinned: the refined scope must delete exactly these
    return entry


def run(root, cfg, args):
    start = commit.text(root, "rev-parse", "--verify", "HEAD", local_only=True)
    _, plan, files = preview(root, cfg, read_document(args.file), start)
    require(args.kind == "refactor" or not any(part.get("deletes") for part in plan["parts"]),
            "Only a refactoring deletes files. Add --kind refactor, or remove deletes from the plan")
    limit = approval_points.limit(cfg, feature_plan.OWNER_FILES)
    result = {**plan, "start": start, "owner_review": feature_plan.owner_review(plan, limit)}
    if files:
        require(args.prepare is None, "A module scaffold needs a managed feature. Add --auto instead of --prepare")
        result["scaffold_files"] = list(files)
    require((args.prepare is None) == (args.acceptance is None), "Use --prepare DIRECTORY and --acceptance FILE together")
    if args.prepare is None:
        return result
    target = args.prepare.absolute()
    locked = lock_acceptance(root, cfg, plan, args.acceptance, start)
    branch, shared = private_clone(root, cfg, target, start)
    if (target / ".verrun/verrun.local.toml").exists():
        result["personal_gates"] = True
    require(proposal(target, shared, args.file, start) == plan,
            "The prepared scope differs from the preview. Check the committed workspace settings")
    return {**result, **register(root, target, shared, plan, start, branch, args.kind, args.acceptance, locked)}


def lock_acceptance(root, cfg, plan, path, start):
    return acceptance.lock(root, cfg, path, start, keys=[p["id"] for p in plan["parts"]])


def private_clone(root, cfg, target, start):
    require(not commit.text(root, "status", "--porcelain", "--untracked-files=no", local_only=True),
            "Commit tracked changes before preparing a feature. Only committed files enter the clone")
    tracked = commit.tree(root, start, local_only=True)
    require(not any(p.casefold().startswith(".verrun/local/") or p.casefold() == ".verrun/verrun.local.toml"
                    for p in tracked), "The starting commit includes private settings or task state")
    branch = "verrun/batch/" + uuid4().hex
    _clone(root, target, start, branch)
    local = safe_path(target, ".verrun/local")
    require(not local.exists() and commit.git(target, "--no-literal-pathspecs", "check-ignore", "-q", ".verrun/local/batch/order.json",
                                              check=False, local_only=True).returncode == 0,
            "The project must ignore .verrun/local/")
    config = safe_path(target, ".verrun/verrun.toml")
    shared = load_config(config, include_local=False)
    policy = approval_points.identity(cfg)
    if policy != approval_points.identity(shared):
        # Recreate just the validated choices. Never copy a local file, account or consent.
        require("strictness" in policy, "Commit the shared approval settings before preparing this feature")
        settings = safe_path(target, ".verrun/verrun.local.toml")
        with settings.open("x", encoding="utf-8") as stream:
            stream.write("[strictness]\n")
            for key, value in policy["strictness"].items():
                stream.write(f"{key} = {json.dumps(value)}\n")
        shared = load_config(config)
        require(approval_points.identity(shared) == policy, "Cannot carry the selected approval requirements")
    return branch, shared


def _checked_spec(value):
    """JSON encoding alone would hide embedded control characters from the text checks."""
    if isinstance(value, str):
        checked(value)
    elif isinstance(value, dict):
        for name, item in value.items():
            checked(name)
            _checked_spec(item)
    elif isinstance(value, list):
        for item in value:
            _checked_spec(item)


def register(root, target, shared, plan, start, branch, kind, path, locked, *, managed=False, specs=None):
    """Pin tasks, the graph, their input bytes and any composer specifications in the private checkout."""
    local = safe_path(target, ".verrun/local")
    policy = approval_points.identity(shared)
    require(locked or managed and path is None, "Only a managed feature can omit the owner check")
    mode = blob = None
    if locked:
        require(locked.matches(target) and locked.matches(root), "The acceptance files changed during preparation")
        mode, blob = locked.entries[path]
    require(not commit.text(target, "status", "--porcelain", "--untracked-files=all", local_only=True),
            "The private clone was changed before registration")
    ids, parts = {}, []
    for part in plan["parts"]:
        entry = _register(target, shared, local, part, kind, ids)
        if specs and part["id"] in specs:
            spec = specs[part["id"]]
            prefix = f"# {part['id']} "
            report = spec.get("report") if isinstance(spec, dict) else None
            if isinstance(report, str) and report.startswith(prefix):
                spec = {**spec, "report": f"# {entry['id']} " + report[len(prefix):]}
            _checked_spec(spec)
            checked(json.dumps(spec, ensure_ascii=False))
            entry["specification"] = spec
        parts.append(entry)
    order = {"version": 2 if managed else 1, "branch": branch, "start": start,
             "requirements": plan["requirements"], "parts": parts, "acceptance": path, "mode": mode, "blob": blob}
    if managed:
        from .batch_order import private_choices
        order["choices"] = private_choices(target)
    if policy:
        order["approval_policy"] = policy
    file = safe_path(local, "batch/order.json")
    write_json(file, order)
    pin = sha(read_regular(file))
    write_json(safe_path(local, "batch/pin.json"), pin)
    return {"directory": str(target), "branch": branch, "registered": ids, "pin": pin}


def text(result):
    lines = [f"Feature plan · {len(result['parts'])} parts from {result['start'][:12]} · no model call"]
    if "scaffold_files" in result:
        lines.append("  First create and commit the new module: " + ", ".join(result["scaffold_files"]))
    for part in result["parts"]:
        label = part["id"]
        registered = result.get("registered", {}).get(label)
        name = f"{label} → {registered}" if registered and registered != label else label
        warning = " · owner review for size" if label in result["owner_review"] else ""
        if part.get("deletes"):
            warning += " · owner approval to delete " + ", ".join(part["deletes"])
        if part.get("implicit_note"):
            warning += " · includes CHANGELOG.md"
        lines.append(f"  {name}  {part['title']} · {', '.join(part['requirements'])}{warning}")
    if "pin" in result:
        settings = ("Only the selected gates carried over. No consent was copied." if result.get("personal_gates")
                    else "Personal settings stayed behind.")
        lines.extend([f"Private clone ready. Your original checkout is unchanged. {settings}",
                      "Review the order in .verrun/local/batch/order.json, then preview it in the clone.",
                      "  cd " + shlex.quote(result["directory"]),
                      f"  {cli()} run-all --isolated --integrate {result['pin']} --dry-run"])
    elif "scaffold_files" in result:
        lines.append("Preview only. To run the module scaffold and the plan in a private clone, add --auto.")
    else:
        lines.append("Preview only. To register the parts, add --prepare NEW_DIRECTORY --acceptance FILE.")
    return "\n".join(progress.printable(line) for line in lines)
