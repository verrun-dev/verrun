"""Controller shared by IDE hosts and the line-oriented JSON-RPC transport.

The transport cannot assert ownership. Only the host supplies a confirmation callback.
"""
from contextlib import redirect_stdout
from io import StringIO
import json
import subprocess
from pathlib import Path

from .core import Blocked, State, VerrunError, json_sha, load_config, require, safe_path
from .intake import load_tasks
from .providers import redact
from .task_views import operator_status

REQUEST_LIMIT = 64 * 1024
APPROVALS = {"REFINED": "baseline", "PLAN_APPROVAL_REQUIRED": "plan", "FINAL_APPROVAL_REQUIRED": "final"}
FIELDS = {"status": set(), "events": {"cursor"}, "diff": set(), "approval": set(),
          "approve": {"kind", "digest", "decision"}}


class _ProjectReader:
    def __init__(self, root, make_flow, inspect):
        self.root = Path(root).resolve()
        self.make_flow = make_flow
        self.inspect = inspect

    def project(self):
        cfg = load_config(self.root / ".verrun/verrun.toml")
        load_tasks(self.root, cfg)
        return cfg, safe_path(self.root, cfg["verrun"]["local_directory"])

    def task_state(self, params):
        key = params.get("task")
        require(isinstance(key, str) and key, "A task ID is required")
        cfg, local = self.project()
        task = next((t for t in cfg["tasks"].values() if t["id"] == key), None)
        require(task, "Unknown task")
        return cfg, task, State(safe_path(local, key), task)

    def status(self, flow):
        from . import views

        flow.collect_runs()
        return views.status(flow, self.inspect(flow), settled=True)


def event_page(state, params):
    cursor = params.get("cursor", 0)
    events = state.data["events"]
    require(type(cursor) is int and 0 <= cursor <= len(events), "Invalid event cursor")
    page = events[cursor:cursor + 100]
    return {"task": params["task"], "events": page, "cursor": cursor + len(page), "stage": state.data["stage"]}


def selected(record, fields):
    """Never forward a nested record, a command, a note or an unrecognised field."""
    return {key: record[key] for key in fields if key in record and
            (record[key] is None or isinstance(record[key], (str, int, float)))}


class ReadOnlyController(_ProjectReader):
    """A separate protocol with no approval callback or route to a write operation."""
    fields = {
        "list": set(),
        "status": {"task"},
        "operator_status": {"task"},
        "events": {"task", "cursor"},
        "report": {"task"},
    }

    def call(self, method, params):
        require(method in self.fields and isinstance(params, dict) and set(params) <= self.fields[method],
                "Unknown method or parameter")
        version = {"schema_version": 1}
        if method == "list":
            cfg, local = self.project()
            # No titles or commit lookups: a list needs only the registration and saved stage.
            tasks = []
            for item in cfg["tasks"].values():
                stage = State(safe_path(local, item["id"]), item).data["stage"]
                tasks.append({"id": item["id"], "stage": stage, "kind": item.get("kind"),
                              "priority": item.get("priority")})
            return {**version, "tasks": tasks}
        if method == "operator_status":
            key = params.get("task")
            require(isinstance(key, str) and key, "A task ID is required")
            cfg, local = self.project()
            task = next((t for t in cfg["tasks"].values() if t["id"] == key), None)
            require(task, "Unknown task")
            task_dir = safe_path(local, key)
            try:
                state = State(task_dir, task)
                info = self.status(self.make_flow(self.root, cfg, task, state))
                return operator_status.operator_status_from_status(info)
            except (
                OSError,
                ValueError,
                TypeError,
                KeyError,
                AttributeError,
                RecursionError,
                VerrunError,
                subprocess.SubprocessError,
            ):
                return operator_status.unavailable_operator_status(task["id"])
        cfg, task, state = self.task_state(params)
        if method == "events":
            page = event_page(state, params)
            return {**version, **page, "events": [selected(e, ("from", "to", "at")) for e in page["events"]]}
        if method == "report":
            fields = ("gate", "passed", "at", "tests", "errors", "failures", "skipped")
            return {**version, "task": task["id"], "stage": state.data["stage"],
                    "gates": [selected(gate, fields) for gate in state.data.get("gates", [])]}
        info = self.status(self.make_flow(self.root, cfg, task, state))
        fields = ("source_changed", "specification_changed", "policy_changed", "affected_files",
                  "scope_rejected", "action")
        changes = selected(info.get("baseline_changes", {}), fields)
        next_round = info.get("next_round")
        round_fields = ("stage", "reason", "purpose", "used", "reserved", "needed", "extra",
                        "limit", "minimum_total", "recommended_action")
        include_round = (info.get("stop_code") == "call_limit"
                         or (isinstance(next_round, dict) and next_round.get("reason") in {"call_limit", "extra_calls"}))
        safe_round = selected(next_round, round_fields) if include_round and isinstance(next_round, dict) else None
        return {**version, **selected(info, ("id", "stage", "stop_code")),
                **({"baseline_changes": changes} if changes else {}),
                **({"next_round": safe_round} if safe_round else {}),
                "needs_approval": bool(info["needs_approval"]), "model_calls": info["model_calls"]["total"]}


