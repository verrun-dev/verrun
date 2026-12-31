"""Turn one request, a sentence or a whole Markdown file, into checked parts of a feature plan.

    compose(root, cfg, request, *, ask) -> Composition

The model proposes the parts. IDs, order, carried files and source dependencies are derived in `dependencies`.
This module checks the result against the same rules as an owner's own plan, and gives a refusal back to the
model at most REPAIRS times. A conflict with the project's policy stops at once. It writes no file, registers no task and starts no provider: `ask` does the call,
and the caller owns its budget, its consent and what happens to the plan.
"""
from copy import deepcopy
from dataclasses import dataclass, field, replace
import json
import re
from types import SimpleNamespace

from .. import commit, feature_plan, intake
from ..core import Blocked, require
from ..discovery import discovery
from ..log_safety import redact_history
from ..policy.verification_choice import VerificationConflict, choose
from ..prompts import fill
from ..technologies._feature_requests import SYSTEMS
from ..workflow_context import PromptContext
from . import dependencies
from .feature_routing import requests_preserve
from .plan_advice import REMEDIES

REPAIRS = 2
MAX_PARTS = 12
SPEC_BYTES = 28_000      # a part is registered with this text, a file list and at most 32 KB in total
EVIDENCE_CHARS = 24_000
REFUSAL_CHARS = 1_500
ANSWER_CHARS = 60_000


def _object(**properties):
    # Every key is required: the strict schema mode of the providers has no optional keys.
    return {"type": "object", "additionalProperties": False, "required": list(properties), "properties": properties}


_TEXT = {"type": "string"}
_TEXTS = {"type": "array", "items": _TEXT}
_PART_PROSE = {"problem", "current", "desired", "constraints", "out_of_scope"}
SCHEMA = _object(
    requirements={"type": "array", "items": _object(id=_TEXT, text=_TEXT)},
    assumptions=_TEXTS,
    scaffold={"anyOf": [{"type": "null"}, _object(system={"type": "string", "enum": sorted(SYSTEMS)}, module=_TEXT)]},
    parts={"type": "array", "items": _object(
        title=_TEXT, requirements=_TEXTS, depends_on={"type": "array", "items": {"type": "integer"}},
        implementation_files=_TEXTS, test_files=_TEXTS, deletes=_TEXTS,
        problem=_TEXT, current=_TEXT, desired=_TEXT, constraints=_TEXT, out_of_scope=_TEXT,
        risk={"type": "string", "enum": list(intake.RISKS)},
        criteria={"type": "array", "items": _object(result=_TEXT, evidence=_TEXT)})})


@dataclass(frozen=True)
class Composition:
    kind: str                    # "single": give the request to the ordinary task flow. "plan": run the parts
    document: dict               # the feature plan, with "scaffold" beside its parts when a module is needed
    planned: dict                # what the check returned for the document without "scaffold"
    calls: int
    refusals: tuple = ()         # what the model was told, in order
    specs: dict = field(default_factory=dict)    # part ID -> specification with every section a refinement needs
    details: dict = field(default_factory=dict)  # part ID -> {"title", "risk", "verification"}
    assumptions: tuple = ()


def for_task(specification, part_id, task_id):
    """A specification names its task. The parts get their real task IDs when they are registered."""
    return specification.replace(f"# {part_id}: ", f"# {task_id}: ", 1)


def _prose(value):
    """Remove discretionary word breaks only between letters. All other controls still fail validation."""
    if not isinstance(value, str) or "\u00ad" not in value:
        return value
    return "".join(c for i, c in enumerate(value)
                   if not (c == "\u00ad" and 0 < i < len(value) - 1
                           and value[i - 1].isalpha() and value[i + 1].isalpha()))


