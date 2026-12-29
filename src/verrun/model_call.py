"""One provider call, shared by tasks and suggestions. The caller owns authorisation and budgets."""
from contextlib import contextmanager
import json
import os
import shutil
import time

from . import call_budget, log_safety, scope_requests
from .core import Blocked, atomic_write, now, require, tree_signature, write_json
from .metrics import checkout_quota, engine_identity, exhausted, plain_lines, reported_quota
from .providers import ProcessFailure, failure_kind, redact
from .workflow_context import AGENTS_LIMIT


engine_identity()  # Capture the loaded engine before either caller starts a run.
AGENTS_READ = 64 * 1024  # bytes of it that are read at all: far above the limit, and a bound on the search


def read_agents(root):
    """What the repository's AGENTS.md gives a prompt right now: {"text", "cut"}, or None for no usable file.

    Read from the repository root and never through a link. At most AGENTS_READ bytes are read and searched
    for credential-shaped text, and at most AGENTS_LIMIT bytes of the result are kept. The cut comes after
    the replacement, so a secret that straddles the limit is replaced whole, never cut in half and let through.
    """
    path = root / "AGENTS.md"
    try:
        if path.is_symlink() or not path.is_file():
            return None
        with path.open("rb") as file:
            raw = file.read(AGENTS_READ)
    except OSError:
        return None
    text = redact(raw.decode("utf-8", errors="replace"))
    if not text.strip():
        return None
    data = text.encode()
    cut = len(data) > AGENTS_LIMIT or len(raw) == AGENTS_READ
    # A character that straddles the limit is dropped whole.
    return {"text": data[:AGENTS_LIMIT].decode("utf-8", errors="ignore") if cut else text, "cut": cut}


def require_quota(local, model):
    """Stop before a call the provider has said it will refuse.

    The provider said with an earlier call in this checkout that it refuses calls until a given time. Asking
    again before then would count a call and get the same answer, so the caller stops here instead. Every call
    of one checkout shares the provider subscription, so the reports of every task and of verrun suggest count:
    each is a result.json two folders below the local directory."""
    lifts = exhausted(checkout_quota(local).get(model["provider"]), int(time.time()))
    if lifts:
        failure = ProcessFailure("quota", model["provider"])
        failure.provider, failure.resets_at = model["provider"], lifts
        raise failure


@contextmanager
def recorded_call(run_dir, record, work, model, timer, shown):
    """What surrounds one model call, for a task and for verrun suggest alike.

    The record is written before the call starts and replaced when it returns. A process killed while the model
    works has still used the call: this record is what then counts it against --max-calls and shows it. However
    the call ends, the provider's own log is cleaned, the record is saved and the copy the model read is removed.
    shown(path) is how a file of the run is named to the owner."""
    interrupted = {"unfinished": True, "failure_kind": "interrupted",
                   "failure": "The call was interrupted before its result was saved"}
    write_json(run_dir / "result.json", {**record, **interrupted})
    try:
        yield
    except scope_requests.Requested:
        record["verdict"] = "SCOPE_REQUIRED"
        raise
    except (Blocked, ProcessFailure) as error:
        record["failure"] = str(error)
        if isinstance(error, ProcessFailure):
            record["failure_kind"] = error.kind
            if call_budget.cancelled_without_result(record):
                record.update(interrupted)
            error.provider = model["provider"]
            lifts = exhausted(record.get("quota"), int(time.time()))
            if error.kind == "quota" and lifts:
                error.resets_at = lifts
        raise
    except BaseException:
        if "exit_code" not in record:
            record.update(interrupted)  # Ctrl-C or a crash before the provider returned a known result
        raise
    finally:
        record["finished_at"] = now()
        record.setdefault("seconds", round(time.monotonic() - timer, 3))
        native_log, clean = run_dir / "antigravity.log", False
        try:  # each step also when the one before it failed or was interrupted
            clean = log_safety.clean_native_log(native_log)
        finally:
            try:
                write_json(run_dir / "result.json", record)
            finally:
                try:
                    shutil.rmtree(work)
                finally:
                    if not clean and os.path.lexists(native_log):  # replaces the error of the call, which the record has
                        raise Blocked(f"Delete {shown(native_log)} yourself: the "
                                      "provider's log may hold a credential and could be neither cleaned nor removed")


def snapshot_edits(changes, work, allowed):
    """Translate only exact spellings of this call's approved paths, before validation and caching.

    Do not resolve or clean a path supplied by a writer. Every other spelling still reaches the
    ordinary refusal checks. Leave the provider's original answer and all edit text untouched.
    """
    if not allowed or not isinstance(changes, list) or not work.is_absolute():
        return changes
    aliases = {f"{work}/{path}": path for path in allowed}
    edits = []
    for change in changes:
        if isinstance(change, dict):
            change = change.copy()
            for key in (("path", "source_path") if change.get("op") == "move_block" else ("path",)):
                value = change.get(key)
                if isinstance(value, str) and value in aliases:
                    change[key] = aliases[value]
        edits.append(change)
    return edits


def answer(providers, role, model, prompt, work, schema, run_dir, record, signature, allowed=()):
    """One start of the provider's CLI, inside recorded_call: its logs saved redacted, what it reported about the
    call recorded, the copy it read checked for writing, and its report redacted as it may be saved.
    Returns the provider's result, its answer and that report."""
    result = providers.invoke(role, model, prompt, work, schema)
    for stream in ("stdout", "stderr"):
        atomic_write(run_dir / f"{stream}.log", log_safety.saved_log(getattr(result.process, stream)))
    quota = reported_quota(result.process.stdout)
    if quota:
        record["quota"] = quota
    record.update(command=result.process.argv, exit_code=result.process.code,
                  seconds=result.process.duration, model=result.model,
                  usage=result.usage, session=result.session)
    if result.error or result.process.code:
        if (quota or {}).get("status") == "rejected":
            fault = "quota"  # the provider said it refuses calls, whatever the words say
        else:  # the JSON events of stdout are not searched: they hold what the model wrote and read
            fault = failure_kind(f"{result.error or ''}\n{result.process.stderr}\n"
                                 + plain_lines(result.process.stdout))
        raise ProcessFailure(fault, role, result.process)
    require(not result.model or result.model == model["model"],
            "Provider returned a different model from the requested identifier",
            code="invalid_model_answer")
    require(tree_signature(work) == signature, "Agent wrote to its read-only review snapshot")
    payload = dict(result.data or {})
    require(isinstance(payload.get("report"), str), "Missing agent report", code="invalid_model_answer")
    try:
        json.dumps(payload, ensure_ascii=False).encode()
    except UnicodeEncodeError as error:  # half a surrogate pair: JSON can escape it, no file can hold it
        raise Blocked("The answer holds text that is not valid Unicode") from error
    if "changes" in payload:
        payload["changes"] = snapshot_edits(payload["changes"], work, allowed)
    return result, payload, log_safety.redact_saved(payload["report"])
