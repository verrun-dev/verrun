"""Next-step explanation, shared status resolution and stop-block assembly from plain task facts.

Reads only the values and callbacks handed to it: no workflow, no views, no CLI, no Git and no model.
`views.py` passes its own command builders and readers so terminal, `status --json`, `Controller` and
`ReadOnlyController` share one decision without breaking existing patch points.
"""
from functools import cached_property

from ..core import INTERRUPTED
from ..features.plan_advice import REMEDIES
from ..progress import BOLD, BOLD_CYAN, BOLD_RED, BOLD_YELLOW
from ..status_views import step_commands
from ..workflow_steps.feedback_eligibility import feedback_status
from . import stop_decisions

DRIFT = "The source, the specification or the Verrun rules changed after your approval"
LIVE = {"refine", "plan", "review-plan", "run", "resume"}
AUTOMATIC = {"run", "resume"}  # the task commands that take --auto and --max-calls
LIMIT_STOPS = ("Correction limit reached", "RED assertion was not demonstrated after", "Plan revision limit reached")
BY_OWNER = "Interrupted by owner"  # the note of a Ctrl-C (main.py): the block says it in its own words
NO_NEW_CORRECTION = "Going on from the checkpoint or a higher --max-calls gives no new correction."
WORKING_STEP_TEXT = "Verrun is working. Refresh this view to follow the running task."

FRESH_ANSWER = {
    "oversized_scope": ("Register smaller tasks for separate approval. Use --requires-source ID when a part "
                        "needs an earlier change in the source. Retrying refinement makes a new model call."),
    "missing_title": ("A plain resume would replay the saved refinement without a title. "
                      "Request a fresh refinement with a new model call."),
    "refinement": ("The saved refinement proposed a change of existing test lines that was refused. Request a fresh "
                   "refinement with a new model call."),
    "writer": "Read the writer's report, then request a fresh answer with a new model call.",
    "approved_lines": ("Read the writer's report. Only you can correct the specification and approve the baseline "
                       "again. If the approved lines are right, request a fresh writer answer with a new model call."),
    "refused_again": ("The writer sent a refused proposal again. Read the reason, then request a fresh answer with a "
                      "new model call."),
}


def one_line(text):
    """Text from a model or a file on one printable line: no newline, no escape sequence."""
    return " ".join("".join(char if char.isprintable() else " " for char in str(text)).split())


def is_drift(data, attention=None):
    return bool(data.get("stale") or (attention and ("drifted" in attention or "--baseline" in attention)))


def stopped_reason(data, attention=None):
    if attention:
        return DRIFT if is_drift(data, attention) else attention
    if data.get("stale"):
        return DRIFT
    if data["stage"] in INTERRUPTED and data["events"]:
        return next((e["note"] for e in reversed(data["events"])
                     if e["to"] == data["stage"] and e["from"] != e["to"]), data["events"][-1]["note"])
    return None


def limit_stop(data):
    """A task blocked at a correction or revision limit."""
    return data.get("stage") == "BLOCKED" and (stopped_reason(data) or "").startswith(LIMIT_STOPS)


def pending_approval(data, attention=None):
    if is_drift(data, attention):
        return "new baseline"
    stage = data["stage"]
    if stage == "PLAN_APPROVAL_REQUIRED":
        return "plan"
    if stage == "FINAL_APPROVAL_REQUIRED":
        return "final"
    if ("baseline" not in data["approvals"] and stage == "REFINED"
            and data.get("refinement", {}).get("outcome", "ready") == "ready"):
        return "scope"
    return None


def working_step(status_command):
    return {"text": WORKING_STEP_TEXT, "commands": [status_command]}


def with_setup_first(step, *, needs_setup, launcher):
    """Prepend setup before model-calling commands while preserving requires_limit."""
    if needs_setup and any(item.split()[1] in LIVE for item in step["commands"]):
        return {**step, "text": step["text"] + f" First give this project your consent: {launcher} setup.",
                "commands": [f"{launcher} setup", *step["commands"]]}
    return step