def _shape(value, schema, where="answer"):
    """Return a checked copy, leaving the original model response intact for diagnostics."""
    if "anyOf" in schema:
        return None if value is None else _shape(value, schema["anyOf"][1], where)
    kind = schema["type"]
    if kind == "object":
        require(isinstance(value, dict) and set(value) == set(schema["required"]),
                f"{where} must have exactly {', '.join(schema['required'])}")
        return {key: _shape(_prose(value[key]) if key in _PART_PROSE else value[key], inner, f"{where}.{key}")
                for key, inner in schema["properties"].items()}
    elif kind == "array":
        require(isinstance(value, list) and len(value) <= 500, f"{where} must be a list")
        return [_shape(item, schema["items"], f"{where}[{index}]") for index, item in enumerate(value)]
    elif kind == "integer":
        require(type(value) is int, f"{where} must be a whole number")
    else:
        require(isinstance(value, str) and all(c.isprintable() or c in "\n\t" for c in value),
                f"{where} must be plain text")
        require("enum" not in schema or value in schema["enum"], f"{where} must be one of {schema.get('enum')}")
    return value


def _scaffold(value, tree):
    if value is None:
        return None
    system, module = value["system"], value["module"]
    require(feature_plan.valid_scaffold(value), "scaffold.module must be one plain folder name")
    require(SYSTEMS[system] in tree, f"scaffold.system {system} needs {SYSTEMS[system]} in the repository root")
    require(not any(name.casefold() == module or name.casefold().startswith(module + "/") for name in tree),
            "scaffold.module exists already: use its files and set scaffold to null")
    return {"system": system, "module": module}


def _with_module(cfg, scaffold):
    """The settings as they are once the module is registered. The project's own settings stay as they are."""
    if scaffold is None:
        return cfg
    changed = {**cfg, "workspace": deepcopy(cfg["workspace"]), "quality": deepcopy(cfg["quality"])}
    changed["workspace"]["prefixes"].append(scaffold["module"] + "/")
    if changed["quality"].get("modules"):
        known = changed["quality"]["modules"]
        # Folders written out per module hold for the new one too. A pattern such as * covers it already.
        beside = lambda folders: tuple(dict.fromkeys([*folders, *(
            (scaffold["module"], *folder[1:]) for folder in folders if len(folder) > 1 and folder[0] in known)]))
        rules = cfg["file_rules"]
        changed["file_rules"] = replace(rules, production_directories=beside(rules.production_directories),
                                        test_directories=beside(rules.test_directories))
        changed["quality"]["modules"] = [*known, scaffold["module"]]
    return changed


def _document(answer, tree):
    """The plan of an answer. The model gives intent and files, and the bookkeeping is derived here."""
    require(answer["parts"] and len(answer["parts"]) <= MAX_PARTS, f"parts must hold 1 to {MAX_PARTS} parts")
    names = [item["id"] for item in answer["requirements"]]
    writes = []
    for index, raw in enumerate(answer["parts"]):
        files = [path for path in raw["implementation_files"] if path != intake.CHANGELOG]
        require(files, f"parts[{index}].implementation_files must name at least one file")
        writes.append(files)
    derived = dependencies.derive([(raw["depends_on"], files + raw["test_files"])
                                   for raw, files in zip(answer["parts"], writes, strict=True)], tree)
    parts = []
    for raw, files, links in zip(answer["parts"], writes, derived, strict=True):
        part = {"id": links.id, "title": intake.clean_title(raw["title"]), "requirements": raw["requirements"],
                "dependencies": links.dependencies, "requires_source": links.requires_source,
                "implementation_files": files, "test_files": raw["test_files"], "carries": links.carries}
        if raw["deletes"]:
            part["deletes"] = raw["deletes"]
        parts.append(part)
    return {"version": feature_plan.VERSION, "requirements": names, "parts": parts}


