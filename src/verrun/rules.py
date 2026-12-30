"""Rules that decide whether earlier reviews and approvals still hold.

This module is part of the policy hash together with core.py, providers.py, quality.py and
intake.py: a change here invalidates approvals. Stage sequencing and prompts live in workflow.py,
which is deliberately outside the hash so that fixing the controller does not restart every task.
"""
import ast
import difflib
from copy import deepcopy
from functools import lru_cache
import json
import os
from pathlib import Path
import re
import shutil
import sys
import unicodedata
import warnings

from . import migrations, module_red, openapi, source_requirements, state_reset
from .policy.candidate import OWNER, candidate_digest  # noqa: F401 (re-exported)
from .policy.owner_review import owner_review_only
from .classification import build_descriptor
from .policy.write_access import implementation_kind, test_candidate
from .cli import cli
from .policy import approval_points
from .core import (INTERRUPTED, POLICY_DOCUMENTS, Blocked, build_output, derived_owner, identity,
                   independent_pairs, independent_reviewers, json_sha, now,
                   profile, project_document, require, require_sources_outside_build_folders, relative_path, safe_path,
                   selected, sha, writer_edits)  # noqa: F401 (writer_edits is re-exported)
from .intake import (apply_edit_contract, marked_update, marker_in_message, only_adds_lines, validate_scope,
                     with_test_updates)
from .prompts import prompt_hashes
from .providers import BINDING_FIELDS, CREDENTIAL_VALUE, SCHEMA, redact
from .quality import belongs, selector_file
from .green_approval import require_approved_green, require_owner_tests
from . import progress


REVIEW_VERDICTS = {"APPROVED", "CHANGES_REQUIRED", "BLOCKED", "UNVERIFIED"}


def stage_verdicts(stage):
    """The verdicts a stage may return: reviews judge, every other stage delivers."""
    return REVIEW_VERDICTS if stage in {"review", "rereview", "final-review"} else {"DELIVERED"}


LEARNING_MAX, TITLE_MAX, RULE_MAX = 2, 80, 300
LEARNING_SCHEMA = {
    "type": "array",
    "items": {"type": "object", "additionalProperties": False, "required": ["title", "rule"],
              "properties": {"title": {"type": "string"}, "rule": {"type": "string"}}},
}


def validate_learning(value):
    """Learning candidates of a final review: at most two, each a short title and one single-line rule.

    The text is untrusted model output. The engine adds the task ID later, so a key other than title and rule,
    task_id included, is refused. None means the reviewer proposed nothing.
    """
    if value is None:
        return []
    require(isinstance(value, list) and len(value) <= LEARNING_MAX, "Learning candidates must be a list of at most two")
    kept = []
    for item in value:
        require(isinstance(item, dict) and set(item) == {"title", "rule"}, "Invalid learning candidate")
        entry = {}
        for key, limit in (("title", TITLE_MAX), ("rule", RULE_MAX)):
            text = item[key]
            require(isinstance(text, str), f"Learning candidate {key} must be text")
            require(not any(unicodedata.category(c) in {"Cc", "Cf", "Cs", "Zl", "Zp"} for c in text),
                    f"Learning candidate {key} must be a single line of plain text")
            text = text.strip()
            require(text and len(text) <= limit, f"Learning candidate {key} must be 1 to {limit} characters")
            require(redact(text) == text, f"Credential-shaped learning candidate {key}")
            entry[key] = text
        kept.append(entry)
    return kept


FINDINGS_MAX, FINDING_MAX = 10, 300  # what a reviewer is asked for, and how much of one text is shown
FINDINGS_ACCEPTED, FINDING_ACCEPTED = 50, 2000  # what is accepted, kept and counted in the verdict; more is refused
SEVERITIES = {"blocking", "note"}
EDITS_MAX = 8  # the repository paths a finding may name as the files that must change
ORIGINS = ("introduced", "missed", "unresolved", "decision")  # where a plan review finding comes from
FINDING_PREFIXES = {"code_reviewer": "CR", "security_reviewer": "SR", "architect": "AR", "tester": "TR"}
PREVIOUS_FINDING_STATUSES = ("resolved", "unresolved")
LATE_BLOCKING_ORIGINS = ("introduced", "missed")
SCOPE_OPERATIONS = ("read_context", "create_file", "modify_file", "add_tests", "update_existing_test")
MAX_SCOPE_REQUESTS = 8
SCOPE_REQUEST_SCHEMA = {
    "type": "array",
    "maxItems": MAX_SCOPE_REQUESTS,
    "items": {
        "type": "object",
        "additionalProperties": False,
        "required": ["path", "operation", "reason"],
        "properties": {
            "path": {"type": "string"},
            "operation": {"type": "string", "enum": list(SCOPE_OPERATIONS)},
            "reason": {"type": "string"},
        },
    },
}


def finding_prefix(role):
    """Engine-owned finding ID prefix for a reviewer role."""
    require(role in FINDING_PREFIXES, f"Unknown reviewer role for finding registry: {role!r}")
    return FINDING_PREFIXES[role]


def previous_findings_schema(open_ids=()):
    """Describe the allowed closure IDs and the empty list used for scope requests."""
    ids = list(dict.fromkeys(open_ids))
    id_schema = {"type": "string"}
    if ids:
        id_schema["enum"] = ids
    empty = {
        "type": "array",
        "maxItems": 0,
        "items": {
            "type": "object",
            "additionalProperties": False,
            "required": ["id", "status", "evidence"],
            "properties": {
                "id": id_schema,
                "status": {"type": "string", "enum": list(PREVIOUS_FINDING_STATUSES)},
                "evidence": {"type": "string", "minLength": 1},
            },
        },
    }
    if not ids:
        return empty
    complete = {**empty, "minItems": len(ids), "maxItems": len(ids)}
    # SCOPE_REQUIRED shares this schema and must leave the registry untouched.
    # The workflow checks the verdict and enforces exactly one closure per ID.
    return {"anyOf": [complete, empty]}


def tracked_review_properties(security=False, *, round_number=1, open_ids=()):
    """Schema properties for tracked review rounds (round 2+ also requires previous_findings)."""
    require(type(round_number) is int and round_number >= 1, "Review round must be a positive integer")
    properties = {"findings": findings_schema(security, round_number=round_number)}
    if round_number >= 2:
        properties["previous_findings"] = previous_findings_schema(open_ids)
    return properties


def _clean_review_text(text, label):
    require(isinstance(text, str), f"{label} must be text")
    require(len(text) <= 3 * FINDING_ACCEPTED and len(text.replace("[redacted]", "")) <= FINDING_ACCEPTED,
            f"{label} must be 1 to {FINDING_ACCEPTED} characters")
    cleaned = " ".join(redact_broken(text).split())
    require(cleaned, f"{label} must be 1 to {FINDING_ACCEPTED} characters")
    require(not any(unicodedata.category(c) in {"Cc", "Cf", "Cs"} for c in cleaned),
            f"{label} must be plain text")
    cleaned = redact(cleaned)
    require(any(c.isalnum() for c in cleaned.replace("[redacted]", "")),
            f"Credential-shaped {label}: nothing is left of it without the credential")
    return cleaned


def validate_previous_findings(value, open_ids):
    """Validate explicit round-2+ disposition of every open finding ID."""
    expected = set(open_ids)
    require(isinstance(value, list), "previous_findings must be a list")
    seen, kept = set(), []
    for item in value:
        require(isinstance(item, dict) and set(item) == {"id", "status", "evidence"},
                "Invalid previous_findings entry")
        finding_id, status = item["id"], item["status"]
        require(isinstance(finding_id, str) and finding_id in expected and finding_id not in seen,
                f"Unexpected or duplicate previous finding ID: {finding_id!r}")
        require(isinstance(status, str) and status in PREVIOUS_FINDING_STATUSES,
                f"Invalid previous finding status for {finding_id}: {status!r}")
        evidence = _clean_review_text(item["evidence"], f"previous finding evidence ({finding_id})")
        seen.add(finding_id)
        kept.append({"id": finding_id, "status": status, "evidence": evidence})
    missing = sorted(expected - seen)
    require(not missing, f"Open findings must be addressed: {', '.join(missing)}")
    return kept


