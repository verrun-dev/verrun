"""OpenAPI authority, model context and candidate validation."""

from collections import OrderedDict
from hashlib import sha256
import json
import os
import posixpath
import re
from pathlib import PurePosixPath
from stat import S_ISREG
from threading import Lock
from unicodedata import normalize
from urllib.parse import unquote

from . import openapi_yaml
from .kernel import Blocked, build_output, derived_owner, relative_path, require, safe_path, selected
from .provider_contract import redact

AUTHORITIES = {"read_only_input", "authoritative_editable", "derived", "code_authoritative"}
FORMATS = {".json", ".yaml", ".yml"}
CONVENTIONAL = {stem + suffix for stem in ("openapi", "swagger") for suffix in FORMATS}
METHODS = ("get", "put", "post", "delete", "options", "head", "patch", "trace")
MAX_BYTES = 2 * 1024 * 1024
MAX_GRAPH_BYTES = 8 * 1024 * 1024
MAX_DOCUMENTS = 32
MAX_CONTRACTS = 1_024  # of one project, declared in the settings, and with an outline kept between model calls
MAX_SNAPSHOT_BYTES = 256 * 1024 * 1024  # read for the graphs of all contracts together
MAX_NODES = 200_000
MAX_ANCHOR = 2_048
MAX_OUTLINE = 4_096
# These read $ref in the text of a refused document, where the syntax around it cannot be relied on.
REF_KEY = re.compile(r"""\$ref["']?\s*:""")
# The value may follow a comment, an anchor, a tag or a block indicator. #/ without quotes was meant as a value.
REF_VALUE = re.compile(r"""(?:\s|#(?!/).*|[&!|>]\S*)*("[^"\n]*|'[^'\n]*|.*)""")
# An alias, an absolute path, an escape or another encoding: no certain file name stands there.
REF_UNCLEAR = re.compile(r"""\*|["']?(?:/|file:)|[^#]*[\\\ufffd]""")
REF_FILE = re.compile(r"\.(?:json|ya?ml)", re.I)
OUTLINES = OrderedDict()
CACHE_LOCK = Lock()


class LimitExceeded(Blocked):
    """A graph limit or an unclear reference can leave reference inputs unidentified."""


def eligible(cfg, path):
    relative = relative_path(path)
    return (path != "." and path.isprintable() and redact(path) == path
            and not any(part.startswith(".") for part in relative.parts)
            and relative.suffix.lower() in FORMATS and selected(cfg, path)
            and not build_output(path, cfg["quality"]["build_directories"]))


def path_key(path):
    return normalize("NFC", path).casefold()


def check_config(cfg):
    section = cfg.get("contracts", {})
    require(isinstance(section, dict) and set(section) <= {"openapi"}, "Invalid [contracts] settings")
    entries = section.get("openapi", {})
    require(isinstance(entries, dict) and len(entries) <= MAX_CONTRACTS, "Invalid [contracts.openapi] settings")
    require(len({path_key(path) for path in entries}) == len(entries), "Ambiguous OpenAPI contract paths")
    for path, kind in entries.items():
        require(eligible(cfg, path) and isinstance(kind, str) and kind in AUTHORITIES,
                "OpenAPI entries require a selected YAML or JSON path and a known authority")
        require(kind != "authoritative_editable" or cfg["file_rules"].category(path) != "test",
                f"OpenAPI contract is in test scope: {path}")
        require(kind not in {"authoritative_editable", "read_only_input"} or derived_owner(cfg, path) is None,
                f"OpenAPI authority conflicts with a derived rule for {path}")


def authority(cfg, path):
    if not isinstance(path, str):
        return None
    entries = cfg.get("contracts", {}).get("openapi", {})
    explicit = entries.get(path)
    if explicit is None and entries and any(path_key(path) == path_key(name) for name in entries):
        # Alias spellings remain private and cannot acquire write authority.
        return "read_only_input"
    if explicit is None and PurePosixPath(path).name.lower() not in CONVENTIONAL:
        return None
    return explicit or ("derived" if derived_owner(cfg, path) else "read_only_input")


def roots(cfg, names):
    return [path for path in sorted(names) if authority(cfg, path) and eligible(cfg, path)]


def writable(cfg, path):
    return (authority(cfg, path) == "authoritative_editable" and eligible(cfg, path)
            and cfg["file_rules"].category(path) != "test")


