"""Are several finished tasks one complete delivery on the commit that is checked out?

Every task can have a valid delivery while the whole has none: a part was reverted, two branches were never built
together, or a shared file changed afterwards. This reads the evidence Verrun already keeps, runs the project's checks
on exactly this tree as verrun check does, and runs the owner's own acceptance file in a fresh clone. It calls no model
and changes no branch, task or approval. The acceptance directory is locked with the entry point.
A part that was never listed, or an input outside that directory, is not covered by this lock.
"""
import fcntl
import hashlib
import os
from pathlib import Path, PurePosixPath
import re
import sys
import tempfile

from . import __version__, check, commit, delivery, owner_files, progress
from .core import VerrunError, enumerate_source, require, safe_path
from .kernel.config_primitives import selected
from .kernel.fs import environment_path
from .providers import environment, run_process
from .quality import Quality
from .source_requirements import expected_files

VERSION = 1
TASK_ID = re.compile(r"F\d{3,}")
ORDINARY = ("100644", "100755")
EVIDENCE_ERRORS = (VerrunError, AttributeError, KeyError, TypeError, ValueError, OSError, IndexError)
SCOPE = "Only the listed tasks and the one acceptance file are checked. Files it imports are not locked."
ANSWERS = ("delivered", "contained", "present", "locked", "built", "accepted")


class Usage(VerrunError):
    """Incorrect arguments or checkout: exit code 2, no build or acceptance run."""


def usage(keys, path, *, managed=False):
    """Wrong use is told apart from an incomplete delivery before anything is read."""
    if not keys or not path and not (managed and path is None):
        raise Usage("check --together needs the task IDs and --acceptance FILE")
    for key in keys:
        if not TASK_ID.fullmatch(key):
            raise Usage(f"{key!r} is not a task ID such as F001")
    if len(set(keys)) != len(keys):
        raise Usage("A task is listed twice. List every part once, in the order they build on each other")
    if path is None:  # Only a managed order can opt out of a separate acceptance program.
        return
    pure = PurePosixPath(path)
    if (not path or "\\" in path or pure.is_absolute() or pure.as_posix() != path
            or environment_path(path)
            or any(part in ("", ".", "..", ".git") for part in path.split("/"))):
        raise Usage("--acceptance takes a path relative to the repository root, such as acceptance/whole.py")


def same(entry, kind_and_sha):
    """A manifest or expected entry against another one. None is absent; an unreadable entry ("M") matches nothing."""
    if entry is None or kind_and_sha is None:
        return entry is None and kind_and_sha is None
    return entry["kind"] != "M" and (entry["kind"], entry["sha256"]) == (kind_and_sha["kind"], kind_and_sha["sha256"])


def busy(local, key):
    """A controller holds this task now: its state is in dispute. Read-only: a shared lock on an existing file."""
    file = safe_path(local, key) / "lock"
    try:
        fd = os.open(file, os.O_RDONLY | os.O_NOFOLLOW)
    except FileNotFoundError:
        return False
    except OSError:
        return True
    try:
        fcntl.flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
        fcntl.flock(fd, fcntl.LOCK_UN)
        return False
    except OSError:
        return True
    finally:
        os.close(fd)


def delivered(make_flow, task):
    """The commit that proves this task, or None. Evidence that cannot be read is no evidence."""
    try:
        return delivery.verified_delivery(make_flow(task))
    except EVIDENCE_ERRORS:
        return None


def ancestor(root, older, newer):
    return commit.git(root, "merge-base", "--is-ancestor", older, newer, check=False, local_only=True).returncode == 0


def chain(root, parts):
    """Where a later part changes a file an earlier part changed, the later part must have started from the earlier
    result: the earlier tip is in its baseline commit and that baseline holds the earlier version. Approval time
    decides nothing. Returns the final expectation per file and the files whose order is ambiguous."""
    final, ambiguous = {}, {}
    for key, data, tip in parts:
        for path, entry in expected_files(data).items():
            if path in final:
                before, (earlier, earlier_tip) = final[path][1], final[path][0]
                if not (ancestor(root, earlier_tip, data["baseline"]["commit"])
                        and same(data["baseline"]["manifest"].get(path), before)):
                    ambiguous.setdefault(key, []).append(path)
            final[path] = (key, tip), entry
    return final, ambiguous


