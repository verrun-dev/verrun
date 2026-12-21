"""Read literal build metadata without evaluating Maven profiles or fetching XML resources."""
from dataclasses import dataclass
import re
from xml.etree import ElementTree as ET


@dataclass(frozen=True)
class Project:
    modules: tuple[str, ...]
    version: int | None = None
    property_name: str | None = None
    failsafe: bool = False


class _ProjectTree(ET.TreeBuilder):
    def doctype(self, name, pubid, system):
        raise ValueError("its pom.xml declares a document type")


def project_metadata(text):
    """Return literal root declarations or refuse an ambiguous module inventory."""
    try:
        root = ET.fromstring(text, parser=ET.XMLParser(target=_ProjectTree()))
    except (ET.ParseError, LookupError, ValueError) as error:
        raise ValueError("its pom.xml needs well-formed XML without a document type") from error
    if root.tag not in ("project", "{http://maven.apache.org/POM/4.0.0}project"):
        raise ValueError("its pom.xml does not have a supported project root")
    ns = root.tag.removesuffix("project")
    if root.find(f"{ns}profiles/{ns}profile/{ns}modules") is not None:
        raise ValueError("its Maven profiles may change the module list")
    modules = {}
    for item in root.findall(f"{ns}modules/{ns}module"):
        name = (item.text or "").strip()
        # One literal folder is also one -pl argument. Reject options, lists and selectors.
        if len(item) or not re.fullmatch(r"\w[\w.-]*", name) or name in modules:
            raise ValueError("its Maven modules are not folders at the top of the repository")
        modules[name] = None
    failsafe = False
    for plugin in root.findall(f"{ns}build/{ns}plugins/{ns}plugin"):
        group = plugin.findtext(f"{ns}groupId", "org.apache.maven.plugins").strip()
        artifact = plugin.findtext(f"{ns}artifactId", "").strip()
        if group == "org.apache.maven.plugins" and artifact == "maven-failsafe-plugin":
            goals = plugin.findall(f"{ns}executions/{ns}execution/{ns}goals/{ns}goal")
            if any((goal.text or "").strip() in ("integration-test", "verify") for goal in goals):
                failsafe = True
    for tag in ("maven.compiler.release", "java.version", "maven.compiler.target"):
        value = root.findtext(f"{ns}properties/{ns}{tag}", "").strip()
        if value.isascii() and value.isdecimal() and len(value) <= 3 and int(value) >= 11:
            return Project(tuple(modules), int(value), tag, failsafe)
    return Project(tuple(modules), failsafe=failsafe)
