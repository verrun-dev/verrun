"""Automatic run rules, budget decisions and confirmation wording for the CLI.

Plain decisions and prompt builders live here so they can be tested without a terminal, workflow or
model. `main.py` keeps `/dev/tty`, terminal prompts, writing, process exit codes and all existing
patch points at the CLI boundary.
"""
from dataclasses import dataclass, field

from ..build_execution import BuildPermit, IsolatedExecution, setup_digest
from ..cli import cli
from ..scope_advice import SCOPE_REVIEW_FILES as SCOPE_LIMIT_FILES
from ..commands import CHECKPOINTS, DEFAULT_BUDGET
from ..core import Blocked, require
from ..intake import planned_pipeline
from .. import budget_hint, progress, readiness
from ..policy import approval_points
from . import approval_rules
from .approval_rules import PERSON_RISKS, calls_ahead

SUBSCRIPTION_REASON = ("This project has no saved confirmation that your subscriptions may be used, with paid "
                       "overages and additional API spending disabled.")


def auto_stops(scope_review_files=SCOPE_LIMIT_FILES):
    return ("Stops for a person at: a specification that is not ready, "
            f"scope over {scope_review_files} files, combined contract and migration changes, "
            "risk deep, a change of existing test lines "
            "(asked of the owner at a terminal), "
            "a new test that failed in GREEN and was then changed, "
            "a changed source, a blocked build, a review that needs more evidence, and the model call limit.")


AUTO_STOPS = auto_stops()
PLAN_COVERAGE = "This run covers technical plan revisions and independent reviews within the approved scope and call limit."


def affirmative(answer):
    """y, yes or approve in any letter case. Enter, n and everything else mean no."""
    return answer.strip().lower() in {"y", "yes", "approve"}


def _run_answer(ask, question, is_yes=affirmative):
    """Discard a Ctrl-A-prefixed yes and get one fresh answer from the same terminal."""
    answer = ask(question)
    if any(answer.startswith(prefix) and is_yes(answer[len(prefix):]) for prefix in ("\x01", "^A")):
        answer = ask("Unexpected Ctrl-A. Nothing was approved. Type y to confirm or press Enter to decline.\n"
                     + question)
    return answer


def confirm_run(ask, question):
    return affirmative(_run_answer(ask, question))


def lower_limit_hint(key, used, limit):
    """Only suggest a total the owner can actually choose."""
    if limit is None or used + 1 >= limit:
        return ""
    example = min(limit - 1, max(7, used + 1))
    return (f"  Type y to approve, or y N to approve with a lower total for {key} "
            f"({used + 1} to {limit - 1} calls, e.g. y {example}).")


def confirm_build(ask, question, *, used, limit):
    """Only a build permit can pair an explicit yes with a smaller total."""
    def decision(answer):
        word, _, digits = answer.removesuffix("\n").partition(" ")
        if (word == "y" and 1 <= len(digits) <= 9 and digits.isascii() and digits.isdecimal()
                and not digits.startswith("0") and limit is not None):
            total = int(digits)
            if used < total < limit:
                return True, total
        return affirmative(answer), None

    return decision(_run_answer(ask, question, lambda answer: decision(answer)[0]))


def permissions(cfg, args):
    """Subscription use and Claude use for one command: given by its flags, or saved for this project by setup.

    Nothing else gives them: not the shared configuration, not a signed-in CLI, not a provider remembered for a task.
    """
    saved = cfg["verrun"]
    return (getattr(args, "subscription_only", False) or saved.get("subscription_confirmed", False),
            getattr(args, "authorize_claude", False) or saved.get("claude_authorized", False))


def claude_reason(roles):
    return (f"Claude is configured for {', '.join(roles)}, but this project has no saved authorization to use "
            "your Claude subscription.")


def claude_note(roles, also="also "):
    return (f"Claude is the model for {', '.join(roles)}. Your yes {also}authorizes this Claude account for "
            f"this command. Nothing is saved: {cli()} setup saves it for this project.")


def claude_unauthorized(flow, calls):
    """The roles among these calls that run on Claude when this command was not allowed to use it."""
    if getattr(flow.providers, "claude", True):
        return []
    return list(dict.fromkeys(call["role"] for call in calls if call["provider"] == "claude"))