class StopFacts:
    """stop_decisions.Stop as a saved task has it. Each fact is read only when a decision asks for it."""

    saved_missing_title = False  # only a reader with the saved deliverables can confirm this

    def __init__(self, data, attention=None, *, flow=None, approval=None, following=None,
                 budget_reader=None, crashes_reader=None, active_reader=None, plan_reader=None):
        self.attention, self.approval = attention, approval
        self._data, self._flow, self._following = data, flow, following
        self._budget_reader, self._crashes_reader = budget_reader, crashes_reader
        self._active_reader, self._plan_reader = active_reader, plan_reader

    @property
    def stage(self):
        return self._data["stage"]

    @property
    def resume_stage(self):
        return self._data.get("resume_stage")

    @cached_property
    def reason(self):
        return stopped_reason(self._data)

    @cached_property
    def event_code(self):
        if self.stage in INTERRUPTED and self._data.get("events"):
            event = next((e for e in reversed(self._data["events"])
                          if e["to"] == self.stage and e["from"] != e["to"]), self._data["events"][-1])
            code = event.get("code")
            return code if isinstance(code, str) and code else None
        return None

    @property
    def task_id(self):
        return self._flow.task["id"]

    @property
    def hand_delivered(self):
        return isinstance(self._data.get("delivered_by_hand"), dict)

    @property
    def drift(self):
        return is_drift(self._data, self.attention)

    @property
    def pending_scope(self):
        return bool(self._data.get("pending_scope"))

    @cached_property
    def test_feedback_status(self):
        return feedback_status(self._data)

    @cached_property
    def owner_evidence(self):
        """Whether a terminal owner may accept the evidence a final review missed. The rule is the approval's own."""
        from ..workflow_steps.owner_evidence import eligible
        return eligible(self._data)

    @cached_property
    def limit(self):
        if not limit_stop(self._data):
            return None
        return "plan" if stopped_reason(self._data).startswith("Plan") else "correction"

    @cached_property
    def budget(self):
        if self._budget_reader is not None:
            return self._budget_reader(self._flow, self.reason or "", self._flow.calls_made())
        return None

    @property
    def requires_limit(self):
        return bool(self._following and self._following.get("requires_limit"))

    @cached_property
    def unknown_outcome(self):
        crashes = self._crashes_reader(self._flow) if self._crashes_reader is not None else ()
        return stop_decisions.unclarified_unknown_outcome(self._data, crashes=crashes, reason=self.reason)

    @cached_property
    def plan_step(self):
        return self._plan_reader(self._flow, self.reason) if self._plan_reader is not None else None

    @cached_property
    def active_run(self):
        if self._active_reader is not None:
            return bool(self._active_reader(self._data))
        return False

    @cached_property
    def failure_origin(self):
        cfg = getattr(self._flow, "cfg", None)
        if not isinstance(cfg, dict):
            cfg = {}
        providers = tuple(cfg.get("providers") or ())
        quality = cfg.get("quality") if isinstance(cfg.get("quality"), dict) else {}
        check_names = tuple(
            item["name"] for group in ("checks", "prepare", "derived")
            for item in (quality.get(group) or ())
            if isinstance(item, dict) and isinstance(item.get("name"), str)
        )
        return stop_decisions.timeout_origin(
            self._data, stage=self.stage, resume_stage=self.resume_stage, reason=self.reason,
            providers=providers, check_names=check_names, unknown_outcome=self.unknown_outcome,
        )


def writer_retry_step(stop, *, cmd, can_recheck=False):
    """Offer a fresh answer only when the engine's own stop says a plain resume would repeat the saved one."""
    kind = stop_decisions.replayed_answer(stop)
    if kind is None:
        return None
    if kind == "writer_or_recheck":
        if can_recheck:
            return {"text": "Choose one. Recheck the same candidate or request a fresh writer answer.",
                    "commands": [cmd("resume", "--recheck", live=True),
                                 cmd("resume", "--retry-agent", live=True)]}
        kind = "writer"
    return {"text": FRESH_ANSWER[kind], "commands": [cmd("resume", "--retry-agent", live=True)]}


def independent_quota_step(*, providers, latest, spent, now, label, cmd, format_epoch):
    """Keep configured roles when cross-provider review is required."""
    choice, reset = stop_decisions.independent_quota(providers, latest, spent, now, label)
    reason = "This pipeline requires cross-provider review. Keep the configured providers."
    if choice == "lifted":
        return {"text": f"{reason} The reported limit has lifted. Resume with the current roles.",
                "commands": [cmd("resume", live=True)]}
    advice = (f"Wait until {format_epoch(reset)}, then check status again." if choice == "wait_until" else
              "Wait for quota to return. Check the provider before resuming with the current roles.")
    return {"text": f"{reason} {advice}", "commands": [cmd("status")]}


