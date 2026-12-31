"""Read-only checks for an ordered delivery in its private clone."""
from copy import deepcopy
import json
import re

from .. import __version__, commit, delivery, readiness, together
from ..cli import cli
from ..core import Blocked, State, load_config, require, safe_path, sha, writer_edits
from ..kernel import json_sha
from ..policy import approval_points
from ..feature_plan import scope_matches
from ..policy.candidate import deleted_files
from ..log_safety import read_regular
from ..workflow import Workflow


def load_order(root, local, pin):
    file = safe_path(local, "batch/order.json")
    require(re.fullmatch("[0-9a-f]{64}", pin) and file.is_file(),
            "Run in the prepared clone with the full pin from feature --prepare")
    raw = read_regular(file)
    require(sha(raw) == pin == json.loads(read_regular(safe_path(local, "batch/pin.json"))),
            "The order differs from the owner's pin")
    order = json.loads(raw)
    require(order["version"] in (1, 2) and re.fullmatch("verrun/batch/[0-9a-f]{32}", order["branch"])
            and (root / ".git").is_dir() and not (root / ".git").is_symlink(),
            "Expected an independent feature clone")
    keys = [part["id"] for part in order["parts"]]
    together.usage(keys, order["acceptance"], managed=order["version"] == 2)
    if order["acceptance"] is None:
        require(order["mode"] is order["blob"] is None, "Invalid acceptance lock")
    if order["version"] == 2:
        require(order["choices"] == private_choices(root),
                "The private feature settings changed. Restore the original choices before resuming")
    covered = set()
    prior = set()
    require(not any(part.get("delete_files") for part in order["parts"][:-1]),
            "Only the last part can remove files")
    for part in order["parts"]:
        require(set(part["requires_source"]) <= set(part["dependencies"]) <= prior,
                "Feature parts must depend only on earlier parts")
        prior.add(part["id"])
        if part["test_files"]:
            covered.update(part["requirements"])
    require(covered == set(order["requirements"]), "Missing coverage in the pinned order")
    return order


def private_choices(root):
    local = safe_path(root, ".verrun/verrun.local.toml")
    return sha(read_regular(local)) if local.exists() else None


# Legacy managed orders used the readiness cache key. Recognize only those
# published formats, with every other input recomputed from today's checkout.
LEGACY_RELEASES = ("0.8.0b4", "0.8.0b3", "0.8.0b2", "0.8.0b1")
ORDER_FORMAT = "managed-order-v1"


def setup(cfg, *, engine=ORDER_FORMAT):
    """A change in the active build or cost rules invalidates a started queue. Never save consent."""
    fields = [readiness.settings_digest(cfg, engine=engine), cfg["budget"], cfg["pipelines"],
              cfg["verrun"]["max_correction_iterations"], cfg["classification"]]
    if preferred := cfg["verrun"].get("preferred_pipeline"):
        fields.append({"preferred_pipeline": preferred})
    if policy := approval_points.identity(cfg):
        fields.append(policy)
    return json_sha(fields)


def progress_setup(cfg, plan):
    # Explicitly prepared (v1) clones keep their original release-bound contract.
    return setup(cfg) if plan["version"] == 2 else setup(cfg, engine=__version__)


def matches_progress(cfg, plan, saved):
    if saved == progress_setup(cfg, plan):
        return True
    return plan["version"] == 2 and any(saved == setup(cfg, engine=v) for v in LEGACY_RELEASES)


def checkout(root, order):
    ref = commit.text(root, "symbolic-ref", "-q", "HEAD", local_only=True, check=False)
    require(ref == "refs/heads/" + order["branch"], "The private feature branch is not checked out")
    require(not commit.text(root, "status", "--porcelain", "--untracked-files=all", local_only=True),
            "The private checkout or index changed. Preserve your work and inspect it before continuing")
    return commit.text(root, "rev-parse", "--verify", "HEAD", local_only=True)


def check_policy(cfg, order):
    if "approval_policy" in order:
        require(approval_points.identity(cfg) == order["approval_policy"],
                "Restore the pinned approval requirements or prepare a new feature")


def pinned_part(flow):
    """Read an order even when a person resumes a task outside the batch driver."""
    if flow.task.get("directory"):
        local = safe_path(flow.root, flow.cfg["verrun"]["local_directory"])
        marker = safe_path(local, "batch/pin.json")
        if marker.exists() or safe_path(local, "batch/order.json").exists():
            pin = json.loads(read_regular(marker))
            order = load_order(flow.root, local, pin)
            check_policy(flow.cfg, order)
            return next((p for p in order["parts"] if p["id"] == flow.task["id"]), None)


