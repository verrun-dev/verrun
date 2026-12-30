"""The approved candidate as one local commit on a branch of its own, for the owner to merge.

The commit is the approved baseline commit plus the candidate's files, built in a temporary index. The
working tree, the owner's index and the IDE worktree are neither read nor written, so nothing unrelated
can come along. Nothing is merged or pushed. No model is called and nothing is built: that the commit is
the candidate the build checks ran on is proved by its hashes, not by running them again.

This module is part of the guarded import closure because reverify relies on commit comparison.
"""
import hashlib
import os
import re
import signal
import subprocess
import tempfile
import textwrap
from pathlib import Path

from .core import Blocked, VerrunError, git_environment, identity, now, require, selected, writer_edits
from .progress import cut_command
from .policy import task_receipt
from .policy.candidate import OWNER, candidate_digest, deleted_files
from .verification import skips


ATTRIBUTION = "Co-Authored-By: Verified Run <noreply@verrun.dev>"
EXCEPTION_NOTE = "Code review remains UNVERIFIED. The terminal owner accepted the external evidence gap."

TYPES = {"feature": "feat", "improvement": "feat", "bug": "fix", "security": "fix", "refactor": "refactor",
         "docs": "docs"}
MODES = {"F": "100644", "X": "100755", "L": "120000"}  # a manifest entry's kind as Git stores it


def git(root, *args, data=None, index=None, check=True, local_only=False, signing=False):
    """Git with the owner's own identity and configuration, and never a prompt."""
    environment = git_environment()
    if local_only:
        environment.update(GIT_NO_LAZY_FETCH="1", GIT_ALLOW_PROTOCOL="", GIT_NO_REPLACE_OBJECTS="1")
    if index:
        environment["GIT_INDEX_FILE"] = str(index)
    command = ["git", "--literal-pathspecs", "-c", "core.fsmonitor=false", *args]
    if signing:
        done = _sign(root, command, environment, data)
    else:
        done = subprocess.run(command, cwd=root, env=environment, input=data, timeout=60, capture_output=True)
    if check and done.returncode:
        raise Blocked(f"git {args[0]} failed: {os.fsdecode(done.stderr).strip()}")
    return done


def text(root, *args, **options):
    return os.fsdecode(git(root, *args, **options).stdout).strip()


def _sign(root, command, environment, data):
    """A signing agent may already have the key. Never let a helper take over the owner's terminal."""
    environment.update(SSH_ASKPASS_REQUIRE="never", GPG_TTY=os.devnull)
    with subprocess.Popen(command, cwd=root, env=environment, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE, start_new_session=True) as process:
        try:
            stdout, stderr = process.communicate(data, timeout=30)
        except BaseException:
            # The signer can outlive Git and keep its pipes open on timeout or Ctrl-C.
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            process.wait()
            raise
        return subprocess.CompletedProcess(command, process.returncode, stdout, stderr)


def preference(root, key, default):
    """Let Git resolve config precedence, includes and boolean spellings. Fail closed on bad config."""
    result = git(root, "config", "--type=bool", "--get", key, check=False, local_only=True)
    if result.returncode == 1 and not result.stderr and not result.stdout:
        return default
    require(result.returncode == 0 and result.stdout.strip() in (b"true", b"false"),
            f"Cannot read Git setting {key}. Check git config --get {key} and set a valid boolean.",
            code="git_config")
    return result.stdout.strip() == b"true"


def credit(root):
    return [ATTRIBUTION] if preference(root, "verrun.coAuthor", True) else []


def commit_tree(root, tree, base, message, *, retry):
    """Only a successful commit-tree may be published. Never retry a signature failure unsigned."""
    sign = preference(root, "commit.gpgSign", False)
    args = ["commit-tree", tree, "-p", base]
    if not sign:
        return text(root, *args, data=message.encode(), local_only=True)
    hint = ("Git signing is enabled (commit.gpgSign). No branch was updated. "
            "Check git config --get user.signingKey and your signing program, unlock the key in your agent, "
            f"then {retry}.")
    try:
        result = git(root, *args, "-S", data=message.encode(), check=False, local_only=True, signing=True)
    except subprocess.TimeoutExpired as exc:
        raise Blocked(f"Signing timed out. {hint}", code="git_signing") from exc
    require(result.returncode == 0, f"Git could not sign the commit. {hint}", code="git_signing")
    return os.fsdecode(result.stdout).strip()


