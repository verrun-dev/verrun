"""Read a bounded SARIF subset. Free text, attachments and suggested edits never enter a task."""
import json
import os
import re
import stat

from ..core import Blocked, require, safe_path, selected, sha
from ..provider_contract import redact
from ..initialize import readable

LIMIT = 8 * 1024 * 1024
MAX_RESULTS = 10000
ID = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9_.:/ -]{0,149}")
REVISION = re.compile(r"(?:[a-f0-9]{40}|[a-f0-9]{64})")


def mapping(value):
    require(isinstance(value, dict), "Expected a SARIF object")
    return value


def array(value, limit):
    require(isinstance(value, list) and len(value) <= limit, "Unsupported SARIF array or size")
    return value


def identifier(value):
    require(isinstance(value, str) and ID.fullmatch(value) and redact(value) == value,
            "Invalid SARIF identifier")
    return value


def unique(pairs):
    obj = dict(pairs)
    require(len(obj) == len(pairs), "Duplicate JSON key in SARIF")
    return obj


def document(file):
    def invalid(_):
        raise ValueError("invalid JSON number")
    try:
        fd = os.open(file, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as stream:
            require(stat.S_ISREG(os.fstat(fd).st_mode), "SARIF input must be a regular file")
            raw = stream.read(LIMIT + 1)
        require(len(raw) <= LIMIT, "SARIF input exceeds 8 MiB")
        return mapping(json.loads(raw.decode("utf-8"), object_pairs_hook=unique, parse_constant=invalid))
    except (OSError, ValueError, RecursionError) as exc:
        raise Blocked("Cannot read SARIF JSON") from exc


def finding(root, cfg, result, tool, category):
    rule = identifier(result.get("ruleId"))
    message = mapping(result.get("message"))
    require(any(isinstance(message.get(key), str) for key in ("text", "markdown", "id")), "Invalid SARIF message")
    locations = array(result.get("locations"), 1)
    require(len(locations) == 1, "This importer requires one physical location per result")
    physical = mapping(mapping(locations[0]).get("physicalLocation"))
    artifact = mapping(physical.get("artifactLocation"))
    uri = artifact.get("uri")
    require(isinstance(uri, str) and len(uri) <= 640 and re.fullmatch(r"[A-Za-z0-9_./ -]+", uri)
            and all(part and not part.startswith(".") for part in uri.split("/"))
            and "uriBaseId" not in artifact and "index" not in artifact and redact(uri) == uri,
            "Expected a repository-relative artifact location")
    require(readable(uri) and selected(cfg, uri), "Finding is outside configured project inputs")
    safe_path(root, uri)
    region = mapping(physical.get("region", {}))
    line, column = region.get("startLine", 1), region.get("startColumn", 1)
    require(all(type(n) is int and 1 <= n <= 2**31 - 1 for n in (line, column)), "Invalid SARIF region")
    level = result.get("level", "warning")
    require(level in ("none", "note", "warning", "error"), "Invalid SARIF level")
    baseline = result.get("baselineState", "new")
    require(baseline in ("new", "unchanged", "updated", "absent"), "Invalid SARIF baseline state")
    identity = [tool, category, rule, uri, line, column]
    key = sha(json.dumps(identity).encode())
    return key, dict(tool=tool, category=category, rule=rule, path=uri, line=line, column=column, level=level), baseline


def read(root, cfg, file, confirm):
    data = document(file)
    require(data.get("version") == "2.1.0" and "inlineExternalProperties" not in data,
            "Expected a self-contained SARIF 2.1.0 scan")
    items = {}
    count = 0
    for run in array(data.get("runs"), 100):
        run = mapping(run)
        require("externalPropertyFileReferences" not in run, "External SARIF properties are unsupported")
        tool = identifier(mapping(mapping(run.get("tool")).get("driver")).get("name"))
        category = mapping(run.get("automationDetails", {})).get("id", "")
        if category != "":
            identifier(category)
        revision = None
        if confirm:
            provenance = array(run.get("versionControlProvenance"), 1)
            require(len(provenance) == 1, "Rescan needs one repository revision")
            revision = mapping(provenance[0]).get("revisionId")
            require(isinstance(revision, str) and REVISION.fullmatch(revision), "Rescan needs a full Git commit ID")
            calls = array(run.get("invocations"), 100)
            require(calls and all(mapping(call).get("executionSuccessful") is True for call in calls),
                    "Rescan needs a successful scanner invocation")
        for result in array(run.get("results"), MAX_RESULTS):
            count += 1
            require(count <= MAX_RESULTS, "Too many SARIF results")
            key, fields, baseline = finding(root, cfg, mapping(result), tool, category)
            observation = (fields, baseline == "absent", revision)
            require(key not in items or items[key] == observation, "Conflicting observations for one finding")
            items[key] = observation
    return items
