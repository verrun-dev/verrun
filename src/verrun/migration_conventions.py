"""Static migration identifiers and Spring resource hints. A hint cannot grant write access."""
from pathlib import PurePosixPath
import re
import xml.etree.ElementTree as ET

VERSIONED = re.compile(r"V([0-9]+(?:[._][0-9]+)*)__[^/]+\.sql")
XML_NAMESPACE = "http://www.liquibase.org/xml/ns/dbchangelog"
SPRING_DB = re.compile(r"(?:^|/)src/main/resources/db/(.+)$")


def local_tag(element):
    return element.tag.removeprefix("{" + XML_NAMESPACE + "}")


def changelog(text):
    """Only a supported root identifies a changelog. Avoid interpreting declarations."""
    if not text or "databaseChangeLog" not in text or "<!DOCTYPE" in text or "<!ENTITY" in text:
        return None
    try:
        root = ET.fromstring(text)
    except ET.ParseError:
        return None
    return root if local_tag(root) == "databaseChangeLog" else None


CHANGELOG_FORMATS = (".yaml", ".yml", ".json")


def unsupported_changelog(name, text):
    """A literal root is a reason to stop. Only registered XML can prove reachability."""
    if not text or not name.endswith(CHANGELOG_FORMATS):
        return False
    text = text.lstrip("\ufeff \r\n\t")
    if text.startswith("{"):
        return bool(re.match(r'^\{\s*"databaseChangeLog"\s*:', text))
    if name.endswith(".json"):
        return False
    for line in text.splitlines():
        line = line.strip()
        if line and not line.startswith("#") and line != "---":
            return bool(re.match(r"""^(databaseChangeLog|'databaseChangeLog'|"databaseChangeLog")\s*:""", line))
    return False


def sql_references(manifest, read):
    """Find statically referenced scripts even when only the SQL is being changed."""
    for name, entry in manifest.items():
        if entry["kind"] == "M" or not name.endswith(".xml") or not SPRING_DB.search(name):
            continue
        root = changelog(read(name))
        if root is None:
            continue
        for item in root.iter():
            if local_tag(item) == "sqlFile" and (target := item.get("path")):
                if item.get("relativeToChangelogFile") == "true":
                    yield (PurePosixPath(name).parent / target).as_posix()
                else:
                    yield target


def spring_tool(name, relative, original, proposed, scripts):
    """Recognize high-confidence paths before authoring and check the original and candidate at GREEN."""
    leaf = PurePosixPath(name).name
    if relative.startswith("migration/"):
        if VERSIONED.fullmatch(leaf):
            return "Flyway"
        if re.fullmatch(r"R__.+\.sql", leaf):
            return "Flyway (repeatable migrations are unsupported)"
    if relative.startswith("changelog/"):
        for text in (original, proposed):
            if unsupported_changelog(name, text):
                return "Liquibase (only XML is supported)"
            if name.endswith(".sql") and re.match(
                    r"^\ufeff?\s*--[ \t]*liquibase[ \t]+formatted[ \t]+sql\b", text or "", re.I):
                return "Liquibase"
    if relative.endswith(".sql") and name in scripts():
        return "Liquibase"
    if re.fullmatch(r"changelog/db\.changelog-master\.(?:yaml|yml|json)", relative):
        return "Liquibase (only XML is supported)"
    if not relative.endswith(".xml"):
        return None
    if original is None and proposed is None:
        if relative == "changelog.xml" or re.fullmatch(
                r"changelog/(?:master|db\.changelog-master|[0-9][^/]*)\.xml", relative):
            return "Liquibase"
    if changelog(proposed) is not None or changelog(original) is not None:
        return "Liquibase"
    return None
