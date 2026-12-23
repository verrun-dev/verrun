"""Conventional architecture layers found from tracked paths, as unapproved examples for refinement."""
from pathlib import Path
import re

from .core import Blocked, safe_path, selected
from .providers import redact


_EXAMPLE_ROLES = ("Controller", "Service", "Repository", "Entity/DTO", "Security", "OpenAPI",
                  "Migration", "Unit tests", "Integration tests")
_ROLE_SUFFIXES = (
    ("Integration tests", r"(?:integrationtests?|it)"),
    ("Unit tests", r"(?:unittests?|tests?|spec)"),
    ("Controller", r"controller"),
    ("Service", r"service(?:impl)?"),
    ("Repository", r"(?:repository|dao)"),
    ("Entity/DTO", r"(?:entity|dto|model)"),
    ("Security", r"(?:security(?:config)?|authentication|authorization)"),
    ("OpenAPI", r"(?:openapi|swagger)"),
)
_ROLE_DIRECTORIES = {
    "controller": "Controller", "controllers": "Controller",
    "service": "Service", "services": "Service",
    "repository": "Repository", "repositories": "Repository",
    "entity": "Entity/DTO", "entities": "Entity/DTO", "dto": "Entity/DTO", "dtos": "Entity/DTO",
    "security": "Security",
}


def _example_words(text):
    text = re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", text)
    return {word.lower().removesuffix("s") for word in re.findall(r"[A-Za-z0-9]+", text)}


def _starts_word(stem, start):
    """Whether a word of the name starts here: OrderIT ends in the word IT, and OrderAudit and commit do not."""
    return start == 0 or not stem[start - 1].isalnum() or (stem[start].isupper() and not stem[start - 1].isupper())


def _example_role(path, rules):
    """Recognize conventional layer names from paths without opening files."""
    file = Path(path)
    stem = file.stem
    folders = [part.lower() for part in file.parts[:-1]]
    if file.suffix.lower() == ".sql" and any(p in {"migration", "migrations", "flyway", "liquibase"}
                                             for p in folders):
        return "Migration", _example_words(re.sub(r"^V[\d_.]+__", "", stem, flags=re.I))
    if file.suffix.lower() in {".yaml", ".yml", ".json"} and (
            re.search(r"openapi|swagger", stem, re.I) or "openapi" in folders):
        return "OpenAPI", _example_words(re.sub(r"openapi|swagger", "", stem, flags=re.I))
    if not rules.is_source(path):
        return None
    for role, suffix in _ROLE_SUFFIXES:
        match = re.search(suffix + r"$", stem, re.I)
        if match and (match.end() - match.start() >= 7 or _starts_word(stem, match.start())):
            return role, _example_words(stem[:match.start()])
    for folder in reversed(folders):
        if folder in _ROLE_DIRECTORIES:
            return _ROLE_DIRECTORIES[folder], _example_words(stem)
    return None


def _example_module(path):
    parts = Path(path).parts
    for i, part in enumerate(parts[:-1]):
        if part.lower() in {"src", "tests", "test"}:
            return parts[:i]
    return ()


PRIMARY = {"Controller", "Service", "Repository"}
USUAL_SIZE = {True: 8192, False: 16384}  # bytes of a source file and of another file that make a handy example
LARGEST = 262144                         # beyond this a file is generated or data, and no example of a layer
OPTIONS = 48                             # files of one layer that are looked at for one feature


def _size(root, path):
    """The size of a regular file inside the project, or None."""
    try:
        source = safe_path(root, path)
        return source.stat().st_size if source.is_file() else None
    except (Blocked, OSError):
        return None


def vertical_examples(root, cfg, names, spec, tracked):
    """Return at most one tracked, permitted path per layer of the feature the request names.

    A feature is a word that at least two of controller, service and repository share in one module, so
    OrderService, OrderController and OrderJpaRepository are one feature. A layer with no file is said to be
    missing: that is what the request has to add. A file larger than a handy example is still named, with its
    size, when its layer has no smaller one: it is where the feature lives.
    """
    examples = []
    for path in sorted(set(names) & tracked):
        if not path.isprintable() or len(path.encode()) > 128 or redact(path) != path or not selected(cfg, path):
            continue
        role = _example_role(path, cfg["file_rules"])
        if role:
            examples.append((*role, _example_module(path), path))
    layers = {}
    for role, words, module, path in examples:
        if role in PRIMARY:
            for word in words:
                layers.setdefault((module, word), set()).add(role)
    request = _example_words(spec)
    eligible = [key for key, roles in layers.items() if len(roles) >= 2 and key[1] in request]
    if not eligible:
        return []

    def named(module):
        """How many request words the folders of a module hold: the request can say which module it means."""
        return len(_example_words(" ".join(module)) & request)

    module, feature = min(eligible, key=lambda key: (-named(key[0]), -len(layers[key]), key))
    chosen, missing = [], []
    for role in _EXAMPLE_ROLES:
        options = sorted((len(words - {feature}), path) for kind, words, mod, path in examples
                         if kind == role and mod == module and (feature in words or not words))[:OPTIONS]
        sized = []
        for extra, path in options:
            size = _size(root, path)
            if size is not None and size <= LARGEST:
                sized.append((extra, size > USUAL_SIZE[cfg["file_rules"].is_source(path)], path, size))
        if sized:
            _, large, path, size = min(sized)
            chosen.append(f"{role}: {path}" + (f" · {round(size / 1024)} KB, larger than a usual example"
                                               if large else ""))
        else:
            missing.append(role)
    if missing:
        chosen.append("No eligible tracked example for: " + ", ".join(missing))
    return chosen
