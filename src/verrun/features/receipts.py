"""Checkout-local feature history. These snapshots are for people, never input to a gate or a Git operation."""
import json
import re

from ..cli import cli
from ..core import TRANSITIONS, Blocked, atomic_write, require, safe_path, write_json
from ..kernel import json_sha
from ..log_safety import diagnostic_line, read_regular
from ..markdown_text import literal

KEY = re.compile(r"feature-[0-9a-f]{12}")
REVISION = re.compile(r"(?:[0-9a-f]{40}|[0-9a-f]{64})")
ERRORS = (Blocked, OSError, ValueError, KeyError, IndexError, TypeError, AttributeError, RecursionError, OverflowError)
STAGES = ("RUNNING", "PAUSED", "RETURNING", "COMPLETED")
BUILD_ACTIVITY = {"BUILD_PERMISSION": "waiting for build permission in the original terminal",
                  "BUILD_PERMITTED": "build checks enabled", "PRECHECK": "checking the project"}
PRECHECK_STOPS = {
    "docker": "Docker or Testcontainers is unavailable. Check Docker access before resuming.",
    "isolated_docker": ("Docker or Testcontainers is unavailable inside the sandbox. "
                        "A passing host check does not establish sandbox access."),
    "isolated": "The isolated project check failed. Review the offline tools and build logs before resuming.",
    "source": "The project check failed. Review the build logs before resuming.",
}


def folder(local, key):
    require(KEY.fullmatch(key), "Invalid feature ID")
    return safe_path(local, f"features/{key}")


def save(local, item):
    home = folder(local, item["id"])
    write_json(safe_path(home, "receipt.json"), {"receipt": item, "digest": json_sha(item)})
    if item["stage"] == "COMPLETED":
        atomic_write(safe_path(home, "REPORT.md"), markdown(item).encode())


def valid_activity(stage, phase):
    """A resumed part asks for permission before leaving its saved checkpoint."""
    if not isinstance(stage, str) or not isinstance(phase, str):
        return False
    if stage in {"PAUSED", "BLOCKED"}:
        return phase in BUILD_ACTIVITY
    return stage in TRANSITIONS and stage != "COMPLETED" and (
        phase in BUILD_ACTIVITY or phase == stage or phase == "REFINING" and stage in {"BACKLOG", "REFINED"})


def _measurements(item):
    """Bound values used in terminal output and statistics even for locally edited JSON."""
    def count(value):
        return type(value) is int and value >= 0

    def label(text):
        return isinstance(text, str) and bool(re.fullmatch(r"[a-zA-Z0-9_.-]{1,80}", text))

    def counts(mapping):
        return isinstance(mapping, dict) and all(label(k) and count(n) for k, n in mapping.items())

    runs = item["runs"]
    parts = item["parts"]
    if "separate_build_questions" in item and not count(item["separate_build_questions"]):
        return False
    if "precheck_stop" in item:
        stop = item["precheck_stop"]
        if not (item["stage"] == "PAUSED" and stop["reason"] in PRECHECK_STOPS
                and any(part["id"] == stop["part"] and not part["commit"] for part in parts)):
            return False
    if not (isinstance(runs, list) and all(isinstance(call, dict) and counts(call["usage"])
            and all(label(call[field]) for field in ("provider", "role", "stage")) for call in runs)
            and all(count(item[k]) for k in ("resumes", "integrated", "scope_files", "composition_calls"))
            and item["integrated"] <= len(parts) and item["composition_calls"] <= len(runs)
            and counts(item["interventions"]) and counts(item["correction_reasons"])
            and (item["active_seconds"] is None or type(item["active_seconds"]) in (int, float))
            and isinstance(item["updated"], str) and isinstance(item["autonomous"], bool)):
        return False
    for index, part in enumerate(parts):
        if "activity" in part and not (item["stage"] == "RUNNING" and index == item["integrated"]
                and valid_activity(part["stage"], part["activity"])):
            return False
        if not (re.fullmatch(r"F[0-9]{3,}", part["id"]) and label(part["stage"])
                and all(count(part[k]) for k in ("calls", "stops", "corrections", "test_corrections"))
                and all(label(reason) for reason in part["reasons"])
                and part["title"] == diagnostic_line(part["title"])
                and all(isinstance(k, str) for k in part["requirements"] + part["dependencies"])):
            return False
        if index < item["integrated"]:
            if not (REVISION.fullmatch(part["commit"]) and label(part["review"]) and label(part["verification"])
                    and label(part["profile"]) and all(label(k) for k in part.get("experience", []))
                    and (part["tests"] is None or count(part["tests"])) and type(part["exception"]) is bool
                    and all(k in ("Specification", "Plan", "Summary", "Review") for k in part.get("documents", {}))):
                return False
        elif part["commit"] is not None:
            return False
    return len(runs) == item["composition_calls"] + sum(p["calls"] for p in parts)


