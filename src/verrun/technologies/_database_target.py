"""Read the literal database target from the owning Maven reactor."""
from pathlib import PurePosixPath
import xml.etree.ElementTree as ET


def declared_target(master, manifest, read, version_pattern):
    """Read literal project targets in approved POMs. Do not infer a version from a JDBC dependency."""
    for parent in PurePosixPath(master).parents:
        pom = str(parent / "pom.xml")
        if manifest.get(pom, {}).get("kind") not in ("F", "X"):
            continue
        text = read(pom)
        if "postgresql.target.version" not in text or "<!DOCTYPE" in text or "<!ENTITY" in text:
            continue
        try:
            project = ET.fromstring(text)
        except ET.ParseError:
            continue
        modules = [m.text.strip() for m in project.findall("{*}modules/{*}module") if m.text]
        path = PurePosixPath(master).relative_to(parent)
        if not path.is_relative_to("src") and not any(path.is_relative_to(m) for m in modules):
            continue
        properties = project.findall("{*}properties/{*}postgresql.target.version")
        if len(properties) == 1 and version_pattern.fullmatch(value := (properties[0].text or "").strip()):
            return value