def quota_step(*, cross_provider, providers, latest, spent, now, label, cmd, format_epoch):
    if cross_provider:
        return independent_quota_step(
            providers=providers, latest=latest, spent=spent, now=now,
            label=label, cmd=cmd, format_epoch=format_epoch,
        )
    available, resets = stop_decisions.other_providers(providers, latest, spent, now)
    if available:
        return {"text": "The provider ran out of quota. Continue on a signed-in provider with available quota.",
                "commands": [cmd("resume", "--provider", name, live=True) for name in available]}
    until = f" until {format_epoch(min(resets))}" if resets else " for quota to return"
    return {"text": f"No alternative provider is available. Wait{until}, then check status again.",
            "commands": [cmd("status")]}


def baseline_step(changes, *, cmd):
    """A changed source, specification or rule set: inspect, refine again, or approve the new baseline."""
    changes = changes or {}
    if changes.get("action") == "inspect":
        return {"text": "Resolve the baseline comparison problem and check status again.",
                "commands": [cmd("status")]}
    if changes.get("action") == "refine":
        if changes["affected_files"] is None:
            return {"text": "No refinement is saved. Refine the task against the current source (one model call).",
                    "commands": [cmd("refine", live=True)]}
        return {"text": "The files of this task, its specification or the rules changed, so the scope must be "
                        "refined again (one model call). Approving a new baseline with "
                        f"{cmd('approve', '--baseline')} would only send the task back to refine.",
                "commands": [cmd("refine", live=True)]}
    return {"text": "See what changed and approve the new baseline. No model is called.",
            "commands": [cmd("approve", "--baseline")]}


def stage_step(data, *, planned, cmd, delivery_reader=None, diff_path=None, patch_step=None):
    """Nothing stands in the way: what the stage the task is at asks of the owner."""
    stage = data["stage"]
    if stage == "BACKLOG":
        return {"text": "Refine the request against the repository (one model call).",
                "commands": [cmd("refine", live=True)]}
    if stage == "REFINED":
        outcome = data.get("refinement", {}).get("outcome", "ready")
        if outcome == "needs_clarification":
            return {"text": "Read the question, then choose one refine command. Replace the example with your answer "
                            "or retry without an answer.",
                    "commands": [cmd("show"), cmd("refine", "--answer", '"your answer"', live=True),
                                 cmd("refine", live=True)]}
        if outcome != "ready":
            return {"text": "Read the outcome and its open questions, then decide whether to refine again.",
                    "commands": [cmd("show"), cmd("refine", live=True)]}
        if "baseline" not in data["approvals"]:
            return {"text": "Read the specification, then approve its scope.",
                    "commands": [cmd("show"), cmd("approve")]}
        is_planned = planned() if callable(planned) else planned
        return {"text": ("Plan the change and have the plan reviewed." if is_planned else
                         "Write the tests and the change, verify them and have the result reviewed."),
                "commands": [cmd("run", live=True)]}
    if stage == "PLAN_APPROVAL_REQUIRED":
        return {"text": "Read the reviewed plan, then approve it.",
                "commands": [cmd("show", "--plan"), cmd("approve")]}
    if stage == "FINAL_APPROVAL_REQUIRED":
        return {"text": "Look at the verified candidate, then approve it.",
                "commands": [cmd("diff"), cmd("approve")]}
    if stage == "COMPLETED":
        info = delivery_reader() if delivery_reader is not None else None
        if info is None:
            return {"text": "Commit the candidate on a branch of its own, or apply it yourself. Nothing is merged "
                            "or pushed for you.",
                    "commands": [cmd("diff"), cmd("commit"), f"git apply --check {diff_path}"]}
        if info["state"] == "unverified":
            return {"text": "The archived patch could not be verified under the current policy.",
                    "commands": [cmd("report")]}
        if info["state"] == "committed":
            return {"text": f"Committed as {info['sha'][:10]}"
                            + (f", in {', '.join(info['branches'])}" if info["branches"] else "")
                            + ". Nothing is merged or pushed for you.", "commands": [cmd("diff")]}
        if info["state"] == "patch":
            text, cmds = patch_step(info)
            return {"text": text, "commands": cmds}
        return {"text": "Not committed yet. Commit the candidate on a branch of its own, or apply it yourself. "
                        "Nothing is merged or pushed for you.",
                "commands": [cmd("diff"), cmd("commit"), f"git apply --check {diff_path}"]}
    return {"text": "Continue the pipeline from here.", "commands": [cmd("resume", live=True)]}


