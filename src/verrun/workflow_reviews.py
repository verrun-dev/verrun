"""ReviewRounds for the task workflow."""
from concurrent.futures import ThreadPoolExecutor, as_completed
from .core import Blocked
from . import progress
from . import scope_requests
from .providers import ProcessFailure, redact
from .rules import any_cut, blocking_findings, effective_verdict, findings_record, shown_finding
from .review_tracking import finding_detail
from .workflow_context import HANDOFFS

PLAN_NOTES = ("Notes from the plan reviews. Follow each one that concerns your files, also where the plan names or words "
              "something differently; where two notes conflict, keep what the plan says. No note changes what the "
              "specification asks for or adds a file")

REVISED = "the plan was revised, so it is reviewed again"

FINDING_LINES = 40  # lines of a non-approving review report that are printed; fixed, not a setting

FINDING_CHARS = 6000  # characters of the cleaned report that are printed, line breaks included

def findings(text, shown):
    """The printed copy of a review report: cleaned first, then redacted, then cut to the limits.

    Cleaning comes first so that a control character inside a credential cannot stop redact from matching it."""
    # A tab stays a placeholder (NUL, which the cleaning leaves for no other character) for the first redact pass:
    # four spaces inside a URL user name would stop redact from matching it. The second pass sees the spaces.
    clean = "".join("\0" if c == "\t" else c if c == "\n" or c.isprintable() else "?" for c in text)
    lines = redact(redact(clean).replace("\0", "    ")).split("\n")
    while lines and not lines[0].strip():
        lines.pop(0)
    while lines and not lines[-1].strip():
        lines.pop()
    kept, total, cut = [], 0, False
    for line in lines:
        room = FINDING_CHARS - total - (1 if kept else 0)
        if len(kept) >= FINDING_LINES:
            cut = True
            break
        if len(line) > room:
            cut = True
            if room > 0:
                kept.append(line[:room])
            break
        kept.append(line)
        total += len(line) + (1 if len(kept) > 1 else 0)
    if not kept:
        return ""
    out = ["  " + line if line.strip() else "" for line in kept]
    if cut:
        out.append(f"  [report cut; full text in {shown}]")
    return "\n".join(out)