def branch(task_id):
    return f"verrun/{task_id}"


def exists(root, sha):
    """Whether this commit is in the repository. A read-only lookup; the caller has checked that sha is hexadecimal,
    and it goes to Git as one argument. A Git that cannot answer is a no."""
    try:
        return git(root, "cat-file", "-e", sha + "^{commit}", check=False).returncode == 0
    except (subprocess.TimeoutExpired, OSError):
        return False


def record(flow, made):
    """Note in the task state that the engine made this commit."""
    flow.data["engine_commit"] = {"sha": made, "at": now()}
    if label := strictness_receipt(flow.data):
        flow.data["engine_commit"]["strictness"] = label
    flow.state.save()


def fingerprint(manifest):
    """The source fingerprint of a stored manifest, as core.read_manifest computes it from the files."""
    digest = hashlib.sha256()
    for name in sorted(manifest, key=os.fsencode):
        digest.update(os.fsencode(name) + b"\0" + manifest[name]["kind"].encode()
                      + bytes.fromhex(manifest[name]["sha256"]))
    return digest.hexdigest()


def uncommitted(root, cfg, baseline):
    """Source files of the approved baseline that the baseline commit does not hold in that form.

    The build checks ran on the owner's working tree as it was. Only when that was the commit itself is
    "the baseline commit plus the candidate" the thing they verified.
    """
    committed = tree(root, baseline["commit"])
    manifest = baseline["manifest"]
    names = [name for name in committed if selected(cfg, name) and name not in manifest]
    return sorted(names + manifest_differences(root, committed, manifest))


def tree(root, sha, *, local_only=False):
    entries = {}
    for line in git(root, "ls-tree", "-r", "-z", sha, local_only=local_only).stdout.split(b"\0"):
        if line:
            entry, name = line.split(b"\t", 1)
            mode, _, blob = entry.decode().split()
            entries[os.fsdecode(name)] = (mode, blob)
    return entries


def manifest_differences(root, committed, manifest, *, local_only=False):
    compared, differences = [], []
    for name, entry in manifest.items():
        mode = committed.get(name, (None, None))[0]
        if mode != MODES.get(entry["kind"]):
            differences.append(name)
        elif mode is not None:
            compared.append(name)
    blobs = contents(root, [committed[name][1] for name in compared], local_only=local_only)
    differences += [name for name in compared
                    if hashlib.sha256(blobs[committed[name][1]]).hexdigest() != manifest[name]["sha256"]]
    return sorted(differences)


def contents(root, blobs, *, local_only=False):
    """The content of each of these blobs, read by one Git process."""
    blobs = list(dict.fromkeys(blobs))
    if not blobs:
        return {}
    out = git(root, "cat-file", "--batch", data="".join(f"{blob}\n" for blob in blobs).encode(),
              local_only=local_only).stdout
    found, at = {}, 0
    for blob in blobs:
        end = out.find(b"\n", at)  # "<object> blob <size>", then the content and a newline
        fields = out[at:end].split()
        require(end >= 0 and len(fields) == 3 and fields[:2] == [blob.encode(), b"blob"] and fields[2].isdigit(),
                f"Git blob {blob} is unavailable")
        size = int(fields[2])
        require(out[end + 1 + size:end + 2 + size] == b"\n", f"Git blob {blob} is incomplete")
        found[blob] = out[end + 1:end + 1 + size]
        at = end + 2 + size
    return found


def holds(root, made, base, edits, deleted=frozenset()):
    """True when this commit is the baseline commit plus exactly the candidate's files, and nothing else."""
    if commit_parents(root, made) != [base]:
        return False
    original = tree(root, base, local_only=True)
    checked = tree(root, made, local_only=True)
    return not any(tree_differences(root, original, checked, edits, deleted))


