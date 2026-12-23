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
    """Recognize high-confidence paths before authoring and check both XML versions at GREEN."""
    leaf = PurePosixPath(name).name
    if relative.startswith("migration/"):
        if VERSIONED.fullmatch(leaf):
            return "Flyway"
        if re.fullmatch(r"R__.+\.sql", leaf):
            return "Flyway (repeatable migrations are unsupported)"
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
