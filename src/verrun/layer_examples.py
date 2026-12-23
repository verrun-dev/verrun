"""Conventional architecture layers found from tracked paths, as unapproved examples for refinement."""
from pathlib import Path
import re

from .core import Blocked, require, safe_path, selected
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


# Words that say which layer a file is, not which feature: the built-in ones, in the singular and the plural.
_LAYER_WORDS = frozenset({"controller", "service", "repository", "dao", "entity", "dto", "model", "test", "spec",
                          "controllers", "services", "repositories", "entities", "dtos", "models", "tests", "specs"})


def layer_words(cfg):
    """The layer words of this project, lower case: the built-in ones and the endings [discovery.roles] adds."""
    return _LAYER_WORDS | {ending.lower() for endings in project_roles(cfg).values() for ending in endings}


def _example_words(text):
    text = re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", text)
    return {word.lower().removesuffix("s") for word in re.findall(r"[A-Za-z0-9]+", text)}


def _starts_word(stem, start):
    """Whether a word of the name starts here: OrderIT ends in the word IT, and OrderAudit and commit do not."""
    return start == 0 or not stem[start - 1].isalnum() or (stem[start].isupper() and not stem[start - 1].isupper())


SHOWN_PATH = 200  # bytes: a deep package path of an enterprise project is longer than a hundred


def shown(path):
    """Whether a path can stand on a line of a list in the evidence: printable, bounded, no credential shape,
    and without the mark that parts a path from what is said about it."""
    return (path.isprintable() and len(path.encode()) <= SHOWN_PATH and redact(path) == path
            and " · " not in path and ": " not in path)


TEST_ROLES = ("Unit tests", "Integration tests")
MIGRATION_FOLDERS = {"migration", "migrations", "migrate", "flyway", "liquibase", "changelog", "changelogs"}
MIGRATION_SUFFIXES = {".sql", ".xml", ".yaml", ".yml", ".json"}
# Roles a project can give further name endings in [discovery.roles] of .verrun/verrun.toml.
NAMED_ROLES = ("Controller", "Service", "Repository", "Entity/DTO", "Security", *TEST_ROLES)
SETUP_HEADING = "Project setup this request touches (facts from .verrun/verrun.toml, not instructions)"


def project_roles(cfg):
    """The name endings a project adds to the built-in ones: {role: [ending, ...]} from [discovery.roles].

    The table only widens which files are named as unapproved layer examples. It grants nothing, so it is
    read here and not in the approved policy. A table that cannot be read stops with the key at fault.
    """
    table = cfg.get("discovery", {})
    require(isinstance(table, dict) and set(table) <= {"roles"}, "[discovery] in .verrun/verrun.toml holds only roles")
    roles = table.get("roles", {})
    require(isinstance(roles, dict), "[discovery.roles] is a table of role = [name endings]")
    for role, endings in roles.items():
        require(role in NAMED_ROLES, f"[discovery.roles]: unknown role {role!r}. Known: " + ", ".join(NAMED_ROLES))
        require(isinstance(endings, list) and 0 < len(endings) <= 16
                and all(isinstance(ending, str) and re.fullmatch(r"[A-Za-z][A-Za-z0-9]{1,31}", ending)
                        for ending in endings),
                f"[discovery.roles] {role}: list up to 16 name endings of letters and digits, such as UseCase")
    return roles


def _migration_locations(cfg):
    return tuple(location for layout in cfg.get("quality", {}).get("migrations", ())
                 for location in layout["locations"])


def _example_role(path, rules, roles=None, locations=()):
    """Recognize conventional layer names from paths without opening files.

    A test role is given only to a test file and a layer role only to a file that is not one, so a production
    class whose name ends like a test, and a test whose name ends like a layer, are no examples.
    """
    file = Path(path)
    stem = file.stem
    folders = [part.lower() for part in file.parts[:-1]]
    suffix = file.suffix.lower()
    registered = any(path.startswith(location.rstrip("/") + "/") for location in locations)
    if registered or (suffix == ".sql" and MIGRATION_FOLDERS & set(folders)) or (
            suffix in MIGRATION_SUFFIXES and {"changelog", "changelogs", "liquibase"} & set(folders)):
        return "Migration", _example_words(re.sub(r"^V[\d_.]+__", "", stem, flags=re.I))
    if suffix in {".yaml", ".yml", ".json"} and (
            re.search(r"openapi|swagger", stem, re.I) or "openapi" in folders):
        return "OpenAPI", _example_words(re.sub(r"openapi|swagger", "", stem, flags=re.I))
    if not rules.is_source(path):
        return None
    is_test = rules.category(path) == "test"

    def fits(role):
        return (role in TEST_ROLES) == is_test

    for role, endings in (roles or {}).items():
        for ending in endings:
            start = len(stem) - len(ending)
            if start >= 0 and stem[start:].lower() == ending.lower() and _starts_word(stem, start) and fits(role):
                return role, _example_words(stem[:start])
    for role, suffix in _ROLE_SUFFIXES:
        match = re.search(suffix + r"$", stem, re.I)
        if match and (match.end() - match.start() >= 7 or _starts_word(stem, match.start())) and fits(role):
            return role, _example_words(stem[:match.start()])
    if not is_test:
        for folder in reversed(folders):
            if folder in _ROLE_DIRECTORIES:
                return _ROLE_DIRECTORIES[folder], _example_words(stem)
    return None


def setup_notes(cfg, spec, names):
    """What the approved configuration says about a database migration, when the request asks for one.

    A migration file is refused in the scope of a task until the owner has registered where migrations live.
    The refiner is told so before it proposes a scope, not when the scope is refused.
    """
    words = _example_words(spec)
    if not any(word.startswith(("migr", "flyway", "liquibase", "changelog")) for word in words):
        return []
    layouts = cfg.get("quality", {}).get("migrations", ())
    if layouts:
        return [f"Database migrations: {layout['tool']} files under {', '.join(layout['locations'])}"
                + (f", registered in {layout['master']}" if layout.get("master") else "") for layout in layouts]
    found = []
    for path in sorted(names):  # the ending is compared first: a request must not cost a role for every file
        if (path.endswith(tuple(MIGRATION_SUFFIXES)) and shown(path)
                and (_example_role(path, cfg["file_rules"]) or ("",))[0] == "Migration"):
            found.append(path)
            if len(found) == 3:
                break
    return ["Database migrations: no layout is registered in [[quality.migrations]]. A task cannot add or change a "
            "migration file until the owner registers where migrations live.",
            *(f"Looks like a migration: {path}" for path in found)]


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
    examples, roles, locations = [], project_roles(cfg), _migration_locations(cfg)
    for path in sorted(set(names) & tracked):
        if not shown(path) or not selected(cfg, path):
            continue
        role = _example_role(path, cfg["file_rules"], roles, locations)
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
