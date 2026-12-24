"""Controller shared by IDE hosts and the line-oriented JSON-RPC transport.

The transport cannot assert ownership. Only the host supplies a confirmation callback.
"""
from contextlib import redirect_stdout
from io import StringIO
import json
import subprocess
from pathlib import Path

from . import views
from .core import Blocked, State, VerrunError, json_sha, load_config, require, safe_path
from .intake import load_tasks
from .providers import redact

REQUEST_LIMIT = 64 * 1024
APPROVALS = {"REFINED": "baseline", "PLAN_APPROVAL_REQUIRED": "plan", "FINAL_APPROVAL_REQUIRED": "final"}
FIELDS = {"status": set(), "events": {"cursor"}, "diff": set(), "approval": set(),
          "approve": {"kind", "digest", "decision"}}


class Controller:
    def __init__(self, root, make_flow, inspect, confirm=None):
        self.root = Path(root).resolve()
        self.make_flow = make_flow
        self.inspect = inspect
        self.confirm = confirm

    def project(self):
        cfg = load_config(self.root / ".verrun/verrun.toml")
        load_tasks(self.root, cfg)
        return cfg, safe_path(self.root, cfg["verrun"]["local_directory"])

    def call(self, method, params):
        require(method in FIELDS and isinstance(params, dict) and set(params) <= FIELDS[method] | {"task"},
                "Unknown method or parameter")
        key = params.get("task")
        require(isinstance(key, str) and key, "A task ID is required")
        cfg, local = self.project()
        task = next((t for t in cfg["tasks"].values() if t["id"] == key), None)
        require(task, "Unknown task")
        directory = safe_path(local, key)
        state = State(directory, task)
        if method == "events":
            cursor = params.get("cursor", 0)
            events = state.data["events"]
            require(type(cursor) is int and 0 <= cursor <= len(events), "Invalid event cursor")
            page = events[cursor:cursor + 100]
            return {"task": key, "events": page, "cursor": cursor + len(page), "stage": state.data["stage"]}
        if method != "approve":
            flow = self.make_flow(self.root, cfg, task, state)
            if method == "status":
                flow.collect_runs()
                return views.status(flow, self.inspect(flow), settled=True)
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
        try:
            if len(line) > REQUEST_LIMIT:
                while line and not line.endswith("\n"):
                    line = source.readline(REQUEST_LIMIT + 1)
                raise Blocked("Request too long")
            request = json.loads(line)
            require(isinstance(request, dict) and request.get("jsonrpc") == "2.0"
                    and type(request.get("id")) in {str, int} and isinstance(request.get("method"), str),
                    "A JSON-RPC 2.0 request with an ID is required")
            key = request["id"]
            if request["method"] not in FIELDS:
                reply = {"error": {"code": -32601, "message": "Unknown method"}}
            else:
                with redirect_stdout(StringIO()):
                    result = controller.call(request["method"], request.get("params", {}))
                reply = {"result": result}
        except subprocess.SubprocessError:
            reply = {"error": {"code": -32603, "message": "Repository command failed"}}
        except (ValueError, TypeError, KeyError, OSError, RecursionError, VerrunError) as error:
            reply = {"error": {"code": -32700 if isinstance(error, json.JSONDecodeError) else -32602,
                               "message": redact(str(error))[:512]}}
        print(json.dumps({"jsonrpc": "2.0", "id": key, **reply}, ensure_ascii=True), file=output, flush=True)
    return 0