class ReviewRounds:
    def current_reviews(self, stage):
        result = {}
        for role, item in self.data["reviews"].get(stage, {}).items():
            if item["binding"] == {**self.binding(), "stage": stage}:
                self.read_artifact(item["artifact"])
                result[role] = item
        return result

    def reviews(self, stage):
        reviews = self.current_reviews(stage)
        pending = [role for role in self.review_roles() if role not in reviews]
        # One context per role, the same for the question whether a result is saved and for the call. Built before any
        # call is counted, so a changed earlier plan stops the task first. Built for every role, not only the pending
        # ones: when all answers are saved, the earlier plan is still checked before the round is accepted.
        contexts = {role: self.review_context(stage, role) for role in self.review_roles()}
        if self.cfg["verrun"]["parallel_reviews"] and pending:
            # Counted, and asked about if need be, here: a question is never put from two threads at once.
            # A saved result of the same call is reused without a model call, so only the others are counted.
            binding = {**self.binding(), "stage": stage}
            calls = [role for role in pending
                     if not self.saved_call(stage, role, self.model_for(role), binding, context=contexts[role])[3]]
            for role in calls:
                self.ready(self.model_for(role))
            self.keep_limit(len(calls))
            self.spend([self.call(stage, role) for role in calls], REVISED if stage == "rereview" else None)
            pool = ThreadPoolExecutor(max_workers=len(pending))
            futures = {pool.submit(self.invoke, stage, role, context=contexts[role], reserved=role in calls): role
                       for role in pending}
            failed = {}  # role -> error, in completion order; a failure does not cancel the other reviewers
            try:
                for future in as_completed(futures):
                    try:
                        role = futures[future]
                        reviews[role] = self.track_review(stage, role, future.result())
                    except (Blocked, ProcessFailure) as error:
                        failed[futures[future]] = error
            except KeyboardInterrupt:
                self.providers.cancel.set()
                raise
            finally:
                pool.shutdown(wait=True, cancel_futures=True)
                self.data["reviews"][stage] = reviews
                self.state.save()
            real = [(role, failed[role]) for role in pending if role in failed
                    and not (isinstance(failed[role], ProcessFailure) and failed[role].kind == "cancelled")]
            if len(real) > 1:
                if all(isinstance(error, scope_requests.Requested) for _, error in real):
                    raise scope_requests.combined(error for _, error in real)
                first = real[0][1]
                if all(isinstance(error, ProcessFailure) and (error.kind, getattr(error, "provider", None))
                       == (getattr(first, "kind", None), getattr(first, "provider", None)) for _, error in real):
                    # One cause, such as the quota of the provider they share: the command still says when it lifts.
                    first.args = (f"Independent reviews failed: {', '.join(role for role, _ in real)}: {first}",)
                    raise first
                raise Blocked("Independent reviews failed: " + "; ".join(f"{role}: {error}" for role, error in real))
            if real:
                raise real[0][1]
            if failed:
                raise next(iter(failed.values()))
        else:
            for role in pending:
                answer = self.invoke(stage, role, context=contexts[role],
                                     because=REVISED if stage == "rereview" else None)
                reviews[role] = self.track_review(stage, role, answer)
                self.data["reviews"][stage] = reviews
                self.state.save()
        for role, review in reviews.items():
            with progress.emphasis("verdict"):
                progress.say(f"[{role.upper()}] {review['verdict']} · {self.shown(review['artifact']['path'])}")
            self.show_findings(review)
        stalled = [role for role, review in reviews.items() if review["verdict"] in {"BLOCKED", "UNVERIFIED"}]
        if stalled:
            for role in stalled:
                reviews.pop(role)
            raise Blocked("Independent review requires more evidence. Inspect the latest local reports"
                          + (self.wrong_update_way() or "."))
        return reviews

    def show_findings(self, review):
        """Prints the report of a review that does not approve, directly below the line that announced it.

        The report is read with read_artifact, so a stale file stops the task; the file itself is never changed."""
        if review["verdict"] != "APPROVED":
            text = self.read_artifact(review["artifact"])
            out = findings(text, self.shown(review["artifact"]["path"]))
            if out:
                progress.say(out)
        notes = review.get("findings")
        if notes:
            if ids := review.get("open_finding_ids"):
                progress.say(f"  Open findings: {', '.join(ids)}")
            lines = [f"- {item['severity']}{' (security)' if item.get('security') else ''}: {shown_finding(item)}"
                     for item in sorted(notes, key=lambda item: item["severity"] != "blocking")]
            record = self.shown(findings_record(review))
            with progress.emphasis("findings"):
                progress.say(findings("Review findings:\n" + "\n".join(lines), record))
            if any_cut(notes):
                progress.say(f"  [cut findings are whole in {record}]")
        if review.get("returned_verdict"):
            why = "every finding is a note" if review["verdict"] == "APPROVED" else "a blocking finding"
            progress.say(f"[VERRUN] {review['binding']['stage']} · {why}: counted as {review['verdict']}")

    def judged(self, review):
        """The review with the verdict the engine acts on. The model's own answer is kept as returned_verdict."""
        verdict = effective_verdict(review["verdict"], review.get("findings"))
        if verdict != review["verdict"]:
            review["returned_verdict"], review["verdict"] = review["verdict"], verdict
        return review

    def previous_review_inputs(self, reviews):
        """The immediately preceding round, keyed by reviewer. No old advice enters the approved notes."""
        earlier = {"plan": dict(self.data["plan"]),
                   "findings": {role: [item["text"] for item in blocking_findings(review)]
                                for role, review in reviews.items()}}
        if self.carries(HANDOFFS):
            earlier["notes"] = {role: [item["text"] for item in review.get("findings") or []
                                       if item["severity"] == "note"] for role, review in reviews.items()}
            if "tester" in reviews:
                earlier["strategy"] = dict(reviews["tester"]["artifact"])
        return earlier

    def correction_reason(self, review, *, notes=False, only=None):
        """The report of a review, followed by its blocking findings, which an approving report may not mention.

        notes: with its notes as well, for the revision of a plan.
        only: these blocking findings instead of all of them."""
        reason = self.read_artifact(review["artifact"])
        ids = {id(item): key for item, key in zip(blocking_findings(review), review.get("blocking_ids", []))}
        for severity, heading in (("blocking", "Blocking findings"), *((("note", "Notes"),) if notes else ())):
            found = [item for item in review.get("findings") or [] if item["severity"] == severity]
            if severity == "blocking" and only is not None:
                found = list(only)
            if found:
                reason += f"\n\n{heading}:\n" + "\n".join(
                    f"- {item['text']}" + (finding_detail(item, ids.get(id(item))) if self.carries(HANDOFFS) else "")
                    for item in found)
        return reason

    def plan_notes(self, heading=PLAN_NOTES):
        """The notes on the approved plan, for the writers and the final reviewers: a plan that was reviewed with notes is not revised for them."""
        if not self.planned():
            return {}
        if self.carries(HANDOFFS):
            guidance = ("Apply relevant advice only where consistent with the approved specification and plan."
                        if heading == PLAN_NOTES else
                        "The specification decides: a note excuses no defect, and a note that was not followed is "
                        "blocking only if the result is wrong.")
            heading = ("Notes from the plan reviews. " + guidance
                       + " Notes never override shared interfaces, scope or test rules")
        reviews = self.current_reviews(self.data.get("plan_review_round", "rereview"))
        notes = [f"- {role}: {item['text']}" for role in self.review_roles() if role in reviews
                 for item in reviews[role].get("findings") or []]
        return {heading: "\n".join(notes)} if notes else {}

    def updated_paths(self):
        """The files of the approved changes of existing test lines: only the engine changes those lines."""
        return frozenset(item["path"] for item in self.test_updates())