def _sha(data):
    return hashlib.sha256(data).hexdigest()


def content(root, head, parts):
    """Each approved file against HEAD. gone: an older version is back. deleted or mode: refused. changed: built on."""
    final, ambiguous = chain(root, parts)
    older = {}
    for _, data, _ in parts:
        for path, entry in expected_files(data).items():
            older.setdefault(path, []).append(data["baseline"]["manifest"].get(path))
            older[path].append(entry)
    found = {"gone": {}, "deleted": {}, "emptied": {}, "mode": {}, "changed_since": {}, "ambiguous": ambiguous}
    regular = [head[path][1] for path in final if path in head and head[path][0] in ORDINARY]
    blobs = commit.contents(root, regular, local_only=True)
    for path, ((key, _), entry) in sorted(final.items()):
        now = head.get(path)
        if entry is None:
            if now is not None:
                found["gone"].setdefault(key, []).append(path)
            continue
        if now is None:
            found["deleted"].setdefault(key, []).append(path)
        elif now[0] != commit.MODES.get(entry["kind"]):
            found["mode"].setdefault(key, []).append(path)
        else:
            current = {"kind": entry["kind"], "sha256": _sha(blobs[now[1]])}
            if same(entry, current):
                continue
            if not blobs[now[1]].strip():
                found["emptied"].setdefault(key, []).append(path)
                continue
            stale = any(same(old, current) for old in older[path][:-1] if old is not None)
            found["gone" if stale else "changed_since"].setdefault(key, []).append(path)
    return found


def entry_at(root, revision, path):
    """(mode, blob) of path in a commit, or None."""
    out = commit.git(root, "ls-tree", "-z", revision, "--", path, check=False, local_only=True)
    if out.returncode:
        return None
    line = out.stdout.split(b"\0")[0]
    if not line:
        return None
    meta, name = line.split(b"\t", 1)
    mode, _, blob = meta.decode().split()
    return (mode, blob) if os.fsdecode(name) == path else None


def acceptance_files(root, cfg, path, sha):
    """A directory tree ID locks every relative name, file mode and blob in the owner's check."""
    name = owner_files.anchor(path)
    identity = entry_at(root, sha, name)
    if identity and identity[0] == "040000" and name != path:
        entries = {name + "/" + rel: obj for rel, obj in commit.tree(root, identity[1], local_only=True).items()}
    else:
        entries = {name: identity} if identity else {}
    if path not in entries or not all(owner_files.ordinary(p, mode) for p, (mode, _) in entries.items()):
        raise Usage(f"{path} or a support file is not an ordinary file in the last commit "
                    "(absent, a link, a folder, a private path or a submodule)")
    sources = enumerate_source(root, cfg)[0]
    if any(p in sources or _in_workspace(cfg, p) for p in entries):
        raise Usage(f"{path} or a support file is in the workspace. Move the check outside [workspace]")
    locked = owner_files.snapshot(root, name, identity, entries)
    if not locked.matches(root):
        raise Usage(f"The acceptance check at {name} differs from the last commit. "
                    "Check file modes, untracked and ignored files too")
    return locked


def _in_workspace(cfg, path):
    """What a writer may read: selected() leaves out environment files, so the plain prefixes are asked too."""
    space = cfg["workspace"]
    return (selected(cfg, path) or path in space["files"]
            or any(path.startswith(prefix) for prefix in space["prefixes"]))


def built(root, cfg, local, cache):
    """verrun check on exactly this tree, with every required report present and clean."""
    found = check.run(root, cfg, local, cache, quiet=True)
    status = (found.get("verification_coverage") or {}).get("status")
    return bool(found.get("passed")) and status == "VERIFIED", status or "not run"


