"""Let two writers see the same approved source and plan. Apply deliveries in stage order."""
from concurrent.futures import ThreadPoolExecutor

from ..core import require

GENERATION = 4


def current(flow):
    level = flow.data.get("prompt_context")
    return type(level) is int and level >= GENERATION and flow.task.get("verification") == "green"


def separate(flow):
    return current(flow) and flow.planned() and bool(flow.task.get("test_files"))


def snapshot(flow, stage, edited):
    if not edited:
        return None
    edits = flow.data["edits"]
    if stage == "tests" and current(flow):
        return {p: edits[p] for p in flow.task["test_files"] if p in edits}
    return edits


def implementation_context(flow):
    return {**flow.plan_notes(), "Independent implementation": (
        "Work from the approved specification and plan on the unchanged source. "
        "The test writer works separately. Implement only your assigned files. "
        "The controller combines both deliveries before the build.")}


def _slot(flow, stage, role, paths, context):
    binding = {**flow.binding(), "stage": stage}
    return flow.saved_call(stage, role, flow.model_for(role), binding, paths, context)[2:]


def tests(flow, context, edited):
    files = flow.task["test_files"]
    if (not separate(flow) or edited or not flow.auto or not flow.cfg["verrun"]["parallel_reviews"]
            or getattr(flow, "stop_before", None) == "IMPLEMENTATION" or not flow.task["implementation_files"]
            or flow.data.get("red_feedback") or flow.data.get("corrections") or flow.test_updates()
            or flow.implementation_role() != "developer" or flow.progress_tests()
            or "set_aside" in flow.data or getattr(flow, "test_feedback", None)):
        return flow.invoke("tests", "test_writer", files, context, edited=edited)
    require(flow.has_approval("plan"), "Approve the current plan before starting both writers",
            code="plan_approval")
    # No call has been recorded yet, so role history alone cannot enforce separation within the pair.
    if flow.cfg["pipelines"][flow.pipeline].get("independence", "provider") == "provider":
        require(flow.model_for("test_writer")["provider"] != flow.model_for("developer")["provider"],
                "Assign different providers to the test writer and developer, then resume.",
                code="provider_independence")
    pair = [("tests", "test_writer", files, context),
            ("implement", "developer", flow.task["implementation_files"], implementation_context(flow))]
    slots = [_slot(flow, *call) for call in pair]
    pending = [(stage, role) for (stage, role, _, _), (_, saved) in zip(pair, slots) if not saved]
    if pending:
        flow.keep_limit(len(pending))
        for _, role in pending:
            flow.ready(flow.model_for(role))
        flow.spend([flow.call(stage, role) for stage, role in pending], defer_start=True)
    with ThreadPoolExecutor(max_workers=2) as pool:
        checking, writing = [pool.submit(flow.invoke, *call, reserved=not saved)
                             for call, (_, saved) in zip(pair, slots)]
        try:
            result = checking.result()
            # Wait before any candidate mutation. A developer error belongs to the implementation
            # checkpoint, after successful tests have been saved and can survive a resume.
            writing.exception()
        except KeyboardInterrupt:
            flow.providers.cancel.set()
            raise
    flow.pending_writer = slots[1][0], writing
    return result


def implementation(flow, stage, role, context, because):
    pair = getattr(flow, "pending_writer", None)
    flow.pending_writer = None
    files = flow.task["implementation_files"]
    isolated = stage == "implement" and role == "developer" and separate(flow)
    if isolated and pair and not because and pair[0] == _slot(flow, stage, role, files, context)[0]:
        return pair[1].result()
    return flow.invoke(stage, role, files, context, edited=not isolated, because=because)