class Controller(_ProjectReader):
    fields = FIELDS

    def __init__(self, root, make_flow, inspect, confirm=None):
        super().__init__(root, make_flow, inspect)
        self.confirm = confirm

    def call(self, method, params):
        require(method in FIELDS and isinstance(params, dict) and set(params) <= FIELDS[method] | {"task"},
                "Unknown method or parameter")
        cfg, task, state = self.task_state(params)
        key, directory = task["id"], state.directory
        if method == "events":
            return event_page(state, params)
        if method != "approve":
            flow = self.make_flow(self.root, cfg, task, state)
            if method == "status":
                return self.status(flow)
            flow.prepare(write=False)
            if method == "diff":
                return {"task": key, "diff": flow.diff_text(), "candidate": flow.candidate_hash()}
            return self.subject(flow)
        require(self.confirm and params.get("decision") == "approve", "Approval requires an owner decision")
        state.command = "approve"
        with state.lock():
            # Reload everything after obtaining the same lock as the CLI. A digest is not consent.
            cfg, location = self.project()
            current = next((t for t in cfg["tasks"].values() if t["id"] == key), None)
            require(current and safe_path(location, key) == directory, "Task moved")
            flow = self.make_flow(self.root, cfg, current, State(directory, current))
            flow.prepare(write=False)
            shown = self.subject(flow)
            require(params.get("kind") == shown["kind"] and params.get("digest") == shown["digest"],
                    "Approval subject changed. Request a new preview")

            def confirm(kind, binding):
                require(kind == shown["kind"] and binding == shown["binding"], "Approval subject changed")
                return self.confirm(kind, binding, shown["summary"])

            approved = flow.approve(shown["kind"], confirm)
            if approved and shown["kind"] == "baseline":
                flow.grant(shown["calls"])
            return {"task": key, "approved": approved, "digest": shown["digest"], "stage": flow.data["stage"]}

    def subject(self, flow):
        from . import views

        kind = APPROVALS.get(flow.data["stage"])
        require(kind and not flow.data.get("stale"), "No current approval at this stage")
        # Baseline approval leaves the stage at REFINED. Replaying it would reset the call budget.
        require(kind not in flow.data["approvals"], "This approval is already recorded")
        binding = flow.approval_value(kind)
        subject = {"root": str(self.root), "task": flow.task["id"], "kind": kind, "binding": binding}
        if kind == "baseline":
            # Role assignments can change independently of the source and policy hashes.
            subject["calls"] = flow.planned_calls()
        summary = views.approval_summary(flow, kind, binding, verbose=True, calls=subject.get("calls"))
        require(isinstance(summary, str) and summary, "Approval preview unavailable")
        if kind == "baseline" and (warning := flow.scope_warning()):
            summary += f"\n\n{warning}."
        return {**subject, "digest": json_sha(subject), "summary": summary}


def serve(controller, source, output):
    """One JSON-RPC 2.0 request per line. Poll events with a cursor while a workflow is running."""
    while line := source.readline(REQUEST_LIMIT + 1):
        key = None
        parsed = False
        try:
            if len(line) > REQUEST_LIMIT:
                while line and not line.endswith("\n"):
                    line = source.readline(REQUEST_LIMIT + 1)
                raise Blocked("Request too long")
            request = json.loads(line)
            parsed = True
            require(isinstance(request, dict) and set(request) <= {"jsonrpc", "id", "method", "params"}
                    and request.get("jsonrpc") == "2.0"
                    and type(request.get("id")) in {str, int} and isinstance(request.get("method"), str),
                    "A JSON-RPC 2.0 request with an ID is required")
            key = request["id"]
            if request["method"] not in controller.fields:
                reply = {"error": {"code": -32601, "message": "Unknown method"}}
            else:
                with redirect_stdout(StringIO()):
                    result = controller.call(request["method"], request.get("params", {}))
                reply = {"result": result}
        except subprocess.SubprocessError:
            reply = {"error": {"code": -32603, "message": "Repository command failed"}}
        except (ValueError, TypeError, KeyError, AttributeError, OSError, RecursionError, VerrunError) as error:
            code = -32700 if not parsed and isinstance(error, json.JSONDecodeError) else -32602
            reply = {"error": {"code": code,
                               "message": ("Invalid request or unreadable task" if isinstance(controller, ReadOnlyController)
                                           else redact(str(error))[:512])}}
        print(json.dumps({"jsonrpc": "2.0", "id": key, **reply}, ensure_ascii=True), file=output, flush=True)
    return 0