def require_scope(flow, detail, expected=None):
    """Recheck the order at approval, independently of the refinement prompt."""
    if expected is None:
        expected = pinned_part(flow)
    if expected:
        require(scope_matches(expected, detail),
                "Refined scope differs from the pinned feature. Review the plan before proceeding")


def verify_inputs(root, local, cfg, order, pin):
    """SPEC.md is replaced at refinement. Both the original and its approved successor matter."""
    require(load_order(root, local, pin) == order, "The feature order changed")
    fresh = load_config(root / ".verrun/verrun.toml")
    check_policy(fresh, order)
    require(setup(fresh) == setup(cfg), "Build or budget settings changed during integration")
    head = checkout(root, order)
    if order["acceptance"] is not None:
        # Version 1 already pins the start commit. Its tree covers helpers even for previously prepared clones.
        try:
            locked = together.acceptance_files(root, cfg, order["acceptance"], head)
        except together.Usage as exc:
            raise Blocked(str(exc)) from exc
        require(locked.entries[order["acceptance"]] == (order["mode"], order["blob"])
                and locked.identity == together.entry_at(root, order["start"], locked.anchor),
                "The owner's acceptance check or its support files changed")
    stages = {}
    for part in order["parts"]:
        key = part["id"]
        task = cfg["tasks"].get(key)
        require(task and not together.busy(local, key), f"{key} is missing or in use")
        folder = safe_path(local, f"tasks/{key}")
        raw = read_regular(safe_path(folder, "intake.json"))
        require(sha(raw) == part["intake"] and task["dependencies"] == part["dependencies"]
                and task.get("requires_source", []) == part["requires_source"], f"{key} intake changed")
        state = State(safe_path(local, key), task)
        data = state.data
        spec = sha(read_regular(safe_path(folder, "SPEC.md")))
        allowed = {data.get("task_hash", part["spec"])}
        pending = data.get("pending_refinement")
        if pending and not data.get("approvals"):
            allowed.add(pending["artifact"]["sha256"])
        require(spec in allowed, f"{key} specification changed")
        if spec != part["spec"]:
            history = safe_path(state.directory, f"history/spec-{part['spec']}.md")
            require(history.is_file() and sha(read_regular(history)) == part["spec"],
                    f"{key} has no matching original specification")
        if data.get("refinement") and data["refinement"].get("outcome") == "ready":
            require(scope_matches(part, data["refinement"]), f"{key} scope differs from the pinned order")
        stages[key] = data["stage"]
    return head, stages


def delivered_files(part, data):
    """A declared scope permits edits. A promised new file must actually be among them."""
    manifest = data["baseline"]["manifest"]
    scope = set(part["test_files"] + part["implementation_files"])
    deleted = deleted_files(data)
    if deleted != set(part.get("delete_files", ())):
        return False
    changed = set(commit.differing(writer_edits(data), manifest, deleted))
    missing = {p for p in scope if manifest.get(p, {}).get("kind", "M") == "M"}
    return missing <= changed <= scope


def prove(root, local, cfg, part, base):
    key = part["id"]
    task = deepcopy(cfg["tasks"][key])
    state = State(safe_path(local, key), task)
    flow = Workflow(root, cfg, task, state, None, None)
    try:
        if state.data["stage"] == "COMPLETED" and not delivery.ref_exists(root, "refs/heads/" + commit.branch(key)):
            require(not state.data.get("engine_commit"),
                    f"The recorded branch for {key} is missing. Restore {commit.branch(key)} at the recorded commit.")
            raise Blocked(f"{key} is approved but has no local commit. Run {cli()} commit {key} "
                          "in this feature clone, then repeat the same run-all command.")
        tip = delivery.verified_delivery(flow)
        require(tip and state.data["baseline"]["commit"] == base and commit.commit_parents(root, tip) == [base]
                and commit.candidate_evidence(state.data, flow.candidate_hash())["tests"] > 0,
                f"{key} needs a verified delivery built on the previous part")
        detail = state.data["approvals"]["final"]["binding"]["scope"]
        require(scope_matches(part, detail), f"{key} final scope differs from the pinned order")
        require(delivered_files(part, state.data), f"{key} did not deliver the planned files")
        return tip
    except Blocked:
        raise
    except together.EVIDENCE_ERRORS as exc:
        raise Blocked(f"{key} has no matching verified delivery on the expected parent") from exc