def validate_round_findings(findings, *, security=False, round_number=1, previous_findings=None, open_ids=()):
    """Validate findings for one review round, enforcing explicit closure and late origin rules in round 2+."""
    require(type(round_number) is int and round_number >= 1, "Review round must be a positive integer")
    kept = validate_findings(findings, security=security)
    if round_number == 1:
        require(not previous_findings, "Round 1 reviews cannot contain previous_findings")
        return kept, []
    prev = validate_previous_findings(previous_findings, open_ids)
    for entry in kept:
        if entry["severity"] == "blocking":
            require(entry.get("origin") in LATE_BLOCKING_ORIGINS,
                    "New blocking findings in round 2+ must declare origin 'introduced' or 'missed'")
    return kept, prev


def update_finding_registry(registry, *, role, round_number, candidate, findings, previous_findings=None,
                            security=False):
    """Apply round closures and assign engine-generated IDs (CR-001, SR-001, AR-001, TR-001) to blocking findings."""
    prefix = finding_prefix(role)
    require(isinstance(candidate, str) and bool(candidate), "Finding registry requires a candidate identifier")
    updated = [dict(item) for item in (registry or ())]
    open_for_role = [item["id"] for item in updated if item["role"] == role and item["status"] == "open"]
    kept, prev = validate_round_findings(
        findings, security=security, round_number=round_number,
        previous_findings=previous_findings, open_ids=open_for_role,
    )
    by_id = {item["id"]: item for item in updated}
    for closure in prev:
        target = by_id[closure["id"]]
        target["status"] = closure["status"] == "resolved" and "resolved" or "open"
        target["last_evidence"] = closure["evidence"]
        target["last_round"] = round_number
        target["last_candidate"] = candidate
    existing_nums = [
        int(item["id"].split("-", 1)[1])
        for item in updated
        if item["id"].startswith(f"{prefix}-") and item["id"].split("-", 1)[1].isdigit()
    ]
    next_num = max(existing_nums, default=0) + 1
    for entry in kept:
        if entry["severity"] != "blocking":
            continue
        record = {
            "id": f"{prefix}-{next_num:03d}",
            "role": role,
            "first_round": round_number,
            "candidate": candidate,
            "severity": "blocking",
            "status": "open",
            "text": entry["text"],
        }
        if "origin" in entry:
            record["origin"] = entry["origin"]
        if "edits" in entry:
            record["edits"] = list(entry["edits"])
        if entry.get("security"):
            record["security"] = True
        updated.append(record)
        next_num += 1
    return updated, kept


def open_findings(registry, *, role=None):
    """Open blocking findings, optionally filtered to one reviewer role."""
    return [item for item in (registry or ())
            if item.get("status") == "open" and (role is None or item.get("role") == role)]


def finding_registry_digest(registry):
    """Stable SHA-256 digest binding the full review finding registry."""
    return json_sha(list(registry or ()))


def stage_verdicts_with_scope(stage):
    """Stage verdicts extended with SCOPE_REQUIRED for non-refine stages."""
    verdicts = stage_verdicts(stage)
    return verdicts | ({"SCOPE_REQUIRED"} if stage != "refine" else set())


def validate_scope_request(cfg, value, *, verdict="SCOPE_REQUIRED", changes=(), root=None):
    """Validate structured SCOPE_REQUIRED requests, strictly mutually exclusive with changes."""
    if verdict != "SCOPE_REQUIRED":
        require(not value, "scope_request is only allowed with verdict SCOPE_REQUIRED")
        return []
    require(not changes, "SCOPE_REQUIRED cannot be combined with file changes")
    require(isinstance(value, list) and 1 <= len(value) <= MAX_SCOPE_REQUESTS,
            f"scope_request must be a list of 1 to {MAX_SCOPE_REQUESTS} entries")
    folders = cfg["quality"]["build_directories"]
    seen, kept = set(), []
    for item in value:
        require(isinstance(item, dict) and set(item) == {"path", "operation", "reason"}
                and all(isinstance(field, str) for field in item.values()),
                "Each scope_request entry must have string keys path, operation and reason")
        path, operation, reason = item["path"], item["operation"], item["reason"]
        require(operation in SCOPE_OPERATIONS, f"Invalid scope_request operation: {operation!r}")
        require(path and path != "." and path.isprintable() and redact(path) == path,
                f"Invalid scope_request path: {path!r}")
        relative_path(path)
        require(path not in seen, f"Duplicate path in scope_request: {path}")
        resolved = safe_path(Path(root), path) if root is not None else None
        require(not build_output(path, folders), f"scope_request path is inside build output: {path}")
        owner = derived_owner(cfg, path)
        require(owner is None, f"scope_request path {path} is written by derived {owner}")
        require(selected(cfg, path), f"scope_request path is outside workspace: {path}")
        if operation != "read_context":
            openapi.allow_edit(cfg, path, tests=operation in {"add_tests", "update_existing_test"})
            require(not openapi.writable(cfg, path) or operation == "modify_file",
                    "OpenAPI contracts must already exist and use modify_file")
        if operation == "add_tests":
            require(test_candidate(cfg, path), f"scope_request add_tests requires a test file: {path}")
        elif operation == "update_existing_test":
            require(test_candidate(cfg, path), f"scope_request update_existing_test requires a test file: {path}")
            require(resolved is None or resolved.is_file(),
                    f"{path} is absent from the original source. Only a test already in the project can "
                    "use update_existing_test. No test changes were applied.", code="test_source_missing")
        elif operation == "read_context":
            require(resolved is None or resolved.is_file(),
                    f"scope_request read_context requires an existing file: {path}")
        elif operation == "create_file":
            require(implementation_kind(cfg, path) in {"production", "documentation"}
                    or test_candidate(cfg, path),
                    f"scope_request create_file path is not writable: {path}")
            require(resolved is None or not resolved.exists(),
                    f"scope_request create_file path already exists: {path}")
        elif operation == "modify_file":
            kind = implementation_kind(cfg, path)
            require(kind is not None, f"scope_request modify_file requires a writable implementation file: {path}")
            if kind == "build":
                require(resolved is not None and resolved.is_file(),
                        f"scope_request modify_file requires an existing build file: {path}")
        require(not any(unicodedata.category(c) in {"Cc", "Cf", "Cs", "Zl", "Zp"} for c in reason),
                "scope_request reason must be a single line of plain text")
        reason = reason.strip()
        require(0 < len(reason) <= 300 and redact(reason) == reason,
                "scope_request reason must be 1 to 300 characters without credential-shaped text")
        seen.add(path)
        kept.append({"path": path, "operation": operation, "reason": reason})
    return kept


def findings_schema(security, *, round_number=1):
    """The findings list of a plan or final review. Only the security reviewer may flag a finding as a security defect."""
    properties = {"text": {"type": "string"}, "severity": {"type": "string", "enum": sorted(SEVERITIES)}}
    properties["edits"] = {"type": ["array", "null"], "maxItems": EDITS_MAX, "items": {"type": "string"}}
    properties["origin"] = {"type": ["string", "null"], "enum": [*ORIGINS, None]}
    if security:
        properties["security"] = {"type": "boolean"}
    item = {"type": "object", "additionalProperties": False, "required": list(properties),
            "properties": properties}
    if round_number >= 2:
        late_origin = {"type": "string", "enum": list(LATE_BLOCKING_ORIGINS)}
        note = {**properties, "severity": {"type": "string", "enum": ["note"]}}
        if security:
            note["security"] = {"type": "boolean", "enum": [False]}
        item["anyOf"] = [{**item, "properties": {**properties, "origin": late_origin}},
                         {**item, "properties": note}]
    return {"type": "array", "maxItems": FINDINGS_MAX, "items": item}