def accept(root, cfg, cache, sha, path, locked):
    """The owner's file on a fresh clone of the commit, as verrun check runs a check: same execution, the model-call
    allowlist of variables, a private home and temporary folder, the configured timeout. Its output is not kept."""
    quality = Quality(cfg, cache)
    with tempfile.TemporaryDirectory(prefix="verrun-together-") as folder:
        clone = Path(folder).resolve() / "clone"
        commit.git(root, "clone", "--quiet", "--no-local", "--no-checkout", "--template=", str(root), str(clone))
        commit.git(clone, "-c", "core.hooksPath=/dev/null", "checkout", "--quiet", "--detach", sha)
        file = safe_path(clone, path)
        # Checkout filters and line ending conversion can change even an identical Git blob.
        if not locked.matches(clone):
            return False, "not run: the checked-out acceptance files differ from the locked bytes"
        mode, _ = locked.entries[path]
        argv = [str(file)] if mode == "100755" else [sys.executable, "-B", str(file)]
        env = environment()
        with quality.execution.scratch("verrun-together-") as scratch:
            (scratch / "home").mkdir(mode=0o700)
            (scratch / "tmp").mkdir(mode=0o700)
            env.update(HOME=str(scratch / "home"), TMPDIR=str(scratch / "tmp"), PYTHONNOUSERSITE="1",
                       PYTHONDONTWRITEBYTECODE="1")
            settings = cfg["verrun"]
            try:
                done = quality.execution.run([*argv, str(clone)], clone, runner=run_process, env=env,
                                             label="acceptance", timeout=settings["timeout_seconds"],
                                             heartbeat=settings["heartbeat_seconds"], progress=False,
                                             quiescent=True)
            except (VerrunError, OSError) as error:
                return False, f"did not finish ({type(error).__name__})"
        if not locked.matches(clone):
            return False, "the acceptance check or its support files changed during execution"
    return done.code == 0, f"exit code {done.code}"


def deliveries(cfg, make_flow, keys):
    return {key: delivered(make_flow, cfg["tasks"][key]) if key in cfg["tasks"] else None for key in keys}


def run(root, cfg, local, cache, keys, path, make_flow, *, managed=False):
    """keys: the parts in the order they build on each other. make_flow: a read-only flow for one task."""
    keys = list(keys)
    usage(keys, path, managed=managed)
    ready = delivery.readiness(root, cfg)
    if ready["state"] != delivery.READY:
        details = (ready["blockers"] or {}).get("files", [])[:3] or [ready["reason"] or "no commit"]
        raise Usage("The answer is about a commit. Commit or set aside your changes first: " + ", ".join(details))
    sha = ready["commit"]
    locked = acceptance_files(root, cfg, path, sha) if path else None
    disputed = [key for key in keys if key in cfg["tasks"] and busy(local, key)]
    require(not disputed, f"{', '.join(disputed)} is held by a running controller. Ask again when it has stopped")
    head = commit.tree(root, sha, local_only=True)
    tips = deliveries(cfg, make_flow, keys)
    unknown = [key for key in keys if key not in cfg["tasks"]]
    parts = [(key, make_flow(cfg["tasks"][key]).data, tips[key]) for key in keys if tips[key]]
    outside = [key for key, _, tip in parts if not ancestor(root, tip, sha)]
    found = content(root, head, parts)
    late = [key for key, data, _ in parts
            if locked and entry_at(root, data["baseline"]["commit"], locked.anchor) != locked.identity]
    answers = dict.fromkeys(ANSWERS)
    answers.update(delivered=all(tips.values()), contained=not outside,
                   present=not any(found[name] for name in ("gone", "deleted", "emptied", "mode", "ambiguous")),
                   locked=not late if locked else None)

    def ensure_unchanged():
        after = delivery.readiness(root, cfg)
        require(after["state"] == delivery.READY
                and (after["commit"], after["fingerprint"]) == (sha, ready["fingerprint"])
                and not any(busy(local, key) for key in keys if key in cfg["tasks"])
                and deliveries(cfg, make_flow, keys) == tips and (not locked or locked.matches(root)),
                "The source, the acceptance files, the commit or a task branch changed during the check. Nothing is answered")

    coverage, said = None, "not run: an earlier answer is no"
    required = ANSWERS if locked else ("delivered", "contained", "present", "built")
    if all(answers[name] for name in required if name not in ("built", "accepted")):
        answers["built"], coverage = built(root, cfg, local, cache)
        said = "not run: the checks did not pass with verified reports"
        if locked and answers["built"]:
            ensure_unchanged()
            answers["accepted"], said = accept(root, cfg, cache, sha, path, locked)
    ensure_unchanged()
    scope = (SCOPE if not locked or len(locked.entries) == 1 else
             f"Only the listed tasks and {len(locked.entries)} files under {locked.anchor}/ are checked. "
             "Imports outside that directory are not locked.")
    if not locked:
        scope = "Pinned parts and project checks only. No separate acceptance file was requested."
        said = "not requested"
    labels = {key: label for key, data, _ in parts if (label := commit.strictness_receipt(data))}
    return {"version": VERSION, "engine": __version__, "commit": sha, "scope": scope, "parts": tips,
            **({"strictness": labels} if labels else {}),
            "unregistered": unknown, "not_contained": outside, **found, "coverage": coverage, "acceptance": path,
            "built_by": "verrun check" if answers["built"] is not None else None,
            "changed_after": late, "acceptance_result": said, "answers": answers,
            "complete": all(answers[name] is True for name in required)}


