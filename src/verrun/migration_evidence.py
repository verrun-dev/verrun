"""Recognize loose SQL in Spring Liquibase trees before dispatching to the registered checks."""
from .core import Blocked, sha
from .migration_conventions import CHANGELOG_FORMATS, SPRING_DB, changelog, unsupported_changelog
from .migrations import approved_source, under


def changelog_folder(name):
    """Keep the module prefix. A changelog in one application says nothing about another."""
    resource = SPRING_DB.search(name)
    if resource and resource[1].startswith("changelog/"):
        return name[:resource.start(1)] + "changelog/"


def require_registered_sql(root, options, manifest, *, planned=(), edits=None):
    """Stop only on a migration-specific path or a recognizable changelog in this baseline tree.

    An explicit location belongs to its configured tool. Its history and reachability checks
    still run in migrations.inspect. Ordinary SQL elsewhere follows the existing reference rules.
    """
    pending = {}
    for name in sorted(planned if edits is None else edits):
        if not name.endswith(".sql") or not (folder := changelog_folder(name)):
            continue
        if any(under(name, layout["locations"]) for layout in options.get("migrations", [])):
            continue
        if edits is not None:
            original = manifest.get(name, {})
            exists = original.get("kind", "M") != "M"
            if edits[name] is None and not exists:
                continue
            if exists and edits[name] is not None and sha(edits[name].encode()) == original["sha256"]:
                continue
        if name.startswith(folder + "migrations/"):
            raise unregistered(name)
        pending.setdefault(folder, name)
    if not pending:
        return
    for name, entry in manifest.items():
        if entry["kind"] == "M" or not name.endswith((".xml", *CHANGELOG_FORMATS)):
            continue
        if script := pending.get(changelog_folder(name)):
            try:
                source = approved_source(root, manifest, name)
            except (OSError, UnicodeError) as error:
                raise Blocked(f"Cannot inspect migration resource {name}: {error}") from None
            if unsupported_changelog(name, source):
                raise Blocked(f"CONFIGURATION_REQUIRED: Liquibase migration {script} has an unsupported "
                              f"changelog {name} (only XML is supported). Check [[quality.migrations]] "
                              "in .verrun/verrun.toml before running this task")
            if name.endswith(".xml") and changelog(source) is not None:
                raise unregistered(script)


def unregistered(name):
    return Blocked(f"CONFIGURATION_REQUIRED: Liquibase migration {name} is outside registered locations. "
                   "Check [[quality.migrations]] in .verrun/verrun.toml before running this task")