def _criteria(cfg, raw, where):
    """Only a test file of the part or a configured check is ever run, so nothing else can prove a result."""
    checks = [check["name"] for check in cfg["quality"].get("checks") or []]
    require(raw["criteria"], f"{where}.criteria must hold at least one checkable result")
    for index, item in enumerate(raw["criteria"]):
        require(item["result"].strip(), f"{where}.criteria[{index}].result is empty")
        require(item["evidence"] in raw["test_files"] or item["evidence"] in checks,
                f"{where}.criteria[{index}].evidence must be one of the part's test_files or a configured check: "
                + ", ".join(checks))


def _specification(answer, raw, part, verification):
    wanted = {item["id"]: item["text"] for item in answer["requirements"]}
    code = lambda paths: "\n".join(f"- `{path}`" for path in paths) or "None"
    proof = {f"AC{number}": item for number, item in enumerate(raw["criteria"], 1)}
    sections = {
        "Problem": raw["problem"],
        "User value": "\n".join(f"- {wanted[name]}" for name in part["requirements"]),
        "Current behavior": raw["current"],
        "Desired behavior": raw["desired"],
        "Requirements": "\n".join(f"- {name}: {wanted[name]}" for name in part["requirements"]),
        "Acceptance criteria": "\n".join(f"- {name}: {item['result']} Evidence: `{item['evidence']}`."
                                         for name, item in proof.items()),
        "Examples": "Not applicable",
        "Scope": f"Implementation:\n{code(part['implementation_files'])}\n\nTests:\n{code(part['test_files'])}"
                 + (f"\n\nDelete:\n{code(part['deletes'])}" if part.get("deletes") else "")
                 + f"\n\nVerification: {verification}.",
        "Security and compatibility": raw["constraints"],
        "Dependencies": ", ".join(part["dependencies"]) or "None",
        "Out of scope": raw["out_of_scope"],
        "Uncertainties": "None",
    }
    # A heading inside a model's text would open a section of its own.
    body = "\n\n".join(f"## {name}\n" + re.sub(r"(?m)^(#+ )", r"\\\1", sections[name].strip() or "Not applicable")
                       for name in intake.HEADINGS)
    text = f"# {part['id']}: {part['title']}\n\n{body}\n"
    require(len(text.encode()) <= SPEC_BYTES, f"The text of {part['id']} exceeds {SPEC_BYTES} bytes. Split the part")
    require(redact_history(text) == text, f"The text of {part['id']} holds something shaped like a credential")
    return text


def _verifications(cfg, kind, parts, single, preserve):
    """How each part is verified. A single task goes on with the original request, so its refiner decides."""
    if single:
        return ["preserve" if part.get("deletes") else "green" for part in parts]
    modes = [choose(cfg, kind, deletes=bool(part.get("deletes")), preserve=preserve) for part in parts]
    for part, mode in zip(parts, modes, strict=True):
        require(mode != "red" or part["test_files"],
                f"{part['id']} needs a test file: the project requires a failing test before each change")
    return modes


def _standard_check(root, cfg, document, tree):
    planned = feature_plan.plan(document, set(tree))
    for part in planned["parts"]:
        detail = {**part, "paths": [], "verification": "preserve" if part.get("deletes") else "green"}
        try:
            intake.validate_scope(root, cfg, detail)
        except Blocked as error:
            raise Blocked(f"{part['id']}: {error}", code=error.code) from error
    return planned