def redact_broken(text):
    """The text without the credentials a line break runs through. Their parts would each look harmless.

    The breaks are taken out, with the spaces around them, and what is a credential then is redacted where it stood.
    Reading starts anew after each break, where a word starts too. A word after the credential can go with it."""
    breaks = [found.span() for found in re.finditer(r"\s+", text) if set(found[0]) - {" ", "\u00a0"}]
    starts, ends = [0, *(end for _, end in breaks)], [*(start for start, _ in breaks), len(text)]
    hidden = set()
    for first in range(len(starts) if breaks else 0):
        places, joined = [], ""
        for start, end in zip(starts[first:], ends[first:]):
            if joined[-6:].lower() == "bearer":  # this break is the space the pattern needs after the label
                places.append(start - 1)
                joined += " "
            places += range(start, end)
            joined += text[start:end]
        for found in CREDENTIAL_VALUE.finditer(joined):
            start = found.end("bearer") if found["bearer"] else found.start()
            hidden.update(range(places[start], places[found.end() - 1] + 1))
    return "".join("" if place in hidden and place - 1 in hidden else "[redacted]" if place in hidden else character
                   for place, character in enumerate(text))


def validate_edits(value):
    """The repository paths a finding says must change: untrusted model output. None and [] mean no edits.

    Each is a plain path from the repository root, validated like a scope path, with no control character and no
    white space but the ordinary space. A duplicate is dropped. Anything else that is wrong stops the review."""
    if value is None:
        return []
    refused = f"Invalid review finding: edits must be at most {EDITS_MAX} plain repository paths from the root"
    require(isinstance(value, list) and len(value) <= EDITS_MAX, refused)
    kept = []
    for path in value:
        require(isinstance(path, str) and path != "." and path.isprintable() and redact(path) == path, refused)
        try:
            relative_path(path)
        except Blocked:
            raise Blocked(refused) from None
        if path not in kept:
            kept.append(path)
    return kept


def validate_findings(value, security=False):
    """Findings of a plan or final review: untrusted model output, each a text and a severity, as they are kept.

    None means no findings. A finding flagged as a security defect is stored as blocking, never as a note.
    The form of a text is repaired: white space and line breaks become one space, and a credential is redacted.
    Everything else that is wrong stops the review. No finding is ever dropped: a blocking one could be lost."""
    if value is None:
        return []
    require(isinstance(value, list) and len(value) <= FINDINGS_ACCEPTED,
            f"Review findings must be a list of at most {FINDINGS_ACCEPTED}")
    allowed = {"text", "severity", "edits", "origin"} | ({"security"} if security else set())
    kept = []
    for item in value:
        require(isinstance(item, dict) and {"text", "severity"} <= set(item) <= allowed, "Invalid review finding")
        text = item["text"]
        require(isinstance(text, str), "Review finding text must be text")
        # A placeholder can be longer than what it replaced and does not count, so a kept text is accepted again.
        require(len(text) <= 3 * FINDING_ACCEPTED and len(text.replace("[redacted]", "")) <= FINDING_ACCEPTED,
                f"Review finding text must be 1 to {FINDING_ACCEPTED} characters")
        text = " ".join(redact_broken(text).split())
        require(text, f"Review finding text must be 1 to {FINDING_ACCEPTED} characters")
        # What is left of these can hide or reorder what the owner reads, so it is not repaired.
        require(not any(unicodedata.category(c) in {"Cc", "Cf", "Cs"} for c in text),
                "Review finding text must be plain text")
        text = redact(text)  # after the repair, which puts a label and the value after it on one line
        require(any(c.isalnum() for c in text.replace("[redacted]", "")),
                "Credential-shaped review finding: nothing is left of it without the credential")
        severity = item["severity"]
        require(isinstance(severity, str) and severity in SEVERITIES, "Review finding severity must be blocking or note")
        flag = item.get("security", False)
        require(isinstance(flag, bool), "Review finding security flag must be true or false")
        edits = validate_edits(item.get("edits"))
        origin = item.get("origin")
        require(origin is None or (isinstance(origin, str) and origin in ORIGINS),
                f"Invalid review finding: origin must be {', '.join(ORIGINS)} or null")
        entry = {"text": text, "severity": "blocking" if flag else severity}
        if edits:
            entry["edits"] = edits
        if origin is not None:
            entry["origin"] = origin
        if flag:
            entry["security"] = True
        kept.append(entry)
    return kept


def effective_verdict(verdict, findings):
    """The verdict the engine acts on. Only an approving or rejecting verdict with findings can change."""
    if verdict not in {"APPROVED", "CHANGES_REQUIRED"} or not findings:
        return verdict
    return "CHANGES_REQUIRED" if any(item["severity"] == "blocking" for item in findings) else "APPROVED"


def shown_finding(item):
    """The text of a finding as a terminal shows it. The whole text is kept with the review."""
    text = item["text"]
    shown = text if len(text) <= FINDING_MAX else text[:FINDING_MAX] + " [cut]"
    if item.get("origin"):
        shown += f" · origin: {item['origin']}"
    edits = item.get("edits")
    return f"{shown} · edits: {', '.join(edits)}" if edits else shown


def findings_record(review):
    """Where every finding of a review is kept whole: the record of the call, next to the report."""
    return (Path(review["artifact"]["path"]).parent / "result.json").as_posix()


def any_cut(findings):
    return any(len(item["text"]) > FINDING_MAX for item in findings)


def blocking_findings(review):
    return [item for item in review.get("findings") or [] if item.get("severity") == "blocking"]


def findings_digest(review):
    """What turned a review into an approval: its findings and the verdict the reviewer returned."""
    return json_sha({"findings": review["findings"], "returned_verdict": review.get("returned_verdict")})


def validate_result(data, binding, stage, allowed, *, scope_requested=False, delete_files=()):
    require(isinstance(data, dict) and set(data) == {*SCHEMA["required"], *BINDING_FIELDS},
            "Missing or invalid agent deliverable")
    require(all(data.get(k) == v for k, v in binding.items()), "Agent deliverable identifies stale inputs")
    require(isinstance(data["report"], str) and data["report"].strip() and len(data["report"]) < 150_000,
            "Deliverable requires a bounded report")
    verdict = data["verdict"]
    valid = stage_verdicts_with_scope(stage) if scope_requested else stage_verdicts(stage)
    require(isinstance(verdict, str) and verdict in valid, "Invalid agent verdict for this assignment")
    changes = data["changes"]
    require(isinstance(changes, list) and len(changes) <= len(allowed), "Unexpected file changes in deliverable")
    # Only a controller holding a separately approved deletion list may interpret an empty
    # reconstructed result as deletion. A writer cannot grant this permission in its payload.
    require(not delete_files or set(delete_files) <= set(allowed), "Deletion outside the approved writer scope")
    seen = set()
    for change in changes:
        require(isinstance(change, dict) and set(change) == {"path", "content"}, "Invalid proposed file")
        path, content = change["path"], change["content"]
        require(isinstance(path, str) and path in allowed and path not in seen, "Proposed file outside writer scope")
        if path in delete_files:
            require(content == "", f"Declared deletion may not replace {path} with different content")
        else:
            require(isinstance(content, str) and content and "\0" not in content and len(content) < 400_000,
                    "Proposed file must be bounded, nonempty UTF-8 text")
        seen.add(path)
    require(not allowed or changes, "Writer returned no file changes")

# Controller modules whose behavior an approval depends on: configuration and state rules, provider
# sandboxing, the build gates, scope validation, and this file.
GUARDED = ("core.py", "providers.py", "quality.py", "intake.py", "rules.py", "classification.py",
           "reverify.py", "checkpoints.py", "scope_requests.py", "review_tracking.py",
           "green_requirements.py", "feature_evidence.py", "migration_evidence.py", "baseline_cache.py",
           "unittest_junit.py")  # the last one writes the test reports of a project that asks for it
CONTROLLER = Path(__file__).resolve().parent


