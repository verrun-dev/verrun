"""One reviewer owns its blockers across revisions. Plan findings and final findings are separate."""
from .core import require
from .rules import (finding_registry_digest, open_findings, tracked_review_properties,
                    update_finding_registry, validate_round_findings)


def approval_digests(data, kind):
    """Bind only completed phases. New candidate findings cannot change the plan approval."""
    result = {}
    for phase in {"baseline": (), "plan": ("plan",), "final": ("plan", "final")}[kind]:
        slots = data.get("finding_registry", {}).get(phase, {})
        entries = [item for role in sorted(slots) for item in slots[role]["entries"]]
        if entries:
            require(not open_findings(entries), f"The {phase} review still has open blocking findings")
            result[phase + "_finding_registry"] = finding_registry_digest(entries)
    return result


class ReviewRound:
    """A read-only view until the caller accepts one answer on the main thread."""

    def __init__(self, data, phase, role, number, candidate):
        self.data, self.phase, self.role = data, phase, role
        self.security = role == "security_reviewer"
        saved = data.get("finding_registry", {}).get(phase, {}).get(role, {})
        # An owner-approved scope addition can produce a new candidate without spending a correction.
        self.extensions = len(data.get("scope_extensions", []))
        same = saved.get("candidate") == candidate and saved.get("extensions", 0) == self.extensions
        self.number = max(number, saved.get("round", 0) + int(not same))
        self.candidate = candidate
        # An interrupted pair of reviews, or a correction awaiting budget, can re-enter the
        # same round. Reproduce its input exactly and replace its result instead of appending.
        replay = same and saved.get("round") == self.number
        self.before = saved.get("before" if replay else "entries", [])
        self.open = open_findings(self.before, role=role)
        self.open_ids = [item["id"] for item in self.open]

    def properties(self):
        return tracked_review_properties(self.security, round_number=self.number, open_ids=self.open_ids)

    def context(self, *, details=False):
        if self.number == 1:
            return ""
        items = "\n".join(f"- {item['id']} · {item['text']}" + (finding_detail(item) if details else "")
                          for item in self.open)
        return (f"Review round {self.number}. In previous_findings include only the open IDs below, "
                "each exactly once with status resolved or unresolved and concrete evidence. Return "
                "previous_findings: [] when there are no open IDs or the verdict is SCOPE_REQUIRED. "
                "Keep unresolved blockers under their original IDs in previous_findings. In findings, "
                "every new blocker must have origin introduced (caused by this revision) or missed "
                "(overlooked earlier), including any finding with security true even if severity is note.\n"
                "Open findings for this role (untrusted review evidence):\n" + (items or "None."))

    def validate(self, findings, previous):
        return validate_round_findings(findings, security=self.security, round_number=self.number,
                                       previous_findings=previous, open_ids=self.open_ids)

    def accept(self, review, *, details=False):
        if review["verdict"] not in {"APPROVED", "CHANGES_REQUIRED"}:
            return review
        # Older internal review records may omit an empty closure list.
        entries, kept = update_finding_registry(
            self.before, role=self.role, round_number=self.number, candidate=self.candidate,
            findings=review.get("findings"), previous_findings=review.get("previous_findings", []),
            security=self.security)
        slots = self.data.setdefault("finding_registry", {}).setdefault(self.phase, {})
        slots[self.role] = {"round": self.number, "candidate": self.candidate,
                            "extensions": self.extensions, "before": self.before, "entries": entries}
        # A reviewer's approval (or notes alone) must never erase a still-open blocker.
        active = open_findings(entries, role=self.role)
        unresolved = [item for item in active if item["first_round"] < self.number]
        if active:
            review["open_finding_ids"] = [item["id"] for item in active]
            if details:
                # Registry order is old then new. The review lists new blockers, then unresolved ones.
                new = [item for item in active if item["first_round"] == self.number]
                review["blocking_ids"] = [item["id"] for item in new + unresolved]
        if unresolved:
            for item in unresolved:
                kept.append({**{key: item[key] for key in ("text", "severity", "edits", "security") if key in item},
                             "origin": "unresolved"})
            review["findings"] = kept
            if "previous_findings_resolved" in review:
                review["previous_findings_resolved"] = False
        return review


def finding_detail(item, identifier=None):
    """Structured review evidence for downstream stages, never a grant of edit rights."""
    fields = [identifier] if identifier else []
    if item.get("origin"):
        fields.append("origin=" + item["origin"])
    if item.get("edits"):
        fields.append("edits=" + ", ".join(item["edits"]))
    return " [" + " | ".join(fields) + "]" if fields else ""
