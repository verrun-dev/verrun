"""Read candidate diffs and format change, check and review evidence for the owner."""
import difflib
import re

from . import ui
from .verification import skips
from .core import read_manifest, safe_path, sha, writer_edits
from .intake import with_test_updates
from .progress import printable
from .providers import redact
from .rules import any_cut, findings_record, shown_finding


def changes(diff_text):
    """Files and line counts of a unified diff, read from its hunk headers: language-agnostic and exact."""
    files, current, old_left, new_left, previous = [], None, 0, 0, ""
    for line in diff_text.split("\n"):
        if old_left or new_left:
            if line.startswith("\\"):
                continue
            if line.startswith("+"):
                current["added"] += 1
                new_left -= 1
            elif line.startswith("-"):
                current["removed"] += 1
                old_left -= 1
            else:
                old_left, new_left = old_left - 1, new_left - 1
        elif (line in ("new file mode 100644", "deleted file mode 100644", "deleted file mode 100755")
              and (header := re.fullmatch(r"diff --git a/(.*) b/\1", previous))):
            # A change to an empty file may have only the Git header and no hunk.
            current = {"path": header[1], "added": 0, "removed": 0, "new": line.startswith("new")}
            if not current["new"]:
                current["deleted"] = True
            files.append(current)
        elif line.startswith("+++ ") and previous.startswith("--- "):
            new = previous[4:] == "/dev/null"
            name = (line[4:] if line[4:] != "/dev/null" else previous[4:]).split("\t")[0]
            path = re.sub(r"^[ab]/", "", name)
            if current and current["path"] == path and (current["new"] or current.get("deleted")):
                continue  # already counted the Git mode header
            current = {"path": path, "added": 0, "removed": 0, "new": new}
            if line[4:] == "/dev/null":
                current["deleted"] = True
            files.append(current)
        elif current and (match := re.match(r"@@ -\d+(?:,(\d+))? \+\d+(?:,(\d+))? @@", line)):
            old_left = int(match.group(1) or 1)
            new_left = int(match.group(2) or 1)
        previous = line
    return files


def changes_text(files, derived=None, *, colour=False):
    """The files the writers changed, then, per entry, the files a project command wrote under a line that names it."""
    derived = derived or {}
    every = [*files, *(item for items in derived.values() for item in items)]
    if not every:
        return ["no file changes"]
    total = (f"{len(every)} file{'s' * (len(every) != 1)}, +{sum(f['added'] for f in every)} "
             f"-{sum(f['removed'] for f in every)}")
    width = max(len(printable(f["path"])) for f in every)

    def row(f):
        name = printable(f["path"])
        shown = ui.path(name) if colour else name
        label = "  (deleted)" if f.get("deleted") else "  (new file)" if f["new"] else ""
        return shown + " " * (width - len(name)) + f"  +{f['added']} -{f['removed']}" + label

    return [total, *(row(f) for f in files),
            *(line for name, items in derived.items()
              for line in (f"Written by {printable(name)} (derived):", *("  " + row(f) for f in items)))]


def derived_groups(data):
    """The derived files of a candidate by the entry that wrote each, in path order."""
    groups = {}
    for path, name in sorted((data.get("derived") or {}).items()):
        groups.setdefault(name, []).append(path)
    return groups


def candidate_text(data, diff, *, colour=False):
    """changes_text of a candidate diff, with the derived files apart from the files the writers changed."""
    owners = data.get("derived") or {}
    files, derived = [], {}
    for item in changes(diff):
        if item["path"] in owners:
            derived.setdefault(owners[item["path"]], []).append(item)
        else:
            files.append(item)
    return changes_text(files, derived, colour=colour)


def candidate(flow):
    """The candidate diff and whether it is the verified one. None when nothing has been proposed yet."""
    data = flow.data
    if not writer_edits(data):
        return None
    if "exported_diff" in data and data.get("verified_candidate") == flow.candidate_hash():
        return {"verified": True, "diff": flow.read_artifact(data["exported_diff"])}
    return {"verified": False, "diff": flow.diff_text()}