def text(found):
    """The answer for a person. Every name in it is a task ID, a path the owner typed or one Git listed."""
    answers, short = found["answers"], found["commit"][:12]
    listed = lambda groups: "; ".join(f"{key}: {', '.join(paths)}" for key, paths in groups.items())
    missing = [key for key, tip in found["parts"].items() if not tip]
    problems = [f"{label} · {listed(found[name])}" for name, label in (
        ("gone", "an older version is back"), ("deleted", "deleted"), ("mode", "the file mode changed"),
        ("emptied", "emptied"),
        ("ambiguous", "changed by a part that did not start from the earlier result")) if found[name]]
    rows = [
        ("Parts", answers["delivered"], f"{len(found['parts']) - len(missing)} of {len(found['parts'])} have a valid "
         "delivery" + (f" · not {', '.join(missing)}" if missing else "")
         + (f" · not registered: {', '.join(found['unregistered'])}" if found["unregistered"] else "")),
        ("History", answers["contained"], "every delivery is in this commit's history" if answers["contained"] else
         f"not in this commit's history: {', '.join(found['not_contained'])}"),
        ("Content", answers["present"], "; ".join(problems) if problems else "no missing or reverted files detected"
         + (f" · changed since: {listed(found['changed_since'])}" if found["changed_since"] else "")),
        ("Locked", answers["locked"], f"{found['acceptance']} and its support files match every part's baseline"
         if answers["locked"] else f"{found['acceptance']} or its support files differ in the baseline of {', '.join(found['changed_after'])}"),
        ("Build", answers["built"], "verrun check passed on exactly this tree with verified reports" if answers["built"]
         else "not run" if answers["built"] is None else f"the checks did not pass with verified reports · {found['coverage']}"),
        ("Accepted", answers["accepted"], f"{found['acceptance']} passed in a fresh clone" if answers["accepted"]
         else found["acceptance_result"])]
    if found["acceptance"] is None:
        rows = [row for row in rows if row[0] not in ("Locked", "Accepted")]
    mark = lambda ok: "yes" if ok else "-  " if ok is None else "NO "
    end = (f"COMPLETE · the {len(found['parts'])} listed parts are one delivery on {short}. Nothing was merged, pushed "
           "or approved." if found["complete"] else f"NOT COMPLETE · {short} does not hold the listed delivery. "
           "Nothing was changed.")
    lines = [*(f"  {name:<10}{mark(ok):<4}{line}" for name, ok, line in rows),
             *(f"  {key} strictness: {label['claim']} (chosen {label['profile']})"
               for key, label in found.get("strictness", {}).items()), "", found["scope"], end]
    return "\n".join(progress.printable(line) for line in lines)  # a path can hold control characters