def commit_parents(root, sha):
    """Use the actual commit header, independent of shallow boundaries and replace refs."""
    header = git(root, "cat-file", "commit", sha, local_only=True).stdout.partition(b"\n\n")[0]
    return [line[7:].decode() for line in header.split(b"\n") if line.startswith(b"parent ")]


def local_commit(root, prefix):
    """Resolve a hexadecimal object ID without using ref names, replacements or the network."""
    require(re.fullmatch(r"[0-9a-fA-F]{4,64}", prefix), "Use a hexadecimal commit ID of at least four characters")
    found = git(root, "rev-parse", f"--disambiguate={prefix.lower()}", local_only=True).stdout.decode().splitlines()
    require(found, "Commit ID is unavailable locally")
    require(len(found) == 1, "Commit ID is ambiguous. Use the full ID")
    sha = found[0]
    kind = git(root, "cat-file", "-t", sha, local_only=True).stdout.strip()
    require(kind == b"commit", "Object ID does not name a commit")
    return sha


def green_records(data, candidate):
    """Return one passing GREEN batch for the saved candidate, if recorded."""
    if data.get("verified_candidate") != candidate:
        return []
    batches = {}
    for record in data.get("gates", []):
        batches.setdefault(record.get("evidence"), []).append(record)
    # A reused checkpoint may have no entry in the current gate history.
    checkpoints = [entry["records"] for entry in data.get("quality_checkpoints", {}).values()
                   if entry.get("policy_hash") == data.get("policy_hash")]
    for batch in reversed([*checkpoints, *batches.values()]):
        folder = batch[0].get("evidence") if batch else None
        if (isinstance(folder, str) and folder.startswith("green-evidence-")
                and all(r.get("passed") is True and r.get("candidate") == candidate
                        and r.get("evidence") == folder for r in batch)):
            return batch
    return []


def strictness_receipt(data, cfg=None, *, read_artifact=None):
    """Read only a passing GREEN batch for the exact candidate when describing the approved profile."""
    return task_receipt.label(data, green_records, cfg, read_artifact=read_artifact)


def candidate_evidence(data, candidate):
    """Summarize saved GREEN and decisions for the candidate being compared."""
    green = green_records(data, candidate)
    compared = any(r.get("baseline_inventory") for r in green)
    counted = [r for r in green if type(r.get("tests")) is int and r["tests"] > 0
               and not r.get("missing") and not r.get("reason")
               and skips.consistent(r, allow_skipped=compared)]
    skipped = sum(r.get("skipped", 0) for r in counted)
    tests = sum(r["tests"] for r in counted) - skipped
    base = data["baseline"]
    binding = {"baseline_commit": base["commit"], "source_fingerprint": base["fingerprint"], "diff_hash": candidate}
    final = data.get("approvals", {}).get("final", {}).get("binding", {})
    review = data.get("final_review", {})
    review_binding = review.get("binding", {})
    verdict = review.get("verdict") if all(review_binding.get(k) == v for k, v in binding.items()) else None
    approved = (data.get("stage") == "COMPLETED" and final.get("tested") == candidate
                and all(final.get(k) == v for k, v in binding.items()))
    if approved and not review and task_receipt.skipped_review(data["approvals"]["final"]):
        verdict = "SKIPPED"
    return {"green": "recorded" if green else "not_recorded", "tests": tests,
            **({"skipped": skipped} if skipped else {}),
            "final_review": verdict, "final_approval": "recorded" if approved else "not_recorded"}