def model_question(kind, count=1, *, task_id=None, purpose=None):
    """The terminal prompt text for confirming model calls. Enter always declines."""
    if kind == "authorize":
        return "Use this Claude account for this command? [y/N] "
    if kind == "extra":
        noun = "1 extra call" if count == 1 else f"{count} extra calls"
        pronoun = "it" if count == 1 else "both" if count == 2 else f"all {count}"
        target = f" for {purpose}" if purpose else ""
        subject = f"{task_id} needs " if task_id else "Needs "
        return f"Enter pauses here. No new calls will start.\n{subject}{noun}{target}. Allow {pronoun} now? [y/N] "
    return f"Run {'this model' if count == 1 else 'these models'}? [y/N] "


def model_block(heading, lines):
    return "\n".join([f"[MODEL] {heading}", *("  " + line for line in lines)])


def extra_calls_heading(task_id, count, reason, approved):
    return (f"{count} call{'s' * (count > 1)} beyond the {approved} you approved for "
            f"{task_id}\n  Why: {reason}")


def revision_question(number, reviews):
    return f"Start plan revision {number} and {reviews} independent reviews ({reviews + 1} model calls)? [y/N] "


def crash_question(crashes):
    return (f"Earlier model calls with unknown outcome: {len(crashes)}. They count as used. "
            "No or Enter keeps the task stopped. Yes allows another call.\n"
            "Continue under the existing call budget? [y/N] ")


def correction_question(review):
    return (f"GREEN passed. The {review} reached the correction limit. "
            "No or Enter stops here without another correction.\n"
            "Allow one extra correction with the usual model budget, GREEN and independent review? [y/N] ")


def can_confirm_interruption(*, at_terminal, auto_person, interactive):
    """M6 / Å7: only a person at an interactive terminal may confirm an interrupted call with unknown outcome."""
    return bool(at_terminal and (interactive if auto_person is None else auto_person))


def budget_for(limit, refinement, *, planned, security_review, cfg=None):
    """The total model-call limit for an automatic run over the task's history."""
    if limit is not None:
        return limit
    if not refinement:
        _, worst = budget_hint.call_bounds(cfg or {}, planned=True, security_review=True,
                                           has_tests=True, verification="green")
        return worst
    has_tests = bool(refinement.get("test_files"))
    verification = refinement.get("verification") or "red"
    _, worst = budget_hint.call_bounds(cfg or {}, planned=planned, security_review=security_review,
                                       has_tests=has_tests, verification=verification)
    return worst


def budget_prompt(task_id, *, current, required, too_low=None, used_or_reserved=None, extra=None, reason=None):
    if too_low is not None:
        return (f"{task_id} · {too_low} is too low for this round. The limit is unchanged ({current}). "
                f"Minimum new total {required}. Enter a new total call limit of at least {required}, "
                "or press Enter to pause (no new calls start): ")
    if used_or_reserved is not None and extra is not None:
        why = f" for {reason}" if reason else ""
        return (f"{task_id} · {used_or_reserved} used or reserved. {extra} new needed{why}. "
                f"Current limit {current}. Minimum new total {required}. "
                f"Enter a new total call limit of at least {required}, or press Enter to pause "
                "(no new calls start): ")
    return (f"{task_id} · This round needs a total of {required} calls including reservations. "
            f"Enter a new total limit (current {current}) or press Enter to pause: ")


def budget_extension_decision(answer, *, current, required, retried=False):
    """Decide whether a typed total accepts, gets one retry prompt, or pauses.

    Returns ("accept", total), ("retry", total), or ("pause", None).
    """
    text = answer.strip()
    if not text.isascii() or not text.isdecimal() or len(text) > 9:
        return "pause", None
    total = int(text)
    if total >= required:
        return "accept", total
    if not retried and total > current:
        return "retry", total
    return "pause", None


def verify_confirmation_snapshot(flow, before, *, extra=0, calls=(), ahead=0):
    """Fail closed when candidate, policy, baseline, roles or reservations changed while a prompt was open."""
    after = budget_hint.confirmation_snapshot(flow, extra=extra, calls=calls, ahead=ahead)
    require(before == after, "The candidate, policy, settings, limit or call reservation changed during confirmation")


