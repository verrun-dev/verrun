"""Read a local handoff as an untrusted proposal. No checkout, approval or state transition here."""
import stat
import subprocess

from . import commit, reverify
from .core import Blocked, atomic_write, identity, require, safe_path, selected
from .intake import MAX_NEW_FILE_CHARS, only_adds_lines, validate_scope, with_test_updates
from .providers import redact
from .quality import red_file
from .rules import Rules


def _candidate(flow, sha):
    root, base = flow.root, flow.data["baseline"]
    # Read the actual commit header. A local graft or shallow boundary can change rev-list's parents.
    header = commit.git(root, "cat-file", "commit", sha, local_only=True).stdout.partition(b"\n\n")[0]
    parents = [line[7:] for line in header.split(b"\n") if line.startswith(b"parent ")]
    require(parents == [base["commit"].encode()], "The approved baseline commit must be the only parent")
    before = commit.tree(root, base["commit"], local_only=True)
    manifest = base["manifest"]
    require(not base["untracked"] and identity(root, flow.cfg) == base
            and all(name in manifest for name in before if selected(flow.cfg, name))
            and not commit.manifest_differences(root, before, manifest, local_only=True),
            "The source and approved baseline must match the committed parent")
    after = commit.tree(root, sha, local_only=True)
    changed = sorted(name for name in before.keys() | after.keys() if before.get(name) != after.get(name))
    allowed = set(flow.task["test_files"]) | set(flow.task["implementation_files"])
    require(changed and set(changed) <= allowed, "The commit must change only files in the approved scope")
    require(all(name in after and after[name][0] in {"100644", "100755"}
                and after[name][0] == (before[name][0] if name in before else "100644") for name in changed),
            "Adoption requires regular files, no deletions and unchanged executable modes")
    # Bound the blobs before asking Git to expand them. UTF-8 needs at most four bytes per character.
    ids = [after[name][1] for name in changed]
    sizes = commit.git(root, "cat-file", "--batch-check=%(objectsize)", local_only=True,
                       data="".join(f"{oid}\n" for oid in ids).encode()).stdout.splitlines()
    require(len(sizes) == len(ids) and all(n.isdigit() and 0 < int(n) < 4 * 400_000 for n in sizes),
            "Proposed files must be bounded and nonempty")
    blobs = commit.contents(root, ids, local_only=True)
    imported = {}
    for name in changed:
        text = blobs[after[name][1]].decode()
        require("\0" not in text and len(text) < 400_000 and (name in before or len(text) <= MAX_NEW_FILE_CHARS),
                "Proposed files must be bounded UTF-8 text")
        require(redact(text) == text, "Credential-shaped text in the proposed commit")
        imported[name] = text
    return imported


def _writer_edits(flow, imported):
    # Exercise the writer's normal test/marker/anchor and credential checks on isolated state.
    trial = Rules()
    trial.root, trial.cfg, trial.task = flow.root, flow.cfg, flow.task
    trial.data = {"refinement": flow.data["refinement"], "edits": {}, "approvals": {}}
    tests, implementation = [], []
    for name, text in imported.items():
        is_test = name in flow.task["test_files"]
        updates = trial.test_updates(name)
        if updates:
            # The engine must apply each approved replacement at its normal stage. Strip just
            # those replacements, refusing ambiguous anchors, then prove exact reconstruction.
            expected = trial.with_updates(name)
            require(only_adds_lines(expected, text), "Existing test lines differ from the approved changes")
            if text == expected:
                continue
            reverse = [{"before": item["after"], "after": item["before"]} for item in updates]
            text = with_test_updates(name, text, reverse)
        changes = tests if is_test else implementation
        changes.append({"path": name, "content": text})
    if tests:
        trial.apply({"changes": tests}, tests=True)
    if implementation:
        trial.apply({"changes": implementation}, tests=False)
    if trial.task["verification"] == "red":
        held = red_file(trial.task["test_files"], trial.task["red_suite"], trial.task.get("red_selector_kind", "legacy"))
        require(held in trial.tests_in_red(), "The commit must change the approved RED test file before RED")
    elif trial.task["test_files"]:
        require(set(trial.task["test_files"]) & imported.keys(), "The commit must include an approved test change")
    edits = trial.data["edits"].copy()
    trial.use_test_updates()
    trial.require_approved_test_lines()
    require(trial.data["edits"] == imported, "The commit must include exactly the approved test updates")
    return edits


def propose(flow, prefix):
    """Return the full commit ID and writer edits before engine-owned test updates."""
    try:
        detail = flow.data["refinement"]
        validate_scope(flow.root, flow.cfg, detail)
        require(all(detail.get(key) == flow.task.get(key) for key in ("test_files", "implementation_files", "verification"))
                and (detail["verification"] != "red" or detail["red_suite"] == flow.task["red_suite"]),
                "The task no longer matches the approved scope")
        sha = commit.local_commit(flow.root, prefix)
        return sha, _writer_edits(flow, _candidate(flow, sha))
    except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError) as error:
        raise Blocked("Cannot read the local commit as a UTF-8 proposal for this baseline") from error


def archive(flow):
    """Archive the locked attempt, including approval bindings and evidence. Publish state.json last."""
    directory = flow.state.directory

    def copy(source, target):
        info = source.lstat()
        if stat.S_ISDIR(info.st_mode):
            target.mkdir(mode=0o700)
            for item in source.iterdir():
                copy(item, target / item.name)
        else:
            require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1,
                    "Cannot archive linked or special files in a task attempt")
            atomic_write(target, source.read_bytes())

    try:
        require(not directory.is_symlink(), "Unsafe task directory")
        _, attempt = reverify.reserve(directory)
        for entry in directory.iterdir():
            if entry.name not in {"attempts", "lock", "state.json"}:
                copy(entry, attempt / entry.name)
        state = safe_path(directory, "state.json")
        require(state.is_file(), "Missing task state")
        copy(state, attempt / "state.json")
        # Only the archived attempt may display the old approval after this handover.
        if (attempt / "SUMMARY.md").is_file():
            (directory / "SUMMARY.md").unlink(missing_ok=True)
        return attempt.relative_to(directory).as_posix()
    except OSError as error:
        raise Blocked("Could not archive the previous task attempt") from error