def _composed(root, cfg, answer, tree, check, kind, managed, preserve):
    answer = _shape(answer, SCHEMA)
    scaffold = _scaffold(answer["scaffold"], tree)
    document = _document(answer, tree)
    files = {path for part in document["parts"] for path in part["implementation_files"] + part["test_files"]}
    # A return to ordinary refinement would lose the owner's explicit verification choice.
    single = (not preserve and not scaffold and len(files) <= feature_plan.OWNER_FILES
              and not (managed and managed(document["parts"])))
    modes = _verifications(cfg, kind, document["parts"], single, preserve)
    planned = check(root, _with_module(cfg, scaffold), document, tree)
    specs, details = {}, {}
    for index, (raw, part, mode) in enumerate(zip(answer["parts"], document["parts"], modes, strict=True)):
        _criteria(cfg, raw, f"parts[{index}]")
        text = _specification(answer, raw, part, mode)
        specs[part["id"]] = part["description"] = text
        details[part["id"]] = {"title": part["title"], "risk": raw["risk"], "verification": mode}
    planned = check(root, _with_module(cfg, scaffold), document, tree)  # now with the text the parts are registered with
    if scaffold:
        document["scaffold"] = scaffold
    return dict(kind="single" if single else "plan", document=document, planned=planned, specs=specs, details=details,
                assumptions=tuple(line.strip() for line in answer["assumptions"] if line.strip()))


def _prompt(root, cfg, request):
    scope = PromptContext.scope_wording(SimpleNamespace(cfg=cfg))
    _, evidence = discovery(root, cfg, {"id": "F000", "kind": "feature"}, request)
    workspace = cfg["workspace"]
    return fill("decompose", single=feature_plan.OWNER_FILES, parts=MAX_PARTS, files=feature_plan.MAX_FILES,
                systems=" or ".join(sorted(SYSTEMS)), changelog=intake.CHANGELOG,
                checks=", ".join(check["name"] for check in cfg["quality"].get("checks") or []) or "none configured",
                workspace=", ".join([*workspace["files"], *(f"{prefix}*" for prefix in workspace["prefixes"])]),
                request=request, evidence=evidence[:EVIDENCE_CHARS], **scope)


def _repair(prompt, answer, refusal):
    try:
        previous = json.dumps(answer, ensure_ascii=False)
    except (TypeError, ValueError):
        previous = ""
    # A cut answer would be copied back incomplete.
    shown = f"\n\nYour previous answer:\n{previous}" if 0 < len(previous) <= ANSWER_CHARS else ""
    return (f"{prompt}\n\nThe controller refused your previous answer: {refusal}\n"
            f"List positions count from 0 and F001 is the first part. Correct this and return the whole answer again.{shown}")


def compose(root, cfg, request, *, ask, check=_standard_check, kind="feature", managed=None):
    """Ask for the parts of a request until they pass the check, at most 1 + REPAIRS times.

    ask(prompt, schema) returns the model's answer as a dict in the shape of `schema`. What it raises goes
    through unchanged. check(root, cfg, document, tree) returns the checked plan or raises Blocked or ValueError.
    kind is what the parts are registered as.
    """
    require(isinstance(request, str) and request.strip(), "Describe the feature")
    require(redact_history(request) == request, "Remove credentials from the feature request")
    preserve = requests_preserve(kind, request)
    if preserve:
        choose(cfg, kind, preserve=True)  # Even direct callers must stop before a paid proposal.
    tree = commit.tree(root, commit.text(root, "rev-parse", "--verify", "HEAD", local_only=True), local_only=True)
    first = prompt = _prompt(root, cfg, request)
    refusals = []
    advice = ""
    for call in range(1, REPAIRS + 2):
        answer = ask(prompt, SCHEMA)
        try:
            result = _composed(root, cfg, answer, tree, check, kind, managed, preserve)
            return Composition(calls=call, refusals=tuple(refusals), **result)
        except VerificationConflict as error:
            raise VerificationConflict(f"{error} No task was started.") from error
        except (Blocked, ValueError) as error:
            refusal = " ".join(redact_history(str(error)).split())[:REFUSAL_CHARS]
            refusals.append(refusal)
            advice = REMEDIES.get(getattr(error, "code", None), "")
            prompt = _repair(first, answer, refusal)
    message = f"No workable split after {REPAIRS + 1} answers. Last refusal: {refusals[-1]}"
    if advice and advice not in message:
        message += " " + advice
    raise Blocked(message + " No task was started. Revise the request and run the original command again.",
                  code="composition_refused")