def allow_edit(cfg, path, *, tests=False):
    kind = authority(cfg, path)
    require(kind is None or (not tests and writable(cfg, path)),
            f"OpenAPI contract {path} has authority {kind} and is closed to this writer")


def read(root, path):
    parts = relative_path(path).parts
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
    try:
        directory = os.open(root, flags | os.O_DIRECTORY)
        try:
            for part in parts[:-1]:
                child = os.open(part, flags | os.O_DIRECTORY, dir_fd=directory)
                os.close(directory)
                directory = child
            with os.fdopen(os.open(parts[-1], flags, dir_fd=directory), "rb") as stream:
                info = os.fstat(stream.fileno())
                require(S_ISREG(info.st_mode), f"OpenAPI input is irregular: {path}")
                raw = stream.read(MAX_BYTES + 1)
        finally:
            os.close(directory)
    except OSError:
        raise Blocked(f"OpenAPI input is missing, linked or unreadable: {path}") from None
    if len(raw) > MAX_BYTES:
        raise LimitExceeded(f"OpenAPI input exceeds the byte limit: {path}")
    return raw


def pairs(entries):
    result = {}
    for key, value in entries:
        if key in result:
            raise ValueError("duplicate JSON object key")
        result[key] = value
    return result


def invalid_constant(_):
    raise ValueError("non-finite JSON constant")


def parse(raw, path):
    try:
        text = raw.decode("utf-8-sig")
        if any(ord(c) < 32 and c not in "\r\n\t" for c in text):
            raise ValueError("control character")
        return (json.loads(text, object_pairs_hook=pairs, parse_constant=invalid_constant,
                           parse_float=openapi_yaml.number)
                if path.lower().endswith(".json") or text.lstrip().startswith(("{", "["))
                else openapi_yaml.loads(text))
    except (ValueError, RecursionError):
        raise Blocked(f"Unsupported or invalid OpenAPI JSON/YAML in {path}") from None


def string(value):
    return type(value) is str and bool(value.strip())


def structure(doc, path):
    def mapping(value, label):
        require(isinstance(value, dict), f"Invalid OpenAPI {label} in {path}")
        return value

    def field(value, label):
        require(string(value), f"Invalid OpenAPI {label} in {path}")
        return value

    root = mapping(doc, "document")
    version = field(root.get("openapi"), "version")
    require(re.fullmatch(r"3\.[01]\.\d+", version), f"Unsupported OpenAPI version in {path}")
    info = mapping(root.get("info"), "info")
    field(info.get("title"), "info.title")
    field(info.get("version"), "info.version")
    require("paths" in root or (version.startswith("3.1.") and {"webhooks", "components"} & root.keys()),
            f"Missing OpenAPI paths in {path}")
    for section in ("paths", "webhooks"):
        for key, value in mapping(root.get(section, {}), section).items():
            if key.startswith("x-"):
                continue
            require(section != "paths" or key.startswith("/"), f"Invalid OpenAPI path key in {path}")
            item = mapping(value, "path item")
            for method in METHODS:
                if method not in item:
                    continue
                operation = mapping(item[method], "operation")
                if "operationId" in operation:
                    field(operation["operationId"], "operationId")
                responses = mapping(operation.get("responses", {}) if version.startswith("3.1.")
                                    else operation.get("responses"), "responses")
                for status, value in responses.items():
                    if not status.startswith("x-"):
                        require(re.fullmatch(r"[1-5](?:[0-9]{2}|XX)|default", status),
                                f"Invalid OpenAPI response status in {path}")
                        response = mapping(value, "response")
                        if "$ref" not in response:
                            require(isinstance(response.get("description"), str),
                                    f"Missing OpenAPI response description in {path}")
    for group, entries in mapping(root.get("components", {}), "components").items():
        if not group.startswith("x-"):
            for name, component in mapping(entries, "component group").items():
                require(re.fullmatch(r"[A-Za-z0-9._-]+", name), f"Invalid OpenAPI component name in {path}")
                require(isinstance(component, dict) or (version.startswith("3.1.") and group == "schemas"
                                                        and type(component) is bool),
                        f"Invalid OpenAPI component in {path}")