@lru_cache(maxsize=128)
def internal_imports(source, parts):
    """Cache syntax analysis only, keyed by the exact source bytes and package."""
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        tree = ast.parse(source)
    modules = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for item in node.names:
                module = item.name.split(".")
                if module[0] == "verrun":
                    modules.append(tuple(module[1:]))
        elif isinstance(node, ast.ImportFrom):
            if node.level:
                if node.level > len(parts) + 1:
                    continue
                base = list(parts[:len(parts) - node.level + 1])
                module = base + (node.module.split(".") if node.module else [])
            elif node.module == "verrun" or (node.module or "").startswith("verrun."):
                module = node.module.split(".")[1:]
            else:
                continue
            modules.append(tuple(module))
            modules.extend(tuple(module + item.name.split(".")) for item in node.names if item.name != "*")
    return tuple(modules)


def guarded_sources(directory=None):
    """Hash enforcement roots and their internal import closure without importing a module."""
    directory = (directory or CONTROLLER).resolve()
    pending = set(GUARDED) | {"__init__.py"}
    digests = {}
    # Resolve a shared import prefix once in this walk only. Every new check rereads the files.
    visited = set()

    def add_module(parts):
        for end in range(1, len(parts) + 1):
            prefix = parts[:end]
            if prefix in visited:
                continue
            visited.add(prefix)
            module = directory.joinpath(*prefix)
            for path in (module / "__init__.py", module.with_suffix(".py")):
                if path.is_file():
                    pending.add(path.relative_to(directory).as_posix())

    while pending:
        name = pending.pop()
        if name in digests:
            continue
        path = directory / name
        require(path.is_file() and path.resolve() == path, f"Guarded controller source is missing or linked: {name}")
        source = path.read_bytes()
        digests[name] = sha(source)
        for module in internal_imports(source, Path(name).parts[:-1]):
            add_module(module)
    return dict(sorted(digests.items()))


def python_scopes(text):
    """What a Python file defines and takes away, per module and class, or None when it cannot be parsed.

    A scope is the module ("") or a class by its dotted name. For each one: how often a name is defined by def, async
    def or class directly in its body and inside a compound statement of that body (an if, a try with its handlers, a
    loop, a with, a match), and how often a name is bound by an assignment or an import, or deleted. The body of a
    function is not a scope and is not read: a local name removes nothing. Only the text is parsed, with the standard
    library; nothing of the project is imported or run."""
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")  # a doubtful escape in the file is the project's own business
            tree = ast.parse(text)
    except (SyntaxError, ValueError, RecursionError, MemoryError):
        return None
    scopes = {}

    def targets(node):
        if isinstance(node, ast.Name):
            yield (), node.id
        elif isinstance(node, ast.Attribute):
            path, value = [node.attr], node.value
            while isinstance(value, ast.Attribute):
                path.append(value.attr)
                value = value.value
            if isinstance(value, ast.Name):  # CalcTest.test_double: the name test_double of the class CalcTest
                yield tuple([value.id, *reversed(path[1:])]), path[0]
        elif isinstance(node, (ast.Tuple, ast.List)):
            for item in node.elts:
                yield from targets(item)
        elif isinstance(node, ast.Starred):
            yield from targets(node.value)

    def take(scope, label, node, how):
        for path, name in targets(node):
            # A dotted target is counted in the class it names, as seen from this scope.
            owner = scope if not path else scopes.setdefault(".".join([*filter(None, [label]), *path]),
                                                             {"defined": {}, "taken": {}})
            owner["taken"][name, how] = owner["taken"].get((name, how), 0) + 1

    def read(body, label, direct):
        scope = scopes.setdefault(label, {"defined": {}, "taken": {}})
        for node in body:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                own = any(isinstance(d, ast.Attribute) and isinstance(d.value, ast.Name) and d.value.id == node.name
                          and d.attr in {"setter", "getter", "deleter"} for d in node.decorator_list)
                if not (own and not names_a_test(node.name)):  # a property's setter repeats its name by design
                    counts = scope["defined"].setdefault(node.name, [0, 0])
                    counts[0 if direct else 1] += 1
                if isinstance(node, ast.ClassDef):
                    read(node.body, f"{label}.{node.name}" if label else node.name, True)
            elif isinstance(node, ast.Assign):
                for target in node.targets:
                    take(scope, label, target, "an assignment")
            elif isinstance(node, (ast.AnnAssign, ast.AugAssign)):
                if getattr(node, "value", None) is not None:  # test_x: int alone binds nothing
                    take(scope, label, node.target, "an assignment")
            elif isinstance(node, ast.Delete):
                for target in node.targets:
                    take(scope, label, target, "a deletion")
            elif isinstance(node, (ast.Import, ast.ImportFrom)):
                for alias in node.names:
                    bound = alias.asname or alias.name.split(".")[0]
                    scope["taken"][bound, "an import"] = scope["taken"].get((bound, "an import"), 0) + 1
            else:
                # Every statement that holds statements: its body, its else and finally, its handlers and its cases.
                for _, value in ast.iter_fields(node):
                    for item in value if isinstance(value, list) else []:
                        if isinstance(item, ast.stmt):
                            read([item], label, False)
                        elif isinstance(getattr(item, "body", None), list):
                            read(item.body, label, False)

    read(tree.body, "", True)
    return scopes


def names_a_test(name):
    return name.startswith(("test", "Test"))


def replaced_test(path, before, after):
    """Why a proposal for a Python test file would stop a definition of the approved source from running, or None.

    A test writer may only add lines, and in Python an added line can still take a test away: a second definition of
    a name in the same class or module replaces the first without a message, and so does an assignment, an import or
    a del of that name. before is the file in the approved source, after is the proposal. A proposal that cannot be
    parsed is not judged here: the RED check shows it. Definitions that only stand in the branches of an if or a try
    are alternatives, not a repeat. What the approved source already repeated or took away is not refused again."""
    new = python_scopes(after)
    if new is None:
        return None
    old = python_scopes(before) or {}
    nothing = {"defined": {}, "taken": {}}
    for label, scope in new.items():
        approved = old.get(label, nothing)
        where = f"{label or 'the module'} of {path}"
        for name, (direct, branched) in scope["defined"].items():
            total, earlier = direct + branched, sum(approved["defined"].get(name, (0, 0)))
            if direct and total > 1 and (total > earlier if names_a_test(name) else earlier < 2):
                return (f"Test proposal defines {name} again in {where}: the earlier definition would no longer run. "
                        "Give the new definition its own name.")
        for (name, how), count in scope["taken"].items():
            holds_tests = any(names_a_test(inner) for inner in old.get(f"{label}.{name}" if label else name,
                                                                    nothing)["defined"])
            if (name in approved["defined"] and (names_a_test(name) or holds_tests)
                    and count > approved["taken"].get((name, how), 0)):
                return (f"Test proposal removes {name} by {how} in {where}: a test of the approved source would no "
                        "longer run. Leave the name as it is.")
    return None


def uses_current_python(name, search):
    """Check identity only. Never invoke a launcher or follow a shell or env command."""
    if "/" in name and not Path(name).is_absolute():
        return False  # A relative workspace command is resolved in the candidate, not here.
    program = shutil.which(name, path=search)
    if not program:
        return False
    path = Path(program)
    if path.samefile(sys.executable):
        return True
    # A console script can use this exact interpreter regardless of the framework's name.
    if not path.is_absolute() or not path.is_file():
        return False
    with path.open("rb") as launcher:
        first = launcher.readline(512)
    match = re.fullmatch(rb"#![ \t]*(/[^\s\0]+)\n", first)
    return bool(match and Path(os.fsdecode(match[1])).samefile(sys.executable))


RULES_CHANGED = ("Verrun policy drifted, and nothing else did. The saved work is unchanged, but no earlier approval "
                 "counts until you run approve --baseline")


class RulesChanged(Blocked):
    """Only Verrun's rules differ from those the task was saved under. Nothing is written for it: the owner decides, and
    the earlier rules still find the task as they left it."""