def compare(root, data, prefix):
    """Compare one local commit against the saved baseline plus edits."""
    result = {"task": data.get("task_id"), "commit": None, "candidate": None, "content": "unknown",
              "green": "unknown", "tests": 0, "final_review": None, "final_approval": "unknown", "differences": []}
    try:
        sha = result["commit"] = local_commit(root, prefix)
        edits = data.get("edits")
        require(edits, "There is no saved candidate to compare")
        base = data["baseline"]
        manifest = base["manifest"]
        require(re.fullmatch(r"(?:[0-9a-f]{40}|[0-9a-f]{64})", base["commit"])
                and manifest and fingerprint(manifest) == base["fingerprint"], "The saved baseline is incomplete")
        candidate = candidate_digest(data)
        result.update(candidate=candidate, **candidate_evidence(data, candidate))
        original = tree(root, base["commit"], local_only=True)
        require(all(entry["kind"] in {*MODES, "M"} for entry in manifest.values()),
                "The saved baseline contains an unsupported file type")
        off_commit = manifest_differences(root, original, manifest, local_only=True)
        if off_commit:
            result["differences"] = [{"path": name, "reason": "baseline differs from saved source"} for name in off_commit]
            raise Blocked("The saved source did not match its baseline commit")
        parents = commit_parents(root, sha)
        checked = tree(root, sha, local_only=True)
        differences = result["differences"]
        if parents != [base["commit"]]:
            differences.append({"path": None, "reason": "commit does not have the saved baseline as its only parent"})
        differences.extend(tree_differences(root, original, checked, edits, deleted_files(data)))
        result["content"] = "different" if differences else "match"
        if not differences and (label := strictness_receipt(data)):
            result["strictness"] = label
    except Blocked as error:
        result["reason"] = str(error)
    except (AttributeError, KeyError, TypeError, ValueError):
        result["reason"] = "The saved candidate or local Git data is incomplete or invalid"
    except (OSError, subprocess.SubprocessError):
        result["reason"] = "The saved candidate or local Git objects could not be read"
    return result


def tree_differences(root, original, checked, edits, deleted=frozenset()):
    blobs = contents(root, [checked[name][1] for name in edits if name in checked and name not in deleted
                            and checked[name][0] in ("100644", "100755")], local_only=True)
    for name in sorted(original.keys() | checked.keys() | edits.keys()):
        if name not in edits:
            if original.get(name) != checked.get(name):
                yield {"path": name, "reason": "change outside the saved candidate"}
            continue
        mode, blob = checked.get(name, (None, None))
        baseline_mode = original.get(name, (None, None))[0]
        if name in deleted:
            if baseline_mode not in ("100644", "100755") or edits[name] != "":
                yield {"path": name, "reason": "invalid deletion in the saved candidate"}
            elif mode is not None:
                yield {"path": name, "reason": "deleted candidate file is still present"}
            continue
        expected = "100755" if baseline_mode == "100755" else "100644"
        if mode is None:
            yield {"path": name, "reason": "candidate file is missing"}
        elif mode != expected:
            yield {"path": name, "reason": "file mode or type differs"}
        elif blobs[blob] != edits[name].encode():
            yield {"path": name, "reason": "file content differs"}


def trailer(candidate):
    return f"Verrun-Candidate: {candidate}"


def recorded(root, candidate):
    """The newest commit that names this candidate in its message and the branches it is in, or None."""
    found = text(root, "log", "--all", "-1", "--format=%H", "--fixed-strings", f"--grep={trailer(candidate)}")
    if not found:
        return None
    listed = text(root, "branch", "--all", "--contains", found, "--format=%(refname:short) %(symref)")
    # A symbolic ref such as origin/HEAD has a non-empty symref, so its line has two fields and is left out.
    return found, [line.split()[0] for line in listed.splitlines() if len(line.split()) == 1]


def differing(edits, manifest, deleted=frozenset()):
    """Edited files that differ from the baseline, including deletion of an empty file."""
    return sorted(name for name, content in edits.items()
                  if name in deleted or manifest.get(name, {}).get("kind", "M") == "M"  # not there in the baseline
                  or hashlib.sha256(content.encode()).hexdigest() != manifest[name]["sha256"])


def header(kind, names, title, room=72, project="", *, rules=None):
    """type(scope): title, from the kind of task and the one top-level folder its files are in, if it is one.
    A folder named after the project, as shop-dsl in the project shop, gives the scope dsl. A project with its
    code straight under src has no module to name, so it gets no scope. When the project file rules are given and
    every file is a test file, the type is test, whatever the kind."""
    areas = {name.split("/", 1)[0] for name in names if "/" in name}
    scope = areas.pop().removeprefix(project + "-") if len(areas) == 1 else ""
    only_tests = rules is not None and bool(names) and all(rules.category(name) == "test" for name in names)
    start = ("test" if only_tests else TYPES.get(kind, "chore")) + (
        f"({scope})" if scope and scope != "src" else "") + ": "
    if len(start + title) > room:
        title = title[:room - len(start) - 1].rsplit(" ", 1)[0] + "…"
    return start + title