def ref_target(cfg, source, ref):
    require(type(ref) is str and len(ref) <= 2_048 and not re.search(r"\s|%(?![0-9A-Fa-f]{2})", ref),
            f"Invalid OpenAPI reference in {source}")
    name, _, fragment = ref.partition("#")
    require("#" not in fragment, f"Invalid OpenAPI reference in {source}")
    try:
        name, fragment = (unquote(part, errors="strict") for part in (name, fragment))
    except UnicodeError:
        raise Blocked(f"Invalid OpenAPI reference encoding in {source}") from None
    require(not (set(name) & set(":#?\\%")) and not name.startswith("/")
            and (not name or name.isprintable()), f"Unsafe OpenAPI reference path in {source}")
    # Refuse symlinks even in a directory that would disappear through normalization.
    parts = [part for part in name.split("/") if part not in {"", "."}]
    require(".." not in parts or parts[:parts.count("..")] == [".."] * parts.count(".."),
            f"Unsafe OpenAPI reference traversal in {source}")
    path = posixpath.normpath(posixpath.join(posixpath.dirname(source), name)) if name else source
    require(path != ".." and not path.startswith("../") and eligible(cfg, path),
            f"OpenAPI reference is outside allowed inputs in {source}")
    require(not fragment or fragment.startswith("/"), f"Unsupported OpenAPI reference fragment in {source}")
    require(not re.search(r"~(?![01])", fragment), f"Invalid OpenAPI JSON Pointer in {source}")
    tokens = tuple(token.replace("~1", "/").replace("~0", "~") for token in fragment.split("/")[1:])
    require(len(tokens) <= openapi_yaml.DEPTH, f"OpenAPI reference fragment is too deep in {source}")
    return path, tokens


def pointer(doc, tokens, path):
    for token in tokens:
        if isinstance(doc, dict) and token in doc:
            doc = doc[token]
        elif isinstance(doc, list) and re.fullmatch(r"0|[1-9][0-9]{0,8}", token) and int(token) < len(doc):
            doc = doc[int(token)]
        else:
            raise Blocked(f"Missing OpenAPI reference fragment in {path}")
    require(isinstance(doc, dict) or type(doc) is bool, f"Invalid OpenAPI reference target in {path}")


def graph(root, cfg, names, path, visited):
    """Resolve each reference, scanning each document once even when it participates in a cycle.
    visited gets the bytes read of every document the references reach, also when the graph is refused."""
    docs, failed, pending, size, nodes = {}, {}, [], 0, 0

    def load(name):
        nonlocal size
        require(name in names, f"OpenAPI reference target is outside the source snapshot: {name}")
        visited.setdefault(name, 0)
        if name in failed:
            raise Blocked(failed[name])
        if name not in docs:
            if len(docs) + len(failed) >= MAX_DOCUMENTS:
                raise LimitExceeded("OpenAPI reference document limit exceeded")
            try:
                raw = read(root, name)
                visited[name] = len(raw)
                size += len(raw)
                if size > MAX_GRAPH_BYTES:
                    raise LimitExceeded("OpenAPI reference byte limit exceeded")
                docs[name] = parse(raw, name)
            except LimitExceeded:
                raise
            except Blocked as error:
                failed[name] = str(error)
                raise
            pending.append((name, docs[name], 0))
        return docs[name]

    def references(node, source):
        require(not (node.keys() & {"$id", "$anchor", "$dynamicAnchor", "$dynamicRef", "$recursiveRef",
                                   "$recursiveAnchor"}), f"Unsupported OpenAPI reference semantics in {source}")
        if "$ref" in node:
            target, tokens = ref_target(cfg, source, node["$ref"])
            pointer(load(target), tokens, target)

    doc = load(path)
    failure = None
    while pending:
        source, node, depth = pending.pop()
        nodes += 1
        if depth > openapi_yaml.DEPTH:
            raise LimitExceeded("OpenAPI traversal depth limit exceeded")
        if isinstance(node, dict):
            try:
                references(node, source)
            except LimitExceeded:
                raise
            except Blocked as error:
                failure = failure or error
            children = node.values()
        else:
            children = node if isinstance(node, list) else ()
        if nodes + len(pending) + len(children) > MAX_NODES:
            raise LimitExceeded("OpenAPI traversal node limit exceeded")
        pending.extend((source, child, depth + 1) for child in children)
    if failure:
        raise failure
    structure(doc, path)