def confirm_extra_batch(flow, calls, *, confirm):
    """Ask once for a complete extra-call batch and re-verify the full binding before returning yes."""
    before = budget_hint.confirmation_snapshot(flow, extra=len(calls), calls=calls, ahead=calls_ahead(flow))
    try:
        accepted = bool(confirm())
    except (Blocked, EOFError, KeyboardInterrupt):
        return False
    if not accepted:
        return False
    prepare = getattr(flow, "prepare", None)
    if callable(prepare):
        prepare(write=False)
    verify_confirmation_snapshot(flow, before, extra=len(calls), calls=calls, ahead=calls_ahead(flow))
    return True


def auto_batch_note(count, reason, approved, *, budget, allowed):
    rule = f"{'allowed' if allowed else 'not allowed'} within the limit of {budget}"
    return (f"[VERRUN] Automatic run · {count} model call{'s' * (count > 1)} beyond the "
            f"{approved} approved · {rule} · why: {reason}")


def check_names(quality):
    return ", ".join(item["name"] for item in [*quality.get("prepare", []), *quality.get("derived", []),
                                               *quality["checks"]])


def build_permit_question(flow, limit, shared_path, *, ask_at=(), minimum_proof=None):
    ask_at = tuple(dict.fromkeys((*ask_at, *approval_points.required_points(flow.cfg))))
    checks = check_names(flow.cfg["quality"])
    bounds = budget_hint.task_call_bounds(flow)
    effective_limit = limit if limit is not None else (bounds[1] if bounds else None)
    if bounds is not None:
        planned_total, worst_total = bounds
        basis = "before refinement, largest route: " if not flow.data.get("refinement") else ""
        budget = (f"{basis}planned {planned_total} without retries, "
                  f"worst case {worst_total} within correction limits (limit {effective_limit})")
    else:
        budget = f"limit {limit}" if limit is not None else DEFAULT_BUDGET
    used = flow.calls_made()
    hint = lower_limit_hint(flow.task["id"], used, effective_limit)
    checkpoints = f"  You will be asked at {', '.join(ask_at)}.\n" if ask_at else ""
    delivery = ("You decide whether to commit locally at final approval." if "final" in ask_at
                else "Yes lets this run approve a local commit.")
    proof = f"Minimum proof: {minimum_proof}" if minimum_proof else "RED"
    return (f"\n{flow.task['id']} · Build checks in {progress.printable(str(flow.root))}\n"
            f"  {shared_path} · {proof}, {checks}\n"
            f"  Total model calls · {budget} · {used} already used\n"
            f"  {PLAN_COVERAGE}\n"
            "  Project commands can run generated code with your account's permissions.\n"
            "  This covers the source, candidate, derived files and repeat checks.\n"
            f"{checkpoints}  {delivery} No or Enter stops before the checks. No merge or push.\n"
            + (hint + "\n" if hint else "")
            + "Allow build checks and this model budget for this command only? [y/N] ")


def automatic_intro_text(typed, *, first=None, scope_review_files=SCOPE_LIMIT_FILES, part=None):
    if part:
        from ..log_safety import diagnostic_line
        typed = f"{part['id']} · {diagnostic_line(part['title'])}"
    intro = f"[VERRUN] Automatic run · {progress.shorten(typed)}"
    stops = f"{PLAN_COVERAGE} {auto_stops(scope_review_files)}"
    return intro, stops, first


