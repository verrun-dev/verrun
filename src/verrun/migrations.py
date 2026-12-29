"""Static checks for registered migration locations in an approved source inventory."""
from dataclasses import dataclass, field
from functools import cache
from pathlib import PurePosixPath
import re
import xml.etree.ElementTree as ET

from .kernel import Blocked, relative_path, require, safe_path, sha
from .migration_conventions import CHANGELOG_FORMATS, SPRING_DB, VERSIONED, local_tag, spring_tool, sql_references

SCHEMA_LOCATION = "{http://www.w3.org/2001/XMLSchema-instance}schemaLocation"
DESTRUCTIVE = {"DROP", "TRUNCATE", "DELETE"}
DYNAMIC = {"EXEC", "EXECUTE", "PREPARE", "CALL", "DO", "DELIMITER"}
SQL_TOKEN = re.compile(
    r"--(?=\s|$)[^\r\n]*|/\*.*?\*/|'(?:''|[^'])*'|\"(?:\"\"|[^\"])*\"|`(?:``|[^`])*`|"
    r"[A-Za-z_][\w$]*|/\*|\*/|[^\s]", re.DOTALL)
OPERATIONS = set("""
    addAutoIncrement addColumn addDefaultValue addForeignKeyConstraint addLookupTable
    addNotNullConstraint addPrimaryKey addUniqueConstraint createIndex createSequence
    createTable insert update loadData loadUpdateData mergeColumns
    modifyDataType renameColumn renameSequence renameTable renameView setTableRemarks
    setColumnRemarks alterSequence tagDatabase stop
""".split())
PRECONDITIONS = set("""
    preConditions and or not dbms runningAs changeSetExecuted columnExists tableExists viewExists
    foreignKeyConstraintExists indexExists primaryKeyExists sequenceExists uniqueConstraintExists
    rowCount tableIsEmpty changeLogPropertyDefined expectedQuotingStrategy
""".split())


def path(value):
    require(isinstance(value, str) and value.isprintable() and not set(value) & set(":$%?#")
            and value == value.strip() and value != ".", f"Ambiguous migration path {value!r}")
    return relative_path(value)


def under(name, locations):
    return any(name.startswith(location + "/") for location in locations)


def validate_options(options):
    layouts = options.get("migrations", [])
    require(isinstance(layouts, list), "quality.migrations must be an array of tables")
    seen = []
    for layout in layouts:
        require(isinstance(layout, dict) and layout.get("tool") in ("liquibase", "flyway"),
                "A migration layout must name liquibase or flyway")
        liquibase = layout["tool"] == "liquibase"
        keys = {"tool", "locations", "master"} if liquibase else {"tool", "locations"}
        locations = layout.get("locations")
        require(set(layout) == keys and isinstance(locations, list) and locations,
                "Migration layouts require locations and Liquibase requires an XML master")
        for location in locations:
            path(location)
            require(not any(location == prior or under(location, [prior]) or under(prior, [location])
                            for prior in seen), "Migration locations overlap")
            seen.append(location)
        if liquibase:
            master = layout["master"]
            require(path(master).suffix == ".xml" and under(master, locations),
                    "Liquibase master must be an XML file in a registered location")


def sql_operation(text, *, require_statement=False):
    """Scan effective SQL and refuse constructs whose execution cannot be inspected statically."""
    statement, destructive = False, False
    for match in SQL_TOKEN.finditer(text):
        token = match.group()
        if token.startswith("/*"):
            require(token.endswith("*/") and "/*" not in token[2:] and
                    not token.upper().startswith(("/*!", "/*M!")), "Ambiguous SQL block comment")
            continue
        if token.startswith("--"):
            continue
        require(token not in {"'", '"', "`", "\\", "$", "*/"}
                and not (token[0] in "\"'`" and "\\" in token), "Unsupported SQL quoting or client escape")
        require(not (token.upper() in {"Q", "NQ"} and text[match.end():match.end() + 1] == "'"),
                "Unsupported SQL alternative quoting")
        require(token.upper() not in DYNAMIC, f"Ambiguous dynamic SQL token {token}")
        statement |= token[0].isalpha()
        destructive |= token.upper() in DESTRUCTIVE
    require(statement or not require_statement, "A new SQL migration requires an effective statement")
    return destructive


def version(name):
    marker = VERSIONED.fullmatch(PurePosixPath(name).name)
    require(marker, f"Invalid Flyway versioned migration name: {name}")
    fields = [field.lstrip("0") or "0" for field in re.split(r"[._]", marker[1])]
    while len(fields) > 1 and fields[-1] == "0":
        fields.pop()
    return tuple((len(field), field) for field in fields)


def flyway(names):
    versions = {}
    for name in sorted(names):
        marker = version(name)
        require(marker not in versions, f"Duplicate Flyway version in {versions.get(marker)} and {name}")
        versions[marker] = name
    return versions