def named(source, raw):
    """The paths that $ref may name in the text of a document, rather one too many than one too few.

    Where a value ends is uncertain, so a path may end at each suffix in it. The caller keeps those that exist.
    A value without a certain name can stand for any file, and stops the search like a limit."""
    # UTF-16 without its zeros is close enough, and JSON may escape a slash.
    text = raw.replace(b"\0", b"").decode(errors="replace").replace("\\/", "/")
    for key in REF_KEY.finditer(text):
        value = REF_VALUE.match(text, key.end(), key.end() + 4_096)[1]
        if REF_UNCLEAR.match(value):
            line = text.count("\n", 0, key.start()) + 1
            raise LimitExceeded(f"Cannot tell which file a $ref names in {source} line {line}. Write a relative path")
        value = value.lstrip("\"'")
        for suffix in REF_FILE.finditer(value):
            yield posixpath.normpath(posixpath.join(posixpath.dirname(source), unquote(value[:suffix.end()])))


def follow_text(root, cfg, names, visited):
    """Add the files that a refused graph names in the text of its documents, and those that they name in turn."""
    spellings = {path_key(path): path for path in names if REF_FILE.search(path)}
    pending = list(visited)
    while pending:
        source = pending.pop()
        try:
            raw = read(root, source)
        except LimitExceeded:
            raise
        except Blocked:
            continue
        visited[source] = len(raw)
        if sum(visited.values()) > MAX_GRAPH_BYTES:
            raise LimitExceeded("OpenAPI reference byte limit exceeded")
        for path in named(source, raw):
            path = path if path in names else spellings.get(path_key(path))
            if path and path not in visited and eligible(cfg, path):
                if len(visited) >= MAX_DOCUMENTS:
                    raise LimitExceeded("OpenAPI reference document limit exceeded")
                visited[path] = 0
                pending.append(path)


def graphs(root, cfg, names, contracts):
    """Each contract with the documents its references reach and the error that refused it, or None.

    A refused contract is also searched as text: the references that could not be followed still name files.
    A limit always stops: what lies beyond it is unknown, so the documents reached are not the whole answer."""
    if len(contracts) > MAX_CONTRACTS:
        raise LimitExceeded("Too many OpenAPI contracts in the project")
    total = 0
    for path in contracts:
        visited, refused = {}, None
        try:
            try:
                graph(root, cfg, names, path, visited)
            except LimitExceeded:
                raise
            except Blocked as error:
                refused = error
                follow_text(root, cfg, names, visited)
        except LimitExceeded as error:
            raise LimitExceeded(f"{error} (contract {path})") from None
        total += sum(visited.values())
        if total > MAX_SNAPSHOT_BYTES:
            raise LimitExceeded(f"OpenAPI contracts exceed the byte limit of one snapshot (contract {path})")
        yield path, visited.keys(), refused


def inputs(root, cfg, names, contracts):
    linked = set()
    for _, visited, _ in graphs(root, cfg, names, contracts):
        # Discovery may describe incomplete input. Changed candidates are validated separately.
        linked.update(visited)
    return linked - set(contracts)


def concealed(root, cfg, names, contracts):
    """(files models get as a placeholder, the limit or unclear reference that stopped the search or None).

    A reference can only lead to an eligible file (ref_target). When the search stops, hiding every eligible file
    therefore hides each input. It grants nothing: writers and the candidate check still stop."""
    try:
        return inputs(root, cfg, names, contracts), None
    except LimitExceeded as error:
        return {path for path in names if eligible(cfg, path)} - set(contracts), str(error)


def verify(root, cfg, names, changed):
    if not any(PurePosixPath(path).suffix.lower() in FORMATS for path in changed):
        return
    for path, visited, refused in graphs(root, cfg, names, roots(cfg, names)):
        if refused and (path in changed or not visited.isdisjoint(changed)):
            raise refused


def quote(text):
    return json.dumps(text, ensure_ascii=True)