def limit_step(data, *, review_on_verified, cmd):
    """Offer a single targeted correction only for a review of this verified candidate."""
    if review_on_verified:
        return {"text": "Inspect the findings. At a terminal you can approve one extra correction and review.",
                "commands": [cmd("diff"), cmd("resume"),
                             cmd("close", "--delivered-by-hand"), cmd("cancel")]}
    if data.get("edits") or data.get("exported_diff"):
        look, what = cmd("diff"), "the findings and the candidate"
    elif data.get("plan"):
        look, what = cmd("show", "--plan"), "the plan"
    else:
        look, what = cmd("show"), "the task"
    return {"text": f"Read {what}, then finish it yourself or give it up. {NO_NEW_CORRECTION}",
            "commands": [look, cmd("close", "--delivered-by-hand"), cmd("cancel")]}


def raise_limit_step(stop_hint, *, cmd, flags=("--auto",)):
    """Replace the old budget with a placeholder, keeping any pending terminal approvals."""
    options = list(flags)
    if "--max-calls" in options:
        options[options.index("--max-calls") + 1] = "N"
    else:
        options += ["--max-calls", "N"]
    return {"text": stop_hint.explanation(), "requires_limit": True,
            "commands": [cmd("resume", *options)]}


CHECK_FIXES = {
    "configuration_required": "Configure the required check or report group under [quality] in .verrun/verrun.toml",
    "missing_evidence": "Check test discovery and report paths",
    "environment_failure": "Restore the required build runtime, Docker or JDK",
}


def check_step(step, resume_stage, *, cmd):
    """A changed check requires approval. A repair outside the rules can keep the checkpoint."""
    fix = CHECK_FIXES[step]
    baseline = cmd("approve", "--baseline")
    if step == "configuration_required":
        return {"text": f"{fix}, then review and approve the new baseline. "
                        "Verrun reuses saved answers when their inputs are unchanged.",
                "commands": [baseline]}
    if step == "missing_evidence":
        fix += ". A build-only check provides no test evidence"
    else:
        fix += ". Check that the build can access its dependencies"
    retry = ("resume to retry the build checks first. Later steps may call a model."
             if resume_stage in stop_decisions.BUILD_STAGES else
             "resume from the checkpoint. This may call a model.")
    return {"text": f"{fix}. After a fix outside the project rules, {retry} "
                    f"If you changed a check or report under [quality], run {baseline} instead.",
            "commands": [cmd("resume", live=True)]}


SPECIFIC_ACTIONS = {
    "test_feedback": (
        "Replace the quoted text with what the test writer should check in the new test. "
        "This requests one fresh answer for this candidate within the call limit. The approved scope stays the same.",
        ("resume", "--retry-agent", "--test-feedback", "'Describe the expected behavior here'"), True,
    ),
    "test_feedback_used": (
        "The test writer already received feedback for this candidate. "
        "Inspect the test against the specification in a separate worktree.",
        ("worktree",), False,
    ),
    "legacy_test_update": (
        "The developer asked to edit a test missing from the original source. Leave the source alone. "
        "Resume checks the saved candidate and can return its new test once to the test writer before implementation.",
        ("resume",), True,
    ),
    "candidate_test_disputed": (
        "Inspect the candidate test against the specification in a separate worktree. "
        "Repeating the developer call cannot grant test access.",
        ("worktree",), False,
    ),
    "test_source_missing": (
        "Compare the requested test path with the saved candidate. Do not create the file in the source. "
        "A new test belongs to the test writer.",
        ("diff",), False,
    ),
    "full_green": (
        "The quick check failed. Run resume without --auto at a terminal to allow the full checks "
        "and any correction within the limit. Extra model calls need your approval.",
        ("resume",), False,
    ),
    "baseline_failed": (
        "Fix the build failure on the unchanged source, then resume before any model call.",
        ("resume",), True,
    ),
    "outside_scope": (
        "Add the needed files to the specification scope and approve the baseline again.",
        ("approve", "--baseline"), False,
    ),
    "review_evidence": (
        "The review could not confirm the change from the evidence it had. Read its report for what is missing. "
        "Resuming repeats the review without new evidence. A check added under [[quality.checks]] in "
        ".verrun/verrun.toml can supply it, and needs your approval of a new baseline.",
        ("report",), False,
    ),
    "test_writer_disagrees": (
        "The test writer and the developer disagree about a new test. Inspect it against the specification in a "
        "separate worktree. Another resume would only repeat the question.",
        ("worktree",), False,
    ),
    "invalid_model_answer": (
        "The completed model answer did not match the deliverable contract. Request a fresh answer.",
        ("resume", "--retry-agent"), True,
    ),
    "model_unavailable": (
        "Check that the configured model ID is available for the provider, then resume.",
        ("resume",), True,
    ),
    "authentication": (
        "Run setup to sign in to the provider, then resume from the saved checkpoint.",
        ("resume",), True,
    ),
    "permission": (
        "Check provider permissions and workspace access, then resume.",
        ("resume",), True,
    ),
    "test_disputed": (
        "Read the report and decide which is wrong. The command shows the candidate in a folder of its own: correct the "
        "test or the code there, commit it and hand in the commit as shown. RED, GREEN and the final review run again.",
        ("worktree",), False,
    ),
}

