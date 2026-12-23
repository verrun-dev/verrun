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
        if match:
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


def vertical_examples(root, cfg, names, spec, tracked):
    """Return at most one tracked, permitted path per layer of a relevant feature."""
    examples = []
    for path in sorted(set(names) & tracked):
        if not path.isprintable() or len(path.encode()) > 128 or redact(path) != path or not selected(cfg, path):
            continue
        role = _example_role(path, cfg["file_rules"])
        if not role:
            continue
        try:
            source = safe_path(root, path)
            limit = 8192 if cfg["file_rules"].is_source(path) else 16384
            if not source.is_file() or source.stat().st_size > limit:
                continue
        except (Blocked, OSError):
            continue
        examples.append((*role, _example_module(path), path))
    # Require a coherent controller/service/repository feature before adding guidance.
    primary = {"Controller", "Service", "Repository"}
    groups = {}
    for role, words, module, path in examples:
        if role in primary and words:
            groups.setdefault((module, tuple(sorted(words))), set()).add(role)
    request = _example_words(spec)
    eligible = [(module, words) for (module, words), roles in groups.items() if roles == primary]
    if not eligible:
        return []
    module, feature = min(eligible, key=lambda item: (-len(set(item[1]) & request), item))
    feature = set(feature)
    if not feature & request:
        return []
    chosen, missing = [], []
    for role in _EXAMPLE_ROLES:
        options = [(words, path) for kind, words, mod, path in examples if kind == role and mod == module
                   and (words & feature or not words)]
        if options:
            _, path = min(options, key=lambda item: (-len(item[0] & feature), item[1]))
            chosen.append(f"{role}: {path}")
        else:
            missing.append(role)
    if missing:
        chosen.append("No eligible tracked example for: " + ", ".join(missing))
    return chosen