@dataclass
class Liquibase:
    names: set
    read: object
    locations: list
    documents: dict = field(default_factory=dict)
    scripts: set = field(default_factory=set)
    identities: dict = field(default_factory=dict)
    destructive: set = field(default_factory=set)

    def target(self, name, element, key):
        value = path(element.get(key))
        relative = element.get("relativeToChangelogFile", "false")
        require(relative in {"true", "false"}, f"Ambiguous Liquibase relative path in {name}")
        target = ((PurePosixPath(name).parent / value) if relative == "true" else value).as_posix()
        require(under(target, self.locations), f"Liquibase reference outside registered locations: {target}")
        return target

    def sql(self, identity, name, text):
        if sql_operation(text, require_statement=True):
            self.destructive.add((identity, name))

    def conditions(self, identity, name, entry):
        for condition in entry.iter():
            tag = local_tag(condition)
            if tag == "sqlCheck":
                self.sql(identity, name, condition.text or "")
            else:
                require(tag in PRECONDITIONS, f"Unsupported Liquibase precondition {tag} in {name}")

    def changeset(self, name, logical, entry):
        author, marker = (entry.get(key) for key in ("author", "id"))
        require(all(value and value == value.strip() and "$" not in value for value in (author, marker)),
                f"Ambiguous Liquibase changeSet author or id in {name}")
        require("runWith" not in entry.attrib, f"External Liquibase executor in {name} needs manual verification")
        identity = (str(path(entry.get("logicalFilePath", logical))), author, marker)
        require(identity not in self.identities, f"Duplicate Liquibase changeSet {identity} in "
                f"{self.identities.get(identity)} and {name}")
        self.identities[identity] = name
        require(any(local_tag(operation) not in {"comment", "rollback", "preConditions", "validCheckSum"}
                    for operation in entry), f"Liquibase changeSet has no forward operation in {name}")
        for operation in entry:
            tag = local_tag(operation)
            if tag == "sqlFile":
                require(set(operation.attrib) <= {"path", "relativeToChangelogFile", "splitStatements",
                                                  "stripComments", "endDelimiter", "encoding"}
                        and operation.get("encoding", "UTF-8").upper() == "UTF-8",
                        f"Ambiguous Liquibase sqlFile in {name}")
                target = self.target(name, operation, "path")
                require(target in self.names and target.endswith(".sql"), f"Missing Liquibase SQL file: {target}")
                self.scripts.add(target)
                self.sql(identity, target, self.read(target))
            elif tag in {"sql", "createProcedure", "createView"}:
                require(not len(operation) and not {"path", "selectQuery", "procedureText"} & operation.attrib.keys(),
                        f"Ambiguous Liquibase SQL in {name}")
                self.sql(identity, name, operation.text or "")
            elif tag.startswith("drop") or tag in {"truncateTable", "delete"}:
                self.destructive.add((identity, name))
            elif tag == "preConditions":
                self.conditions(identity, name, operation)
            else:
                require(tag in OPERATIONS or tag in {"comment", "rollback", "validCheckSum"},
                        f"Unsupported Liquibase operation {tag} in {name}")

    def visit(self, name):
        require(name in self.names and name.endswith(".xml"), f"Missing Liquibase XML changelog: {name}")
        require(name not in self.documents, f"Repeated or cyclic Liquibase include: {name}")
        text = self.read(name)
        require(not re.search(r"<!\s*(?:DOCTYPE|ENTITY)|<\?(?!xml\s)", text, re.I)
                and "${" not in text, f"Ambiguous Liquibase metadata in {name}")
        try:
            root = ET.fromstring(text)
        except ET.ParseError as error:
            raise Blocked(f"Invalid Liquibase XML in {name}: {error}") from None
        require(local_tag(root) == "databaseChangeLog"
                and set(root.attrib) <= {"logicalFilePath", SCHEMA_LOCATION},
                f"Unsupported Liquibase changelog metadata in {name}")
        self.documents[name] = root
        for index, entry in enumerate(root):
            tag = local_tag(entry)
            if tag == "changeSet":
                self.changeset(name, root.get("logicalFilePath", name), entry)
            elif tag in {"include", "includeAll"}:
                key = "file" if tag == "include" else "path"
                require(set(entry.attrib) <= {key, "relativeToChangelogFile"} and not len(entry)
                        and "logicalFilePath" not in root.attrib,
                        f"Ambiguous Liquibase include metadata in {name}")
                target = self.target(name, entry, key)
                included = [target] if tag == "include" else sorted(
                    child for child in self.names if under(child, [target]))
                require(included, f"Empty Liquibase includeAll in {name}: {target}")
                for child in included:
                    self.visit(child)
            elif tag == "preConditions":
                # A root precondition has no changeSet identity. Historical entries keep their positions.
                self.conditions((name, index), name, entry)
            else:
                raise Blocked(f"Unsupported Liquibase changelog entry {tag} in {name}")