OWNER_EVIDENCE = (
    "The build checks passed and the review found no code defect, but it asked for evidence no configured check "
    "produces. Read the report. If you accept that the evidence is missing, approve at a terminal: that makes one "
    "local commit without a model call, and the commit and the receipt say that the review is UNVERIFIED."
)
# Stops that carry a code but go on from the checkpoint. Without a code the note is all there is to go by.
CODED_ACTIONS = {
    "git_config": (
        "Check the Git setting named in the stop message, then retry the local commit.",
        ("commit",), False,
    ),
    "git_signing": (
        "Unlock your signing key and check the signing program, then retry the local commit without another model call.",
        ("commit",), False,
    ),
    "plan_approval": (
        "Check and approve the current plan before starting the writers.",
        ("approve",), False,
    ),
    "provider_independence": (
        "Assign the test writer and developer to different providers, then resume.",
        ("resume",), True,
    ),
    "timeout": (
        "The call or the build passed its time limit. Raise timeout_seconds in .verrun/verrun.toml if the work needs "
        "longer, then resume.",
        ("resume",), True,
    ),
    "process_error": (
        "The provider command failed. Read its error in the report, then continue from the saved checkpoint.",
        ("resume",), True,
    ),
    "unknown_outcome": (
        "An earlier model call was interrupted, and it may have been charged. Resume without --auto at a terminal "
        "to confirm another call.",
        ("resume",), False,
    ),
    "refinement_format": (
        "The refiner's specification was refused twice. Make the request more precise if the reason points to it. "
        "Resume asks the refiner again with a new model call.",
        ("resume",), True,
    ),
    "refinement_scope": (
        "The proposed scope was refused for the reason above. Request a fresh refinement with a new model call.",
        ("resume", "--retry-agent"), True,
    ),
    "red_limit": (
        "The new tests used their corrections. Compare them with the specification before you decide how to go on. "
        "Resuming gives no further correction.",
        ("diff",), False,
    ),
    "writer_no_changes": (FRESH_ANSWER["writer"], ("resume", "--retry-agent"), True),
}


PLAN_ACTIONS = {
    "correct_plan": (
        "The planner corrects the plan within the approved scope, or asks you for the exact addition. Your scope "
        "approval is kept, and a call beyond the approved ones asks you first.",
        ("resume",), True,
    ),
    "fresh_plan": (
        "The plan had its one correction and still does not fit the approved scope. Request a new plan with a new "
        "model call.",
        ("resume", "--retry-agent"), True,
    ),
}