def blocker_summary(blockers, *, limit=5):
    """Short plain-language reason naming exact blocking files or branch state."""
    parts = []
    if blockers.get("unborn_head"):
        parts.append("no initial commit exists yet")
    files = blockers.get("files") or []
    if files:
        if limit is None or len(files) <= limit:
            shown = ", ".join(files)
        else:
            shown = ", ".join(files[:limit]) + f" and {len(files) - limit} more"
        parts.append(f"uncommitted or untracked workspace files ({shown})")
    if conflict := blockers.get("branch_conflict"):
        parts.append(f"branch {conflict} already exists")
    return "; ".join(parts)


def patch_status(root, data):
    """Classify a candidate patch against working tree and Git index: unapplied, applied, staged or partial."""
    edits = data.get("edits") or {}
    manifest = (data.get("baseline") or {}).get("manifest") or {}
    deleted = deleted_files(data)
    changed = differing(edits, manifest, deleted)
    if not changed:
        return "unapplied"
    index_entries = {}
    done = git(root, "ls-files", "--stage", "-z", "--", *changed, check=False)
    if done.returncode == 0:
        for raw in done.stdout.split(b"\0"):
            if b"\t" not in raw:
                continue
            meta, name = raw.split(b"\t", 1)
            fields = meta.decode(errors="replace").split()
            if len(fields) >= 2:
                index_entries[os.fsdecode(name)] = fields[1]
    blobs = contents(root, [index_entries[name] for name in changed if name in index_entries and name not in deleted],
                     local_only=True)
    disk_candidate, disk_baseline, idx_candidate = [], [], []
    for name in changed:
        expected = edits[name].encode()
        path = Path(root) / name
        on_disk = path.read_bytes() if (not path.is_symlink() and path.is_file()) else None
        disk_sha = hashlib.sha256(on_disk).hexdigest() if on_disk is not None else None
        base_entry = manifest.get(name) or {}
        if name in deleted:
            disk_candidate.append(not os.path.lexists(path))
            idx_candidate.append(done.returncode == 0 and name not in index_entries)
            disk_baseline.append(disk_sha == base_entry.get("sha256") and on_disk is not None)
            continue
        disk_candidate.append(on_disk == expected)
        if base_entry.get("kind", "M") == "M":
            disk_baseline.append(not os.path.lexists(path))
        else:
            disk_baseline.append(disk_sha == base_entry.get("sha256"))
        blob = index_entries.get(name)
        idx_candidate.append(blob is not None and blobs.get(blob) == expected)
    if all(disk_candidate) and all(idx_candidate):
        return "staged"
    if all(disk_candidate):
        return "applied"
    if all(disk_baseline) and not any(idx_candidate):
        return "unapplied"
    return "partial"


def delivery_state(flow):
    """Unified commit/patch assessment shared by approve, status and commit."""
    data, key = flow.data, flow.task["id"]
    made = recorded(flow.root, flow.candidate_hash())
    if made:
        return {"state": "committed", "sha": made[0], "branches": made[1]}
    try:
        existing = available(flow)
    except Blocked as error:
        diff_path = (flow.state.directory / "candidate.diff").relative_to(flow.root).as_posix()
        return {"state": "patch", "reason": str(error), "patch": patch_status(flow.root, data),
                "diff_path": diff_path}
    if existing:
        return {"state": "committed", "sha": existing, "branches": [branch(key)]}
    return {"state": "committable", "branch": branch(key)}