def source_moved(flow):
    """Whether a file the candidate changes is no longer as in the approved baseline. The diff of a candidate that
    is not verified is made against the source of today, so its line counts would then not be the candidate's."""
    before = flow.data.get("baseline", {}).get("manifest", {})
    missing = {"kind": "M", "sha256": sha(b"")}
    return any(entry != before.get(name, missing)
               for name, entry in read_manifest(flow.root, flow.data.get("edits") or {})[1].items())


def measured_candidate(flow):
    """The candidate for a report, and why there is none to measure."""
    found = candidate(flow)
    if found and not found["verified"] and source_moved(flow):
        return None, "the source of these files changed after the baseline"
    return found, "no candidate yet"


def source_changes(before, after):
    """What differs between two source manifests, as (letter, path) in path order."""
    result = []
    for name in sorted(set(before) | set(after)):
        if name not in before:
            result.append(("A", name))
        elif name not in after or after[name]["kind"] == "M":
            if before[name]["kind"] != "M":
                result.append(("D", name))
        elif before[name] != after[name]:
            result.append(("M", name))
    return result


def latest_gates(data, candidate_hash):
    latest = {}
    for gate in data.get("gates", []):
        if gate.get("candidate") == candidate_hash:
            # Failure-only checks disappear when this candidate earns new evidence.
            for name in ("RED-IN-GREEN", "TEST INVENTORY"):
                if gate.get("evidence") != latest.get(name, {}).get("evidence"):
                    latest.pop(name, None)
            latest[gate["gate"]] = gate
    return latest


def outcome(gate):
    """passed, failed, or not run for a check that never started and says why."""
    return "passed" if gate["passed"] else "not run" if gate.get("reason") else "failed"


def gate_lines(gates):
    """One line per build check, with the per-file whitespace checks counted as one."""
    lines, whitespace = [], []
    for gate in gates:
        if gate["gate"].startswith("DIFF-"):
            whitespace.append(gate["passed"])
            continue
        tests = f" ({skips.summary(gate)})" if type(gate.get("tests")) is int else ""
        lines.append(f"{gate['gate']} {outcome(gate)}{tests}")
    if whitespace:
        lines.insert(0, f"whitespace {'passed' if all(whitespace) else 'failed'} ({len(whitespace)} files)")
    return lines


def returned_text(review):
    returned = review.get("returned_verdict")
    return f" (reviewer returned {returned}; every finding is a note)" if returned else ""


def note_lines(title, review):
    """The kept notes of a review, one indented line each: cleaned first, then redacted."""
    found = review.get("findings") or []
    if not found:
        return []
    clean = lambda text: redact("".join(c if c.isprintable() else "?" for c in str(text)))
    whole = [f"  cut texts are whole in {findings_record(review)} of the task's folder"] if any_cut(found) else []
    return [f"{title} ({len(found)}):", *("  - " + clean(shown_finding(item)) for item in found), *whole]


def review_lines(data, binding):
    """The final-approval lines about the reviews: the verdicts, what a reviewer returned, and the kept notes."""
    if binding.get("final_review_skipped") is True:
        return ["No model reviewed this candidate. Inspect the diff and test results before approving."]
    review, security = data["final_review"], data.get("security_final_review") or {}
    secured = "security_review" in binding
    line = f"Final review: {review['verdict']}" + returned_text(review)
    if secured:
        line += " · security review APPROVED" + returned_text(security)
    return [line, *note_lines("Notes from the final review", review),
            *(note_lines("Notes from the security review", security) if secured else [])]


def test_update_lines(root, updates, before_red=()):
    """Each approved change of existing test lines as a diff with its reason, whole: what is read is what is made.
    before_red: the changes the engine makes before RED, each said to be the test that must fail before the fix."""
    lines = []
    for number, item in enumerate(updates, start=1):
        before = safe_path(root, item["path"]).read_bytes().decode()
        after = with_test_updates(item["path"], before, [item])
        diff = list(difflib.unified_diff(before.split("\n"), after.split("\n"), n=3, lineterm=""))[2:]
        lines += [f"{number}. {item['path']}: {item['reason']}",
                  *("   " + "".join(c if c.isprintable() or c == "\t" else "?" for c in line) for line in diff)]
        if item in before_red:
            lines.append("   Made before RED: this changed test must fail before the fix, then pass with it.")
        elif item.get("phase") == "before_green":
            lines.append("   Made before GREEN, after any RED check.")
    return lines