class Rules:
    rules_changed = None  # RULES_CHANGED while prepare() finds that; the earlier approvals are then history

    def remember_provider(self, role):
        """Keep accepted contributions, including cached results and earlier correction rounds."""
        if self.cfg["pipelines"][self.pipeline].get("independence", "provider") == "provider":
            providers = self.data.setdefault("role_providers", {}).setdefault(role, [])
            provider = self.model_for(role)["provider"]
            if provider not in providers:
                providers.append(provider)

    def require_independent_provider(self, role, provider):
        pipeline = self.cfg["pipelines"][self.pipeline]
        if pipeline.get("independence", "provider") != "provider":
            return
        history = self.data.get("role_providers", {})
        for left, right in independent_pairs(independent_reviewers(pipeline)):
            if role in (left, right):
                other = right if role == left else left
                require(provider not in history.get(other, ()),
                        f"{provider} already contributed as {other}. This pipeline requires cross-provider review. "
                        f"Choose a different provider for {role} and resume {self.task['id']}.")

    def policy_hash(self):
        """Identity of everything an approval relies on besides the source and the specification.

        Inside: the project's policy and instruction files, the engine's prompt files, the gates and scope
        the configuration sets, and the
        controller modules that enforce them (GUARDED). Outside: stage sequencing, the CLI, which
        provider or model runs a role, and operational settings such as timeouts.
        """
        names = [*POLICY_DOCUMENTS, *sorted({profile(self.cfg, role)["instructions"] for role in self.cfg["roles"]})]
        # A project's own document is recorded under its path, as it always was; an engine default under a name
        # that says so. Replacing a default with a project file, or the other way round, changes the identity.
        documents = dict(project_document(self.root, name) for name in names)
        pipeline = self.cfg["pipelines"][self.pipeline]
        policy = {
            "budget": self.cfg["budget"],
            "quality": {k: v for k, v in self.cfg["quality"].items() if k != "jdk_homes"},
            "workspace": self.cfg["workspace"],
            "classification": self.cfg["classification"],
            "contracts": self.cfg.get("contracts", {}),
            "verrun": {k: self.cfg["verrun"][k] for k in ("require_human_approval", "max_correction_iterations")},
            "pipeline": {k: pipeline.get(k) for k in ("workflow", "independence", "assign", "plan")},
            "task": self.task,
        }
        # The project's files are read from the repository of the task; the prompt files and the guarded
        # modules from the engine that runs it, which may be another checkout.
        policy.update(approval_points.identity(self.cfg))
        return json_sha([policy, self.pipeline, guarded_sources(),
                         {name: sha(path.read_bytes()) for name, path in documents.items()}, prompt_hashes()])

    def planned(self):
        """False for a pipeline without a plan stage. The approved specification, its acceptance criteria and
        its scope are then what tests, implementation and the final review follow, and the scope approval is
        the only approval before the final one."""
        return self.cfg["pipelines"][self.pipeline].get("plan", True)

    def security_review(self):
        """Whether an independent security reviewer also reads the plan and the final candidate.

        It follows the risk the refinement settled, which the scope approval binds, so security work needs no
        pipeline of its own.
        """
        return (self.data.get("refinement") or {}).get("risk") in {"security", "deep"}

    def checked_source(self):
        current = identity(self.root, self.cfg)
        source_requirements.check(self, current["manifest"])
        return current

    def prepare(self, *, write=True):
        self.rules_changed = None
        if self.data["stage"] == "COMPLETED":
            if "plan" in self.data:
                self.read_artifact(self.data["plan"])
            self.read_artifact(self.data["exported_diff"])
            approval = self.data["approvals"]["final"]
            if approval["binding"].get("final_review_skipped") is True:
                require(approval.get("actor") == OWNER and approval["binding"].get("risk") == "low",
                        "Missing owner approval for a low-risk task without model review")
                require_owner_tests(self.data, self.candidate_hash())
            require(self.data["approvals"]["final"]["binding"]["diff_hash"] == self.candidate_hash(),
                    "Archived final approval differs from its candidate")
            return
        try:
            current = self.checked_source()
            task_path = self.spec_path
            require(task_path.is_file(), "Task specification is missing")
            task_hash = sha(task_path.read_bytes())
            policy = self.policy_hash()
            if "baseline" in self.data:
                if (current == self.data["baseline"] and task_hash == self.data["task_hash"]
                        and policy != self.data["policy_hash"] and not self.data.get("stale")
                        and not self.data.get("pending_refinement")
                        and (self.data.get("refinement") or {}).get("outcome") == "ready"):
                    self.rules_changed = RULES_CHANGED
                    raise RulesChanged(RULES_CHANGED)
                require(current == self.data["baseline"] and policy == self.data["policy_hash"],
                        "Source, task or Verrun policy drifted")
                pending = self.data.get("pending_refinement")
                if pending:
                    require(not self.data["approvals"] and task_hash in
                            {self.data["task_hash"], pending["artifact"]["sha256"]},
                            "Specification changed during the refinement checkpoint")
                    if write:
                        self.finish_refinement(pending)
                    return
                require(task_hash == self.data["task_hash"], "Source, task or Verrun policy drifted")
                require(not self.data.get("stale"), "Run approve --baseline to establish a new approved baseline")
                if "agents" not in self.data:
                    # A task from before guidance was stored. With nothing approved yet it gets today's file;
                    # under an approval it gets none, so its prompts stay what the owner approved them as.
                    self.data["agents"] = None if self.data["approvals"] else self.read_agents()
                    if write:
                        self.state.save()
                if "plan" in self.data:
                    self.read_artifact(self.data["plan"])
                return
        except (source_requirements.EvidenceUnavailable, RulesChanged):
            raise  # keep approvals until a readable prerequisite or the owner lets us go on
        except (Blocked, FileNotFoundError):
            if write and "baseline" in self.data and not self.data.get("stale"):
                self.artifact(f"history/{json_sha(self.data)}.json", json.dumps(self.data, indent=2))
                self.data["approvals"] = {}
                self.data["reviews"] = {}
                self.data.pop("pending_scope", None)
                self.data["stale"] = True
                self.state.move("BLOCKED", "Identity drift invalidated reviews and approvals")
            raise
        # Asked here, where a task first reads its source and before any model is called, and again before a check.
        require_sources_outside_build_folders(current["manifest"], self.cfg["quality"]["build_directories"])
        # The project's guidance is taken with the baseline and kept until the next one (Workflow.read_agents).
        self.data.update(baseline=current, task_hash=task_hash, policy_hash=policy, agents=self.read_agents())
        if write:
            self.state.save()

    def candidate_hash(self):
        return candidate_digest(self.data)

    def binding(self, *, diff=False):
        base = self.data["baseline"]
        return {"task_id": self.task["id"], "baseline_commit": base["commit"], "source_fingerprint": base["fingerprint"],
                "plan_hash": self.data.get("plan", {}).get("sha256"),
                "diff_hash": self.candidate_hash() if diff else None}

    def approval_value(self, kind):
        base = self.data["baseline"]
        value = {"baseline_commit": base["commit"], "source_fingerprint": base["fingerprint"],
                 "task_hash": self.data["task_hash"], "policy_hash": self.data["policy_hash"]}
        detail = self.data.get("refinement")
        require(detail and detail["outcome"] == "ready", "Refine to a ready specification before approval")
        value.update(approval_points.identity(self.cfg))
        value.update(risk=detail["risk"], pipeline=self.pipeline,
                     review_independence=self.cfg["pipelines"][self.pipeline].get("independence", "provider"),
                     scope=self.approved_scope())
        if kind != "baseline" and self.planned():
            reviews = self.current_reviews(self.data.get("plan_review_round", "rereview"))
            value.update(plan_hash=self.data["plan"]["sha256"],
                         re_reviews={k: v["artifact"]["sha256"] for k, v in reviews.items()})
            if found := {k: findings_digest(v) for k, v in reviews.items() if v.get("findings")}:
                value["plan_findings"] = found
        if kind == "final":
            if choice := approval_points.gates(self.cfg):
                # The checkout may already contain the delivery. Recompute from the verified export
                # both at approval and on replay, never from the claim we are comparing against.
                entry = approval_points.changelog_entry(self.read_artifact(self.data["exported_diff"]))
                require(entry or not choice.require_changelog, "Project policy requires a new CHANGELOG.md entry")
                value["changelog_entry"] = entry
            if owner_review_only(self.cfg, self.data):
                require_owner_tests(self.data, self.candidate_hash())
                value.update(diff_hash=self.candidate_hash(), tested=self.data.get("verified_candidate"),
                             final_review_skipped=True, exported_diff=self.data["exported_diff"]["sha256"])
                return value
            require("final_review" in self.data, "Independent final review is missing")
            if self.security_review():
                security = self.data["security_final_review"]
                require(security["binding"] == {**self.binding(diff=True), "stage": "final-review"}
                        and security["verdict"] == "APPROVED", "Final security review is stale")
                require(not blocking_findings(security), "Final security review has a blocking finding")
                self.read_artifact(security["artifact"])
                value["security_review"] = security["artifact"]["sha256"]
                if security.get("findings"):
                    value["security_findings"] = findings_digest(security)
            history = self.data.get("correction_history")
            if history and history[-1].get("progress_tests"):
                require(self.data["final_review"].get("regressions_verified") is True,
                        "Extra review round lacks verified regression tests")
                value["regressions_verified"] = True
            value.update(diff_hash=self.candidate_hash(), tested=self.data.get("verified_candidate"),
                         final_review=self.data["final_review"]["artifact"]["sha256"],
                         exported_diff=self.data["exported_diff"]["sha256"])
            if self.data["final_review"].get("findings"):
                value["final_findings"] = findings_digest(self.data["final_review"])
        return value

    def approved_scope(self):
        """What a scope approval says yes to: the files, how they are verified, and each existing test line that changes."""
        detail = self.data["refinement"]
        kind = self.cfg["quality"].get("red", {}).get("selector_kind", "legacy")
        characterisation = detail["verification"] == "preserve" and detail.get("red_suite") is not None
        return {**{k: detail[k] for k in ("test_files", "implementation_files", "verification")},
                **{key: deepcopy(detail[key]) for key in ("delete_files", "test_moves") if detail.get(key)},
                **({"automatic_changelog": True} if self.data.get("automatic_changelog") is True else {}),
                **({"red_selector": {"kind": kind, "value": detail["red_suite"]}}
                   if kind != "legacy" and (detail["verification"] == "red" or characterisation) else {}),
                **({"characterisation_suite": detail["red_suite"]} if characterisation else {}),
                **({"extensions": json_sha(self.data["scope_extensions"]), "paths": detail["paths"]}
                   if self.data.get("scope_extensions") else {}),
                **({"test_updates": detail["test_updates"]} if detail.get("test_updates") else {})}

    def test_updates(self, path=None, before_red=None):
        """The changes of existing test lines in the scope, in one file or in all of them. before_red True gives
        only those the engine makes before RED, False only those it makes after it."""
        updates = (self.data.get("refinement") or {}).get("test_updates") or []
        return [item for item in updates if path in (None, item["path"])
                and before_red in (None, self.made_before_red(item))]

    def made_before_red(self, item):
        """Whether an approved change is itself a test that must fail before the fix: on the RED route, in the file
        RED runs, with the task's marker in the failure message of its new lines. An explicit phase ("before_red" or
        "before_green") overrides the heuristic; without one, the marker in the new lines decides."""
        phase = item.get("phase")
        if phase == "before_green":
            return False
        marker = self.task.get("red_marker")
        on_red_file = bool(marker and self.task.get("verification", "red") == "red"
                           and selector_file(self.task.get("red_suite"), item["path"],
                                             self.task.get("red_selector_kind", "legacy")))
        if phase == "before_red":
            require(on_red_file,
                    f"{item['path']}: phase before_red is only allowed for the RED test file on verification red")
        return on_red_file and marked_update(item, marker)

    def with_updates(self, path, text=None, before_red=None):
        """The baseline text of a test file, or text, with its approved changes made."""
        if text is None:
            text = safe_path(self.root, path).read_bytes().decode()
        updates = self.test_updates(path, before_red)
        return with_test_updates(path, text, updates) if updates else text

    def updates_made(self):
        """Which approved changes are in the candidate: None, "red" for those made before RED, or "all"."""
        return self.data.get("updates_made") or ("all" if "before_updates" in self.data else None)

    def use_test_updates(self, before_red=False):
        """Make the approved changes of existing test lines in the candidate. Only the engine does this, never a model,
        and each change only once: before RED those that are the RED proof, and from the implementation on all of
        them. What each file was before is kept, for the test writer and for the RED evidence.

        Returns the files it changed now."""
        made = self.updates_made()
        wanted = self.test_updates(before_red=True if before_red else None)
        if not wanted or made == "all" or (before_red and made):
            return []
        if made and not self.test_updates(before_red=False):
            self.data["updates_made"] = "all"  # every change was made before RED
            return []
        before = self.data.get("before_updates")
        if before is None:
            before = {item["path"]: self.data["edits"].get(item["path"]) for item in self.test_updates()}
        paths = sorted({item["path"] for item in wanted})
        for path in paths:
            self.data["edits"][path] = self.with_updates(path, before.get(path), True if before_red else None)
        self.data.update(before_updates=before, updates_made="red" if before_red else "all")
        return paths

    def tests_before_updates(self):
        """The proposed test files as their writer left them, without the approved changes the engine made."""
        edits = {path: self.data["edits"].get(path) for path in self.task["test_files"]}
        edits.update(self.data.get("before_updates") or {})
        return {path: text for path, text in edits.items() if text is not None}

    def tests_in_red(self):
        """The test files as RED runs them: the writer's proposal with the approved changes that are made before
        RED. The RED evidence belongs to exactly this text."""
        tests = self.tests_before_updates()
        for path in {item["path"] for item in self.test_updates(before_red=True)}:
            tests[path] = self.with_updates(path, tests.get(path), True)
        return tests

    def lock_red_tests(self):
        """Remember the exact test text an accepted RED ran, so that GREEN can be held to it."""
        self.data["red_test_text"] = {path: sha(text.encode()) for path, text in sorted(self.tests_in_red().items())}

    def require_red_tests(self):
        """GREEN runs the tests that failed in RED: the same text, with nothing changed but the approved changes the
        engine makes after RED. Any other text has no RED proof, so it must fail before the fix first."""
        locked = self.data.get("red_test_text")
        if locked is None or self.task.get("verification", "red") != "red":
            return
        tests = self.tests_in_red()
        changed = sorted(path for path in set(locked) | set(tests)
                         if locked.get(path) != (sha(tests[path].encode()) if path in tests else None))
        # A file with approved changes holds its writer's text with exactly the changes made so far.
        before, made = self.data.get("before_updates") or {}, self.updates_made()
        changed += sorted(path for path, text in before.items() if path not in changed and self.data["edits"].get(path)
                          != self.with_updates(path, text, True if made == "red" else None))
        require(not changed,
                f"{', '.join(changed)} is not the test text that failed in RED. The RED proof belongs to the exact "
                "text of the tests, so GREEN is refused: changed tests must fail before the fix again. Run "
                f"{cli()} approve {self.task['id']} --baseline to verify the task from the start")

    def undo_test_updates(self):
        tests = self.tests_before_updates()
        for path in self.data.pop("before_updates", {}):
            self.data["edits"].pop(path, None)
        self.data.pop("updates_made", None)
        self.data["edits"].update(tests)

    def moved_test_paths(self):
        detail = self.data.get("refinement") or {}
        if not detail.get("test_moves"):
            return set()
        from .policy.relocations import check_tests
        self.approved_deletions()
        return check_tests(self.root, self.cfg, detail, writer_edits(self.data))

    def approved_deletions(self):
        declared = (self.data.get("refinement") or {}).get("delete_files", ())
        if declared:
            require(self.task.get("verification") == "preserve" and self.has_approval("baseline"),
                    "Source deletions need a current human scope approval")
        return frozenset(declared)

    def require_approved_test_lines(self):
        """Every existing test line is in the candidate as it was, except the exact changes a person approved."""
        if removed := self.approved_deletions():
            from .policy.candidate import deleted_files
            require(deleted_files(self.data) == removed, "Missing approved source deletion")
        if not self.test_updates():
            return  # no line changes: apply let only added lines through
        late = {item.path for item in module_red.late_units(self.cfg["quality"], self.task)}
        for path in self.task["test_files"]:
            if path in late:
                require(self.with_updates(path) == self.data["edits"].get(path),
                        f"{path} allows only the approved before_green changes")
                continue
            if not safe_path(self.root, path).is_file() or not self.test_updates(path) and path not in self.data["edits"]:
                continue
            require(only_adds_lines(self.with_updates(path), self.data["edits"].get(path, "")),
                    f"{path} is not the approved test file: every existing line must be there unchanged, apart from "
                    "the exact changes approved with the scope")

    def contract_migration_warning(self, detail):
        """Classify the proposed write set before a baseline is approved, without reading files."""
        layouts = self.cfg["quality"].get("migrations", [])
        files = detail.get("implementation_files", [])
        if detail.get("delete_files") or detail.get("test_moves"):
            return "A person must approve source deletions and test moves"
        for path in files:
            if build_descriptor(self.cfg["quality"], path):
                return f"A person must approve changes to the build file {path}"
        if not layouts or not any(openapi.writable(self.cfg, path) for path in files):
            return None
        if any(migrations.under(path, layout["locations"]) for layout in layouts for path in files):
            return "A person must approve changing an authoritative OpenAPI contract and a registered migration together"

    def has_approval(self, kind):
        if self.rules_changed:
            return False
        if self.contract_migration_warning(self.data.get("refinement") or {}):
            if self.data["approvals"].get("baseline", {}).get("actor") != OWNER:
                return False
        if not approval_points.eligible(self.cfg, self.cfg["pipelines"][self.pipeline]):
            return False
        record = self.data["approvals"].get(kind, {})
        if approval_points.required(self.cfg, kind) and record.get("actor") != OWNER:
            return False
        if kind == "final" and approval_points.gates(self.cfg):
            if type((record.get("binding") or {}).get("changelog_entry")) is not bool:
                return False
        return record.get("binding") == self.approval_value(kind)

    def approve(self, kind, confirm, actor=OWNER):
        """Store an approval of exactly what confirm was shown. actor: who said yes. An automatic run names
        its command there, so a stored approval always says whether a person gave it."""
        require(actor == OWNER or not approval_points.required(self.cfg, kind),
                f"Project policy requires owner approval at {kind}")
        if approval_points.identity(self.cfg):
            approval_points.check(self.cfg, self.cfg["pipelines"][self.pipeline],
                                  self.data.get("refinement") or self.task,
                                  final_edits=self.data["edits"] if kind == "final" else None)
        by = "Owner" if actor == OWNER else "Automatic run"

        def given_by_a_person():
            if kind == "baseline" and actor != OWNER:
                warning = self.contract_migration_warning(self.data.get("refinement") or {})
                if warning:
                    raise Blocked(warning)
            require(kind != "baseline" or actor == OWNER or not self.test_updates()
                    or approval_points.permits_updates(self.cfg, self.test_updates()),
                    "A person approves a change of existing test lines, never an automatic run")

        if kind == "baseline" and (self.data.get("stale") or self.rules_changed):
            given_by_a_person()
            require(actor == OWNER, "A new source baseline after drift requires a fresh human approval")
            replacement = self.checked_source()
            require_sources_outside_build_folders(replacement["manifest"], self.cfg["quality"]["build_directories"])
            task_hash = sha(self.spec_path.read_bytes())
            # What changed after prepare() looked is drift of its own: prepare() ends the approvals for it, not this.
            require(not self.rules_changed or replacement == self.data["baseline"]
                    and task_hash == self.data["task_hash"], "Source, task or Verrun policy drifted")
            if not self.refinement_current(replacement, task_hash):
                self.require_refinement()
                return False
            problem = self.scope_problem()
            if problem:
                self.require_refinement(problem)
                return False
            policy = self.policy_hash()
            if not confirm("new source baseline", {"baseline_commit": replacement["commit"],
                                                    "source_fingerprint": replacement["fingerprint"],
                                                    "task_hash": task_hash, "policy_hash": policy,
                                                    **({"scope": self.approved_scope()} if self.test_updates() or
                                                       (self.data.get("refinement") or {}).get("delete_files") else {})}):
                return False
            given_by_a_person()
            require(replacement == self.checked_source()
                    and task_hash == sha(self.spec_path.read_bytes())
                    and policy == self.policy_hash(), "Baseline changed during confirmation")
            # Preserve old artifacts and state before starting a new plan.
            self.artifact(f"history/{json_sha(self.data)}.json", json.dumps(self.data, indent=2))
            if self.rules_changed:
                self.data["events"].append({"from": self.data["stage"], "to": "REFINED", "at": now(),
                                            "note": "Owner approved a new baseline after Verrun's rules changed"})
            state_reset.reset_for_new_baseline(self.data)
            self.data.update(baseline=replacement, task_hash=task_hash, policy_hash=policy,
                             agents=self.read_agents())
            approval_points.remember(self.cfg, self.data)
            binding = self.approval_value("baseline")
            self.data["approvals"]["baseline"] = {"binding": binding, "at": now(), "actor": actor}
            self.write_context()
            self.state.save()
            self.rules_changed = None
            return True
        stage = self.data["stage"]
        if kind == "baseline":
            require(stage in {"BACKLOG", "REFINED", "PLAN_REVIEW", "PLAN_APPROVAL_REQUIRED"},
                    "Baseline approval is unavailable after implementation begins")
        if kind == "plan":
            require(stage == "PLAN_APPROVAL_REQUIRED", "Plan must pass independent re-review before approval")
            require(self.has_approval("baseline"), "Approve the source baseline first")
            reviews = self.current_reviews(self.data.get("plan_review_round", "rereview"))
            require(set(reviews) == set(self.review_roles()) and all(r["verdict"] == "APPROVED" for r in reviews.values()),
                    "Both re-review reports must approve the exact plan")
            require(not any(blocking_findings(r) for r in reviews.values()), "A plan review has a blocking finding")
        if kind == "final":
            personal = owner_review_only(self.cfg, self.data)
            require(stage == "FINAL_APPROVAL_REQUIRED", "Final gates must finish first" if personal else
                    "Final gates and independent review must finish first")
            require(self.has_approval("plan" if self.planned() else "baseline"),
                    "The approval the candidate was written under no longer applies")
            require(self.data.get("verified_candidate") == self.candidate_hash(), "Verified diff is stale")
            require(self.read_artifact(self.data["exported_diff"]) == self.diff_text(), "Exported candidate diff is stale")
            if personal:
                require(actor == OWNER, "Only the owner can approve without an independent final review")
            else:
                require("final_review" in self.data, "Independent final review is missing")
                self.read_artifact(self.data["final_review"]["artifact"])
                require(self.data["final_review"]["binding"] == self.binding(diff=True)
                        and self.data["final_review"]["verdict"] == "APPROVED", "Final review is stale")
                require(not blocking_findings(self.data["final_review"]), "Final review has a blocking finding")
            self.require_approved_test_lines()
            self.require_red_tests()
            require_approved_green(self)
        binding = self.approval_value(kind)
        if not confirm(kind, binding):
            return False
        given_by_a_person()
        self.prepare()
        require(binding == self.approval_value(kind), "Approval subject changed during confirmation")
        if kind == "baseline" and stage in {"BACKLOG", "REFINED"}:
            # A task returned to BACKLOG by an older engine can still carry the previous plan's findings.
            for key in state_reset.PRIOR_REVIEW_KEYS:
                self.data.pop(key, None)
        if kind == "final":
            require_approved_green(self)  # evidence can disappear while the owner inspects the diff
        if kind == "baseline":
            approval_points.remember(self.cfg, self.data)
        self.data["approvals"][kind] = {"binding": binding, "at": now(), "actor": actor}
        if kind == "plan":
            self.state.move("TEST_IMPLEMENTATION", f"{by} approved the source and exact reviewed plan")
        elif kind == "final":
            self.state.move("COMPLETED", f"{by} approved the verified candidate. The source checkout was not integrated.")
        else:
            self.state.save()
        return True

    def refinement_current(self, replacement, task_hash):
        """True when the refined spec and every file the refinement relied on are unchanged."""
        detail = self.data.get("refinement")
        if not detail:
            return False  # nothing refined yet, so nothing to carry over: refine again
        paths = set(detail["paths"] + detail["test_files"] + detail["implementation_files"])
        before = self.data["baseline"]["manifest"]
        return task_hash == self.data["task_hash"] and all(
            before.get(path) == replacement["manifest"].get(path) for path in paths)

    def scope_problem(self):
        """Why the saved scope is not allowed by today's rules, or None. Unchanged files are not enough to reuse
        a refinement: a rule change, such as a removed source extension, can close a file it planned to change."""
        try:
            validate_scope(self.root, self.cfg, self.data["refinement"])
        except Blocked as error:
            return str(error)
        return None

    def require_refinement(self, reason=None):
        # Changed requirements, evidence or rules: the old scope and risk must not be approved again.
        self.artifact(f"history/{json_sha(self.data)}.json", json.dumps(self.data, indent=2))
        state_reset.reset_for_refinement(self.task, self.data)
        note = ("The saved refinement no longer matches the project rules; run refine before approving scope"
                if reason else "Specification, source or Verrun policy changed; run refine before approving scope")
        self.data["events"].append({"from": self.data["stage"], "to": "BACKLOG", "at": now(), "note": note})
        self.data["stage"] = "BACKLOG"
        self.state.save()
        progress.say(f"[VERRUN] BACKLOG · {note}")
        if reason:
            progress.say(f"[VERRUN] {reason}\nA new refinement is required.\n\nNext:\n  {cli()} refine "
                         f"{self.task['id']}")

    def require_green_test_syntax(self):
        """Compile every retained new Python test without executing it or resolving imports.

        Use the local grammar only for a GREEN check run by this interpreter. Existing files
        may still need the engine's approved line changes. RED and preserve have their own gates.
        """
        execution = getattr(self.quality, "execution", None)
        if self.task.get("verification") != "green":
            return
        paths = [path for path in self.task["test_files"]
                 if path.endswith(".py") and path in self.data["edits"] and self.new_test(path)]
        if not paths:
            return
        try:
            search = None
            if getattr(execution, "isolated", False):
                if not getattr(execution, "commands", None):
                    return
                search = os.pathsep.join(execution.commands)
            # Consider py-prefixed launchers as well as Python itself. The prefix never proves identity.
            # A mixed project can also have unrelated checks for other languages.
            programs = [check["argv"][0] for check in self.cfg["quality"]["checks"]
                        if check.get("reports") and Path(check["argv"][0]).name.startswith("py")]
            if not programs or not all(uses_current_python(name, search) for name in programs):
                return
        except OSError:
            return  # The build owns missing or inaccessible runtimes.
        errors = []
        for path in paths:
            try:
                with warnings.catch_warnings():
                    warnings.simplefilter("ignore")
                    compile(self.data["edits"][path], path, "exec", dont_inherit=True)
            except SyntaxError as error:
                # A compiler message can quote the submitted text. Keep just its location and class.
                errors.append(f"{path}:{error.lineno or 1}: {type(error).__name__}")
            except (ValueError, OverflowError, MemoryError, RecursionError):
                continue  # No proof of a syntax error.
        require(not errors, "New Python tests must compile: " + ", ".join(errors))

    def apply(self, result, *, tests):
        late = {item.path for item in module_red.late_units(self.cfg["quality"], self.task)} if tests else set()
        proposed = {}
        hunks = result.get("contract_hunks", [])
        anchored = {}
        if hunks:
            reconstructed = apply_edit_contract(self.root, self.data["edits"], hunks,
                                                self.task.get("implementation_files", ()), cfg=self.cfg)
            anchored = {change["path"]: change["content"] for change in reconstructed}
        for change in result["changes"]:
            name, contents = change["path"], change["content"]
            require(name not in late, f"{name} allows only the approved before_green changes")
            owner = derived_owner(self.cfg, name)
            require(owner is None, f"{name} is written by derived {owner}; change the sources it follows from")
            openapi.allow_edit(self.cfg, name, tests=tests)
            contract = openapi.writable(self.cfg, name)
            if contract:
                require(anchored.get(name) == contents, f"OpenAPI changes require approved exact anchors: {name}")
            path = safe_path(self.root, name)
            actual = path.read_bytes() if path.exists() else b""
            before = self.data["edits"].get(name, actual.decode())
            require(before != contents, f"Proposed file has no changes: {name}")
            if name in self.approved_deletions():
                require(actual and contents == "", f"Only a full approved deletion may remove {name}")
                proposed[name] = contents
                continue
            if tests:
                before = actual.decode()  # the lines to preserve are the baseline's, not those of an earlier proposal
                if self.task.get("verification", "red") == "red":
                    marker = self.task["red_marker"]
                    require(marker in contents, "Missing expected RED assertion marker")
                    require(all(marker_in_message(line, marker) for line in contents.splitlines() if marker in line),
                            f"Put {marker} in the assertion's failure message, not in a comment: "
                            "the RED check reads it from the failure message in the test report")
                anchor = self.task.get("test_anchor")
                if anchor and before:
                    line = anchor + "\n"
                    require(before.count(line) == contents.count(line) == 1, "Test insertion anchor must remain unique")
                    prefix, suffix = before.split(line)
                    candidate, tail = contents.split(line)
                    require(candidate.startswith(prefix) and tail == suffix
                            and candidate[len(prefix):].strip().startswith("@Test"),
                            "Existing test lines must be preserved. Add tests immediately before the configured anchor.")
                elif before:
                    old = before.splitlines(keepends=True)
                    new = contents.splitlines(keepends=True)
                    matcher = difflib.SequenceMatcher(None, old, new, autojunk=False)
                    require(all(op in {"insert", "equal"} for op, *_ in matcher.get_opcodes()),
                            "Test-first proposals may only add lines to existing test files")
                if name.endswith(".py"):
                    # Every line can be kept and a test still be gone: Python lets a later definition take its name.
                    problem = replaced_test(name, before, contents)
                    require(problem is None, problem)
                if before:
                    self.with_updates(name, contents)  # refused here, before RED, if an approved change no longer fits
                if before and name.endswith((".java", ".kt")):
                    from .technologies._jvm_test_rules import inserted_in_test
                    if problem := inserted_in_test(name, before, contents):
                        error = Blocked(problem)
                        error.code = "invalid_model_answer"
                        raise error
            if not contract:  # exact anchor application already inspected the resulting lines
                matcher = difflib.SequenceMatcher(None, before.splitlines(), contents.splitlines(), autojunk=False)
                additions = contents.splitlines()
                for op, _, _, start, end in matcher.get_opcodes():
                    if op in {"insert", "replace"}:
                        for index in range(start, end):
                            require(redact(additions[index]) == additions[index],
                                    f"Credential-shaped added line: {name}:{index + 1}")
            proposed[name] = contents
        require(proposed, "No applicable source changes")
        self.data["edits"].update(proposed)
        self.data.pop("verified_candidate", None)
        self.data.pop("final_review", None)
        self.data.pop("security_final_review", None)
        self.data["approvals"].pop("final", None)