@dataclass
class AutomaticRun:
    """One command typed with --auto: the yes a person would give, and the cases where it stops instead.

    Only the running command can answer. Automatic approvals bind the same hashes as a person's and
    name the command as actor. An approval at a terminal is always stored as the owner's own.
    """
    typed: str                 # the command as the owner typed it
    limit: int | None = None   # --max-calls: the most model calls the task may have used when this command ends
    person: bool = False       # the owner sits at this command's terminal and interactive use is on
    permit: BuildPermit | None = None
    consent_setup: str | None = None
    executor: IsolatedExecution | None = None
    patch_delivery: bool = False  # startup answer, saved only after the task is locked and rechecked

    ask_at: tuple[str, ...] = ()  # optional terminal approvals for this invocation and its chained steps
    refinement_pipeline: str | None = None
    minimum_proof: str | None = None  # confirmed for an attended part before its refinement

    _lowered: bool = field(default=False, init=False)

    def lower_limit(self, total):
        """A lower build budget still respects the eventual route's default ceiling."""
        self.limit = total
        self._lowered = True

    def apply_budget(self, flow):
        flow.call_limit = self.budget(flow)
        if self.limit is not None:
            flow.note_limit(lowered=self._lowered)

    def select_checkpoints(self, cfg, choices, pipeline):
        """Validate the request before registering a task, running checks or making calls."""
        if not choices:
            return
        require(self.person, "--ask-at needs an interactive terminal with interactive use enabled")
        self.ask_at = tuple(dict.fromkeys(choices))
        if "plan" in self.ask_at:
            chosen = pipeline or planned_pipeline(cfg)
            require(chosen in cfg["pipelines"] and cfg["pipelines"][chosen].get("plan", True),
                    "--ask-at plan requires a pipeline with a plan stage")
            self.refinement_pipeline = chosen

    def requested(self, approval):
        return any(CHECKPOINTS[name] == approval for name in self.ask_at)

    def checkpoint_problem(self, flow):
        """An existing task may have already passed a requested approval, or have no plan."""
        if "plan" in self.ask_at and flow.data.get("refinement") and not flow.planned():
            return f"--ask-at plan cannot run on this task. Its pinned pipeline {flow.pipeline} has no plan stage"
        for name in self.ask_at:
            if CHECKPOINTS[name] in flow.data["approvals"]:
                return f"--ask-at {name} is already approved for this task. Choose only remaining approvals"

    def budget(self, flow):
        """A total over the task's history. The refiner can select either pipeline."""
        if self.limit is not None and not self._lowered:
            return self.limit
        detail = getattr(flow, "data", {}).get("refinement")
        default = budget_for(None, detail, planned=flow.planned() if detail else True,
                             security_review=flow.security_review() if detail else True, cfg=getattr(flow, "cfg", None))
        return min(default, self.limit) if self._lowered else default

    def flags(self, approved=(), *, flow=None):
        """Carry the call limit and still pending owner approvals into this command's continuation advice."""
        flags = ["--auto"]
        if self.limit is not None:
            flags += ["--max-calls", str(self.budget(flow) if flow is not None else self.limit)]
        for name in self.ask_at:
            if CHECKPOINTS[name] not in approved:
                flags += ["--ask-at", name]
        return flags

    def attach_advice(self, flow):
        flow.auto_flags = lambda: self.flags(flow.data["approvals"], flow=flow)

    @property
    def actor(self):
        return f"automatic · {self.typed}"

    def within(self, flow, extra=0, planned=None):
        """Keep calls already made and reserved, including the proposed batch, inside the total."""
        return calls_ahead(flow, planned) + extra <= self.budget(flow)

    def asks(self, flow):
        """The risk of this task when its approvals are asked of the owner at this terminal, else None."""
        risk = (flow.data.get("refinement") or {}).get("risk")
        return risk if self.person and risk in PERSON_RISKS else None

    def asks_lines(self, flow):
        """Whether the scope approval of this task is asked of the owner at this terminal because the specification
        changes existing test lines. A task of risk deep has its own question (asks) and is not covered here.
        Only the scope approval is asked this way; the plan and the final approval stay automatic."""
        return bool(self.person and flow.test_updates() and not self.asks(flow)
                    and not approval_points.permits_updates(flow.cfg, flow.test_updates()))

    def refusal(self, flow, label, calls, offer, asked=False, lines=False):
        """Why this approval is left to a person, or None when the automatic run may give it."""
        return approval_rules.refusal(approval_rules.TaskFacts(self, flow, label, calls, offer, asked, lines))

    def allows(self, flow, calls):
        """Whether `calls` model calls beyond the approved ones get this run's yes. Nothing is said or changed."""
        return self.within(flow, extra=calls)

    def allow_builds(self, flow, *, ask, at_terminal, say, shared_path, run_id_factory, resume_command):
        """Bind one terminal answer to this task and build setup across chained CLI steps."""
        isolated = (self.executor is not None and flow.quality.execution is self.executor
                    and self.executor.isolated and self.executor.mode == "isolated")
        if not isolated and (not self.person or not flow.cfg["verrun"].get("interactive", True) or not at_terminal()):
            say("[VERRUN] Unattended candidate checks require enforced OS isolation. "
                f"Continue in an interactive terminal with {resume_command()}")
            return False
        key = flow.task["id"]
        setup = readiness.setup_digest(flow.cfg)
        digest = setup_digest(flow.cfg)
        mode = flow.quality.execution.mode
        flow.quality.require_permit = True
        if self.permit is not None:
            try:
                self.permit.validate(root=flow.root, task_id=key, setup=digest, mode=mode, operation="probe")
                require(setup == self.consent_setup, "Settings changed")
            except Blocked:
                say("[VERRUN] The task or build settings changed after consent. Start the command again.")
                return False
            flow.quality.permit = self.permit
            return True
        if isolated:
            # Only run-all --isolated supplies this executor. Never infer a permit from a settings file.
            self.consent_setup = setup
            self.permit = BuildPermit(flow.root, key, digest, run_id_factory(), execution_mode=mode)
            flow.quality.permit = self.permit
            return True
        limit = self.budget(flow)
        question = build_permit_question(flow, limit, shared_path, ask_at=self.ask_at,
                                         minimum_proof=self.minimum_proof)
        try:
            accepted, total = confirm_build(ask, question, used=flow.calls_made(), limit=limit)
        except (Blocked, EOFError):
            accepted = False
        if not accepted or not at_terminal():
            say("[VERRUN] Build permission was not granted. To continue in a terminal, run "
                f"{resume_command()}")
            return False
        if total is not None:
            self.lower_limit(total)
            self.apply_budget(flow)
        self.consent_setup = setup
        self.permit = BuildPermit(flow.root, key, digest, run_id_factory(), execution_mode=mode)
        flow.quality.permit = self.permit
        return True

    def extend_budget(self, flow, extra, *, ask, at_terminal, reason=None):
        """Let the owner fund a specific live batch without restarting the command."""
        if not self.person or not at_terminal():
            return False
        ahead = calls_ahead(flow)
        required = ahead + extra
        before = budget_hint.confirmation_snapshot(flow, extra=extra, ahead=ahead)
        current = self.budget(flow)
        too_low = None
        for attempt in range(2):
            prompt = budget_prompt(
                flow.task["id"], current=current, required=required, too_low=too_low,
                used_or_reserved=ahead, extra=extra, reason=reason,
            )
            try:
                answer = ask(prompt)
            except (Blocked, EOFError, KeyboardInterrupt):
                return False
            decision, total = budget_extension_decision(answer, current=current, required=required,
                                                        retried=bool(attempt))
            if decision == "accept":
                break
            if decision == "pause":
                return False
            too_low = total
        flow.prepare(write=False)
        verify_confirmation_snapshot(flow, before, extra=extra, ahead=calls_ahead(flow))
        self._lowered = False
        self.limit = flow.call_limit = total
        flow.note_limit()
        return True

    def more(self, flow, *, extend, say):
        """Approve a complete batch only when it fits the agreed budget."""
        def answer(calls, reason, approved):
            allowed = self.allows(flow, len(calls))
            say(auto_batch_note(len(calls), reason, approved, budget=self.budget(flow), allowed=allowed))
            if allowed:
                return True
            return extend(flow, len(calls), reason=budget_hint.round_purpose(calls))
        return answer


def configured_stops(choice, points, file_limit):
    approvals = ", ".join(points) or "no scheduled owner approvals"
    updates = choice.max_test_updates if choice.approvals == "autonomous" else 0
    return (f"Profile {choice.profile} · {approvals}. Limits before owner review include "
            f"{file_limit} files and {updates} changes to existing test lines. "
            "Deletions, test moves, build files, contract and migration changes together, deep risk, disputed tests, "
            "changed inputs, blocked checks and the model call limit can still stop this run.")