def following_step(stop, *, cmd, baseline_fn, quota_fn, raise_fn, limit_fn, retry_fn, stage_fn, planned_fn):
    """The next step as every client shows it, dispatched from stop_decisions.advised_step."""
    step = stop_decisions.advised_step(stop)
    if step == "finished_by_hand":
        return {"text": "Finished by hand. Nothing more to run.", "commands": [cmd("report")]}
    if step == "baseline":
        return baseline_fn()
    if step == "scope_extension":
        return {"text": "Review the additional scope, then resume the saved work.",
                "commands": [cmd("approve"), cmd("resume", live=True)]}
    if step == "attention":
        return {"text": "Resolve this, then look at the task again.", "commands": [cmd("status")]}
    if step == "quota":
        return quota_fn()
    if step in {"refine", "fix_and_resume"} and stop.event_code in REMEDIES:
        return {"text": "Check the saved request. " + REMEDIES[stop.event_code], "commands": [cmd("show")]}
    if step == "refine":
        cause = SPECIFIC_ACTIONS.get(stop.event_code, ("",))[0].partition(", then resume")
        fix = CHECK_FIXES.get(stop.event_code, cause[0] if cause[1] else "Fix what stopped it")
        return {"text": f"{fix}, then refine the request against the repository (one model call).",
                "commands": [cmd("refine", live=True)]}
    if step == "planned_refinement":
        planned = planned_fn()
        if not planned:
            return {"text": "This task needs a plan. Check the configured pipelines.", "commands": [cmd("models")]}
        return {"text": "Recheck the saved specification with a plan and independent reviews.",
                "commands": [cmd("refine", "--pipeline", planned, live=True)]}
    if step == "raise_limit":
        return raise_fn(stop.budget)
    if step == "limit":
        return limit_fn()
    if step == "fresh_answer":
        return retry_fn(stop)
    if step == "review_evidence" and getattr(stop, "owner_evidence", False):
        return {"text": OWNER_EVIDENCE, "commands": [cmd("report"), cmd("approve")]}
    if step in CHECK_FIXES:
        return check_step(step, stop.resume_stage, cmd=cmd)
    if action := (SPECIFIC_ACTIONS.get(step) or (step == "fix_and_resume" and CODED_ACTIONS.get(stop.event_code)) or
                  PLAN_ACTIONS.get(step)):
        text, args, live = action
        return {"text": text, "commands": [cmd(args[0], *args[1:], live=live)]}
    if (step == "fix_and_resume" and stop.resume_stage == "REFINED"
            and stop.reason == "Refine to a ready specification before approval"):
        return {"text": "Read the open questions before requesting a new refinement.",
                "commands": [cmd("show")]}
    if step in {"resume", "fix_and_resume"}:
        text = ("Continue from the saved checkpoint." if step == "resume"
                else "Fix what stopped it, then continue from the saved checkpoint.")
        return {"text": text, "commands": [cmd("resume", live=True)]}
    return stage_fn()


def resolve_status_state(data, *, attention=None, settled=False, is_delivered=False,
                         changes_reader, timing_reader, next_reader, status_cmd, stop_code_reader):
    """Compute the shared decision for terminal status, --json, Controller and ReadOnlyController.

    Preserves the deliberate difference for `settled`: only the status command passes settled=True,
    so a cancelled task waits for no approval and is not reported as working there.
    """
    cancelled = settled and data["stage"] == "CANCELLED"
    changes = changes_reader() if is_drift(data, attention) and not is_delivered else None
    action = changes["action"] if changes and settled and data["stage"] not in {"CANCELLED", "COMPLETED"} else None
    blocked_approval = action in {"refine", "inspect"}
    approval = None if cancelled or blocked_approval else pending_approval(data, attention)
    timing = timing_reader(data, approval)
    following = working_step(status_cmd) if timing["activity"] == "working" and not attention else next_reader(changes)
    if cancelled and timing["activity"] == "working":
        timing = {**timing, "activity": "cancelled"}
    waiting = approval or timing["approval"]
    label = {"refine": "Needs a new refinement", "inspect": "Needs a baseline check"}.get(action)
    stopped = ("The saved baseline needs a new comparison" if action == "inspect" else
               "The saved baseline changed" if action and not data.get("approvals") else
               stopped_reason(data, attention))
    return {
        "changes": changes,
        "approval": approval,
        "timing": timing,
        "following": following,
        "waiting": waiting,
        "label": label,
        "stopped": stopped,
        "stop_code": stop_code_reader(data, attention, waiting, following),
    }


def build_stop_block(info, *, safe_reader, launcher, setup=None, budget_fallback=None):
    """Build the STOPPED/YOUR DECISION + SAFE + NEXT block from the shared status payload."""
    stage, waiting = info["stage"], None if setup else info.get("needs_approval")
    if stage in {"COMPLETED", "CANCELLED"} or not (setup or stage in {"BLOCKED", "FAILED", "PAUSED"} or waiting):
        return None
    reason = setup[0] if setup else info["stopped"]
    shown = one_line(reason) if reason else f"Waiting for your approval of the {waiting}"
    if shown.startswith(BY_OWNER):
        shown = "You interrupted the run; the checkpoint is saved"
    following = ({"text": "Give this project your consent, then continue.",
                  "commands": [f"{launcher} setup", one_line(setup[1])]} if setup else info["next"])
    if stage == "PAUSED" and not setup and "status_version" not in info and budget_fallback is not None:
        following = budget_fallback(reason, info["model_calls"]["total"]) or following
    text, commands = following["text"], step_commands(following)
    first = ("YOUR DECISION" if waiting else "STOPPED", BOLD_YELLOW if waiting or stage == "PAUSED" else BOLD_RED)
    return [(first[0], [f"{info['id']} · {shown}"], [], first[1]),
            ("SAFE", [safe_reader()], [], BOLD),
            ("NEXT", [text], commands, BOLD_CYAN)]