def patch_next_step(info):
    """One working command and explanation when a local branch commit is unavailable."""
    patch, diff_path = info.get("patch"), info.get("diff_path")
    if patch == "staged":
        return "The candidate patch is already applied and staged in Git.", ["git diff --cached"]
    if patch == "applied":
        return "The candidate patch is already applied in your working tree.", ["git diff"]
    if patch == "partial":
        return "The candidate patch is partially applied in your working tree.", ["git diff HEAD"]
    reason = info.get("reason")
    text_msg = f"A local branch commit is unavailable ({reason}). Apply the verified patch instead." if reason else \
        "Apply the verified patch instead."
    return text_msg, [f"git apply {diff_path}"]


def available(flow):
    """Whether this task's candidate can become a commit of its own. Reads Git and changes nothing.

    Returns the commit that already holds the candidate on the task's branch, or None when the branch is
    free. Raises Blocked when the commit must not be made.
    """
    root, base, name = flow.root, flow.data["baseline"], branch(flow.task["id"])
    require(git(root, "cat-file", "-e", base["commit"] + "^{commit}", check=False).returncode == 0,
            f"The approved baseline commit {base['commit'][:10]} is no longer in this repository")
    changed = uncommitted(root, flow.cfg, base)
    require(not changed, "The approved baseline held source files that were not committed ("
            + ", ".join(changed[:5]) + (f" and {len(changed) - 5} more" if len(changed) > 5 else "")
            + "), so the baseline commit plus the candidate is not what the build checks ran on")
    tip = git(root, "rev-parse", "--verify", "--quiet", f"refs/heads/{name}", check=False)
    if tip.returncode == 0:
        # Its tip must be the candidate and nothing more: a commit added on top was never verified.
        made = os.fsdecode(tip.stdout).strip()
        require(holds(root, made, base["commit"], flow.data["edits"], deleted_files(flow.data)),
                f"The branch {name} already exists and is not exactly this candidate on the approved baseline. "
                "It is left as it is: rename or delete it yourself, then run the command again")
        return made
    elsewhere = recorded(root, flow.candidate_hash())
    if elsewhere:
        raise Blocked(f"This candidate is already committed as {elsewhere[0][:10]}"
                      + (f", which is in {', '.join(elsewhere[1])}" if elsewhere[1] else "")
                      + ". No branch was created")
    return None


def position(root, base, names, name):
    """Where HEAD is compared with the approved baseline, and so what bringing the commit in will take."""
    if text(root, "rev-parse", "HEAD") == base:
        return f"HEAD is the approved baseline: git merge --ff-only {name} brings the commit in."
    if git(root, "merge-base", "--is-ancestor", base, "HEAD", check=False).returncode:
        return (f"The approved baseline {base[:10]} is not in the history of HEAD. The branch holds exactly what "
                "was verified; where it goes from there is yours to decide.")
    ahead = int(text(root, "rev-list", "--count", f"{base}..HEAD"))
    start = f"HEAD is {ahead} commit{'s' * (ahead > 1)} past the approved baseline"
    touched = text(root, "diff", "--name-only", base, "HEAD", "--", *names).splitlines()
    if touched:
        return (f"{start}, and they change files the candidate changes: {', '.join(touched)}. The branch holds "
                f"exactly what was verified; git merge {name} is yours to resolve and test.")
    return (f"{start}; none of them changes a file of the candidate. git merge {name} brings the commit in. "
            "The two together have not been built.")