def read(local, key):
    file = safe_path(folder(local, key), "receipt.json")
    require(file.stat().st_size <= 16_000_000, "Oversized feature receipt")
    envelope = json.loads(read_regular(file))
    item = envelope["receipt"]
    require(envelope["digest"] == json_sha(item) and item["id"] == key and item["schema"] == 1
            and item["stage"] in STAGES and item["kind"] in ("feature", "refactor")
            and REVISION.fullmatch(item["start"]) and REVISION.fullmatch(item["pin"])
            and isinstance(item["parts"], list) and item["parts"]
            and (item["scaffold"] is None or REVISION.fullmatch(item["scaffold"]))
            and ("slug" not in item or len(item["slug"]) <= 45 and re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*", item["slug"]))
            and _measurements(item) and item["title"] == diagnostic_line(item["title"]), "Invalid feature receipt")
    if item["stage"] in ("RETURNING", "COMPLETED"):
        require(type(item["changed_files"]) is int and item["changed_files"] >= 0
                and REVISION.fullmatch(item["tip"]) and item["integrated"] == len(item["parts"])
                and item["parts"][-1]["commit"] == item["tip"], "Incomplete feature receipt")
    return item


def records(local, unreadable=None):
    base = local / "features"
    if not base.is_dir() or base.is_symlink():
        return
    for home in sorted(base.iterdir()):
        if not KEY.fullmatch(home.name):
            continue
        try:
            yield read(local, home.name)
        except ERRORS:
            if unreadable is not None:
                unreadable.append({"path": str(home), "error": "Unreadable feature receipt"})


def source_moved(item, head):
    return bool(head and item["stage"] != "COMPLETED" and item["start"] != head)


def entry(item, *, head=None):
    key, stage = item["id"], item["stage"]
    branch = item.get("slug", key)
    progress = f"{item['integrated']}/{len(item['parts'])} parts"
    if stage == "RUNNING":
        if item["integrated"] == len(item["parts"]):
            progress += " · final checks pending"
        else:
            part = item["parts"][item["integrated"]]
            if phase := part.get("activity"):
                label = BUILD_ACTIVITY.get(phase, phase.lower().replace("_", " "))
                progress += f" · {part['id']} · {label}"
    status = {"RUNNING": "In progress", "PAUSED": "Stopped", "RETURNING": "Return pending",
              "COMPLETED": f"Delivered on verrun/{branch}"}[stage]
    if source_moved(item, head):
        status += f" · different start commit {item['start'][:12]}"
    return {"id": key, **({"slug": branch} if "slug" in item else {}), "title": item["title"], "kind": item["kind"], "priority": None, "stage": stage,
            "status": f"{status} · {progress}", "now": progress, "calls": len(item["runs"])}


def summary(item, *, head=None, reference=None):
    view = entry(item, head=head)
    key = item["id"]
    counts = f"{len(item['runs'])} model calls including {item['composition_calls']} for planning"
    if item["stage"] == "RUNNING":
        counts = "At last checkpoint · " + counts
    lines = [item["title"], view["status"], counts + f" · {item['resumes']} resumes"]
    if "separate_build_questions" in item:
        lines.append(f"Separate build questions after plan confirmation · {item['separate_build_questions']}")
    if "slug" in item and item["stage"] != "COMPLETED":
        lines.append(f"Planned branch verrun/{item['slug']}")
    if item["stage"] == "COMPLETED":
        lines.append(f"{item['changed_files']} files changed · {sum(p['stops'] for p in item['parts'])} recorded part stops")
        lines.append(f"Integrated checks passed on {item['tip'][:12]} · " +
                     ("acceptance passed" if item["acceptance"] else "no separate acceptance check"))
        if any(p.get("exception") for p in item["parts"]):
            lines.append("Owner exception recorded. The affected review remains UNVERIFIED.")
    else:
        if item["stage"] == "RETURNING":
            lines.append("Check the result branch before trying to resume. Delivery is not recorded.")
        if stop := item.get("precheck_stop"):
            lines.append(f"{stop['part']} · Before model calls for this attempt · {PRECHECK_STOPS[stop['reason']]}")
        if source_moved(item, head):
            lines.append(f"HEAD is {head[:12]}. This plan cannot resume on this commit.")
            lines.append("Use the original checkout at its starting commit or start a new plan from the brief.")
        elif item["stage"] == "RUNNING":
            lines.append(f"Last update: {diagnostic_line(item['updated'])[:32]}.")
            lines.append("Check the original terminal for progress or a pending question.")
        else:
            lines.append(f"Continue from this checkout: {cli()} feature --resume {reference or key}")
    lines.append(f"Request ID: {key}")
    return lines


def markdown(item, *, head=None, reference=None):
    detail = summary(item, head=head, reference=reference)
    lines = [f"# {literal(detail[0])}", "", *("    " + line for line in detail[1:]), "",
             f"Source `{item['start']}`", "", f"Order `{item['pin']}`", ""]
    if item.get("scaffold"):
        lines += [f"Module preparation `{item['scaffold']}`", ""]
    if item["stage"] == "COMPLETED":
        lines += [f"Delivered tip `{item['tip']}`", "", "This is a historical record. Compare the recorded commits.", "",
                  f"    git diff {item['start']}..{item['tip']}", ""]
    if item.get("request"):
        lines += ["[Original request](REQUEST.txt)", ""]
    lines += ["## Parts", "", "Test counts belong to individual builds. A test may run in several builds.", ""]
    for part in item["parts"]:
        name = part["id"]
        lines += [f"### {name} · {literal(part['title'])}", "",
                  f"Requirements {literal(', '.join(part['requirements']))} · "
                  f"depends on {literal(', '.join(part['dependencies']) or 'none')}", "",
                  f"{literal(part.get('commit') or part['stage'])} · {part['calls']} calls · "
                  f"{part['corrections']} {'correction' if part['corrections'] == 1 else 'corrections'} · "
                  f"{part['stops']} recorded stops", ""]
        if part.get("commit"):
            lines += [f"{part['verification']} · {part['tests'] if part['tests'] is not None else 'unknown'} tests · "
                      f"review {literal(part['review'])}", ""]
            if part["profile"] != "unknown":
                lines += [f"Selected profile {literal(part['profile'])}", ""]
            if part.get("experience"):
                lines += ["Local guidance saved for " + ", ".join(map(literal, part["experience"])), ""]
            if part["exception"]:
                lines += ["Owner accepted an external evidence gap. Review remains UNVERIFIED.", ""]
        if part.get("documents"):
            lines += [" · ".join(f"[{doc}]({name}/{doc}.txt)" for doc in part["documents"]), ""]
    return "\n".join(lines) + "\n"