def approved_source(root, manifest, name):
    """Read the same approved bytes for inspection and for the owner's view of an unchanged script."""
    source = safe_path(root, name)
    require(source.is_file(), f"Missing approved migration source: {name}")
    content = source.read_bytes()
    require(sha(content) == manifest[name]["sha256"], f"Approved migration source changed: {name}")
    return content.decode("utf-8")


def registered_scope(root, options, manifest, *, planned=(), edits=None):
    """Validate planned paths or changed files, returning those covered by a registered layout."""
    def read(name):
        try:
            return approved_source(root, manifest, name)
        except (OSError, UnicodeError) as error:
            raise Blocked(f"Cannot inspect migration resource {name}: {error}") from None

    @cache
    def scripts():
        return set(sql_references(manifest, read))

    registered = []
    for name in sorted(planned if edits is None else edits):
        layout = next((item for item in options.get("migrations", []) if under(name, item["locations"])), None)
        resource = SPRING_DB.search(name)
        if not layout and not resource:
            continue
        exists = manifest.get(name, {}).get("kind", "M") != "M"
        proposed = edits[name] if edits is not None else None
        if exists and proposed is not None and sha(proposed.encode()) == manifest[name]["sha256"]:
            continue
        if layout:
            registered.append(name)
            master = layout.get("master")
            if master and manifest.get(master, {}).get("kind") not in {"F", "X"}:
                raise Blocked(f"CONFIGURATION_REQUIRED: Liquibase master {master} must exist in the approved "
                              "baseline. Check [[quality.migrations]] in .verrun/verrun.toml")
            continue
        inspect_content = name.endswith(".xml") or (
            resource[1].startswith("changelog/") and name.endswith((".sql", *CHANGELOG_FORMATS)))
        original = read(name) if exists and inspect_content else None
        if tool := spring_tool(name, resource[1], original, proposed, scripts):
            raise Blocked(f"CONFIGURATION_REQUIRED: {tool} migration {name} is outside registered locations. "
                          "Check [[quality.migrations]] in .verrun/verrun.toml before running this task")
    return registered


def inspect(root, options, manifest, edits):
    """Return changed migration paths and paths that require destructive-change consent."""
    destructive = set()

    def original(name):
        return approved_source(root, manifest, name)

    def candidate(name):
        return edits[name] if name in edits else original(name)

    modified = registered_scope(root, options, manifest, edits=edits)
    for layout in options.get("migrations", []):
        locations = layout["locations"]
        master = layout.get("master")
        touched = {name for name in modified if under(name, locations)}
        if not touched:
            continue
        old = {name for name, info in manifest.items() if info["kind"] != "M" and under(name, locations)}
        require(not (touched & (old - {master})), "Cannot modify or delete a historical migration: "
                + ", ".join(sorted(touched & (old - {master}))))
        require(all(edits[name] is not None for name in touched), "Cannot delete a historical migration or changelog")
        added = touched - old
        require(added, "Migration changes require a new migration")
        try:
            if master is None:
                versions = flyway(old | added)
                latest = max((marker for marker, name in versions.items() if name in old), default=())
                require(all(marker > latest for marker, name in versions.items() if name in added),
                        "New Flyway migrations must follow the approved versions")
                destructive.update(name for name in sorted(added)
                                   if sql_operation(candidate(name), require_statement=True))
                continue
            require(master in old, "The Liquibase master must exist in the approved baseline")
            baseline = Liquibase(old, original, locations)
            proposed = Liquibase(old | added, candidate, locations)
            baseline.visit(master)
            proposed.visit(master)
        except (OSError, UnicodeError, RecursionError) as error:
            raise Blocked(f"Cannot read registered migration metadata: {error}") from None
        before, after = baseline.documents[master], proposed.documents[master]
        # Preserve the original changelog entries, including execution order and configuration.
        def elements(root):
            return [ET.canonicalize(ET.tostring(entry, encoding="unicode"), strip_text=False).rstrip()
                    for entry in root]
        require(before.attrib == after.attrib and elements(after)[:len(before)] == elements(before),
                "Cannot change historical Liquibase master entries")
        require(list(proposed.identities)[:len(baseline.identities)] == list(baseline.identities),
                "New Liquibase changeSets must follow the historical changeSets")
        require(added <= (proposed.documents.keys() | proposed.scripts)
                and any(name in added for name in proposed.identities.values()),
                "A new Liquibase migration must contain a changeSet and be included by the master changelog")
        from . import postgresql
        from .technologies._database_target import declared_target
        if target := declared_target(master, manifest, original, postgresql.VERSION):
            postgresql.check_changes(target, proposed, baseline, SQL_TOKEN)
        # A new changeSet can execute an unchanged script, even one already used by an older changeSet.
        destructive.update(name for identity, name in proposed.destructive
                           if name in touched or (identity, name) not in baseline.destructive)
    return modified, sorted(destructive)