def plan(flow, first=None):
    """Everything about the commit, decided and checked before anything is written."""
    data, key = flow.data, flow.task["id"]
    require(data["stage"] == "COMPLETED", f"{key} has no final approval yet, and only an approved candidate is "
                                          "committed")
    flow.prepare()  # the archived final approval still names the stored candidate and its exported diff
    base, binding, candidate = data["baseline"], data["approvals"]["final"]["binding"], flow.candidate_hash()
    require(writer_edits(data) and binding["diff_hash"] == binding["tested"] == data.get("verified_candidate") == candidate
            and binding["exported_diff"] == data["exported_diff"]["sha256"]
            and binding["baseline_commit"] == base["commit"]
            and binding["source_fingerprint"] == base["fingerprint"] == fingerprint(base["manifest"]),
            "The stored candidate is not the one the final approval names")
    require(first is None or (first.strip() and "\n" not in first.strip()), "--message is the first line: one line")
    title = data.get("refinement", {}).get("title")
    require(title or first, "This task has no saved refinement title. Pass --message to set the commit subject")
    name, existing = branch(key), available(flow)
    deleted = deleted_files(data)
    files = differing(data["edits"], base["manifest"], deleted)
    summary = f"Verrun task {key} ({flow.pipeline})"
    if title:
        summary += f": {title}"
    approval = data["approvals"]["final"]
    proof = "The exact candidate that passed the build checks and the independent final review. "
    if binding.get("final_review_skipped"):
        require(task_receipt.skipped_review(approval) and not data.get("final_review"),
                "A candidate without final review needs the owner's personal final approval")
        proof = "The exact candidate that passed the build checks. Model final review was skipped. "
    label = strictness_receipt(data)
    actor = approval.get("actor", OWNER)  # an approval stored before actors were recorded was a person's
    by = "the owner" if actor == OWNER else f"an automatic run ({cut_command(actor.removeprefix('automatic · '))})"
    exception = (data.get("final_review") or {}).get("verdict") == "UNVERIFIED"
    if exception or approval.get("exception") == "external_evidence":
        require(exception and actor == OWNER and approval.get("exception") == "external_evidence"
                and approval.get("review_verdict") == "UNVERIFIED" and not binding.get("final_review_skipped"),
                "A missing external check requires an explicit owner decision", code="review_evidence")
        # Rebuild the binding, including the registered findings, even for a retried local commit.
        require(flow.has_approval("final"), "Owner decision is stale", code="review_evidence")
    message = "\n".join([
        first.strip() if first else header(flow.task.get("kind"), files, title, project=flow.cfg.get("project") or "",
                                           rules=flow.cfg["file_rules"]), "",
        textwrap.fill(summary, 72), "",
        EXCEPTION_NOTE if exception else textwrap.fill(proof + f"Final approval by {by}: {approval['at']}.", 72, break_long_words=False,
                      break_on_hyphens=False), "",
        *(f"Derived by {entry}: " + ", ".join(repr(path) for path, name in sorted(data.get("derived", {}).items())
                                               if name == entry) + "\n"
          for entry in dict.fromkeys(data.get("derived", {}).values())),
        *([f"Verrun-Strictness: {label['claim']} (chosen {label['profile']})"] if label else []),
        *credit(flow.root), f"Verrun-Task: {key}", trailer(candidate), ""])
    return {"task": key, "branch": name, "base": base["commit"], "edits": data["edits"], "files": files,
            "deleted": deleted, "message": message, "existing": existing,
            "position": position(flow.root, base["commit"], sorted(data["edits"]), name)}


def create(root, planned):
    """Write the commit and the branch. Returns the new commit. No file, index or other branch is touched."""
    base, edits = planned["base"], planned["edits"]
    deleted = planned.get("deleted", frozenset())
    require(all(edits.get(name) == "" for name in deleted), "Invalid candidate deletion")
    with tempfile.TemporaryDirectory(prefix="verrun-index-") as temporary:
        index = Path(temporary) / "index"
        git(root, "read-tree", base, index=index)
        for name, content in sorted(edits.items()):
            if name in deleted:
                git(root, "update-index", "--force-remove", "--", name, index=index)
                continue
            blob = text(root, "hash-object", "-w", "--no-filters", "--stdin", data=content.encode())
            listed = text(root, "ls-files", "--stage", "--", name, index=index).split()
            git(root, "update-index", "--add", "--cacheinfo", f"{listed[0] if listed else '100644'},{blob},{name}",
                index=index)
        tree = text(root, "write-tree", index=index)
    retry = f"run verrun commit {planned['task']}" if planned.get("task") else "retry the commit"
    made = commit_tree(root, tree, base, planned["message"], retry=retry)
    require(holds(root, made, base, edits, deleted), "The commit would not be exactly the candidate. Nothing was created")
    # The empty old value makes this fail, and change nothing, if the branch has appeared in the meantime.
    git(root, "update-ref", f"refs/heads/{planned['branch']}", made, "")
    return made