def outline(raw, path):
    digest = sha256(raw).hexdigest()
    key = (PurePosixPath(path).suffix.lower(), digest)
    with CACHE_LOCK:
        if key in OUTLINES:
            OUTLINES.move_to_end(key)
            return OUTLINES[key]
    try:
        doc = parse(raw, path)
        structure(doc, path)
    except Blocked:
        return f"OpenAPI outline unavailable for this syntax or structure (sha256 {digest}).\n"
    lines = [f"OpenAPI {doc['openapi']} outline (sha256 {digest}).\n"]
    size = len(lines[0])

    def add(line):
        nonlocal size
        line = redact(line)
        if size + len(line) > MAX_OUTLINE - 40:
            return False
        lines.append(line)
        size += len(line)
        return True

    operation_ids = set()
    for label, section, budget in (("Operations", "paths", 1_500), ("Components", "components", 1_000),
                                   ("Webhooks", "webhooks", 450)):
        entries = doc.get(section, {})
        if not entries:
            continue
        add(f"{label}\n")
        maximum = size + budget
        for name, entry in entries.items():
            if name.startswith("x-"):
                continue
            if section == "components":
                items = (f"  {quote(name)} {quote(component)}\n" for component in entry)
            else:
                items = []
                for method in METHODS:
                    if method in entry:
                        identifier = entry[method].get("operationId")
                        if identifier:
                            operation_ids.add(identifier)
                        items.append(f"  {method.upper()} {quote(name)}"
                                     + (f" {quote(identifier)}" if identifier else "") + "\n")
                if not items:
                    items = [f"  {quote(name)}\n"]
            for item in items:
                if len(item) <= 240 and (size + len(item) > maximum or not add(item)):
                    break
            else:
                continue
            add("  [truncated]\n")
            break
    # Quote the original bytes after decoding UTF-8. No description or example is included.
    text = raw.decode("utf-8-sig")
    if path.lower().endswith(".json") or text.lstrip().startswith("{"):
        candidates = (match[0] for match in re.finditer(
            r'"operationId"[ \t]{0,12}:[ \t]{0,12}"([\w.-]{1,100})"', text)
            if match[1] in operation_ids)
    else:
        candidates = (line for line in text.splitlines(keepends=True) if len(line) <= 150 and
                      (match := re.fullmatch(r"""[ ]*"?operationId"?:[ ]*["']?([\w.-]+)["']?[ \t]*\r?\n?""",
                                            line)) and match[1] in operation_ids)
    for index, anchor in enumerate(candidates):
        if index >= 12 or not add(f"  Exact operationId anchor {quote(anchor)}\n"):
            break
    result = "".join(lines)
    with CACHE_LOCK:
        OUTLINES[key] = result
        if len(OUTLINES) > MAX_CONTRACTS:
            OUTLINES.popitem(last=False)
    return result


def summary(root, cfg, path):
    kind = authority(cfg, path)
    note = (" Scope approval is required for exact anchor edits." if writable(cfg, path)
            else " Available as context for this task.")
    return f"OpenAPI contract {path} ({kind}).{note}\n" + outline(read(root, path), path)


def mask_snapshot(root, cfg, names):
    contracts = [path for path in roots(cfg, names) if safe_path(root, path).is_file()]
    hidden, limit = concealed(root, cfg, names, contracts)
    note = f"This file may be a local OpenAPI reference input. {limit}." if limit else "Local OpenAPI reference input."
    for path in hidden:
        source = safe_path(root, path)
        if source.is_file():
            source.write_text(f"{note} The full document is available to project checks.\n", encoding="utf-8")
    room = MAX_SNAPSHOT_BYTES
    for path in contracts:
        room -= safe_path(root, path).stat().st_size
        try:
            require(room >= 0, "OpenAPI outlines exceed the byte limit of one snapshot")
            text = summary(root, cfg, path)
        except Blocked:
            text = f"OpenAPI outline unavailable for {path}\n"
        safe_path(root, path).write_text(text, encoding="utf-8")


def model_diff(path, before, after):
    """Small changed lines are useful to reviewers. A minified line could be the entire document."""
    from difflib import unified_diff

    lines = [f"OpenAPI change in {path} (bounded diff)\n"]
    size = len(lines[0])
    for line in unified_diff(before.split("\n"), after.split("\n"), n=0, lineterm=""):
        if len(line) > 200:
            line = "[Long OpenAPI diff line omitted]"
        elif line in {"-" + before.rstrip("\n"), "+" + after.rstrip("\n")}:
            line = "[Whole OpenAPI document line omitted]"
        else:
            line = redact(line)
        line = quote(line) + "\n"
        size += len(line)
        if size > MAX_OUTLINE:
            lines.append("[OpenAPI diff truncated]\n")
            break
        lines.append(line)
    return "".join(lines)
