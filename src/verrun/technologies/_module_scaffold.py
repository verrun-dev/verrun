"""Derive the files for a flat Maven module from committed inputs. No writes or subprocesses."""
import re
import tomllib

from verrun.proposal_common import array
from verrun.technologies._feature_requests import SYSTEMS
import verrun.technologies._pom as _pom

POM = SYSTEMS["maven"]
JUNIT = ("org.junit.jupiter", "junit-jupiter")
STDLIB = ("org.jetbrains.kotlin", "kotlin-stdlib")
INVALID = "Use a flat Maven reactor with literal coordinates and inherited JUnit Jupiter"


class Unsupported(ValueError):
    """The proposed module or reactor does not fit the supported project shape."""


def require(condition, message):
    if not condition:
        raise Unsupported(message)


def _child(project, module):
    group, parent, version = _pom.coordinates(project)
    require(all(re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,119}", part)
                for part in (group, parent, version)), INVALID)
    build = project.findtext("build/testSourceDirectory", "src/test/java").strip()
    kotlin = build == "src/test/kotlin"
    require(build == "src/test/java" or kotlin and any(
        p.findtext("artifactId") == "kotlin-maven-plugin" and p.findtext("inherited") != "false"
        for p in project.findall("build/plugins/plugin")), INVALID)
    inherited = {_pom.coordinates(d)[:2] for d in project.findall("dependencies/dependency")}
    managed = {_pom.coordinates(d)[:2] for d in project.findall("dependencyManagement/dependencies/dependency")
               if d.findtext("version")}
    dependencies = ""
    for coordinate in ([STDLIB, JUNIT] if kotlin else [JUNIT]):
        if coordinate in inherited:
            continue
        require(coordinate in managed, INVALID)
        scope = "<scope>test</scope>" if coordinate == JUNIT else ""
        dependencies += (f"    <dependency><groupId>{coordinate[0]}</groupId>"
                         f"<artifactId>{coordinate[1]}</artifactId>{scope}</dependency>\n")
    if dependencies:
        dependencies = f"  <dependencies>\n{dependencies}  </dependencies>\n"
    slug = "m_" + module.replace("-", "_")
    property_line = (f"  <properties><automatic.module.name>{group}.{slug}</automatic.module.name></properties>\n"
                     if project.findtext(".//Automatic-Module-Name") == "${automatic.module.name}" else "")
    pom = f"""<project xmlns="http://maven.apache.org/POM/4.0.0">
  <modelVersion>4.0.0</modelVersion>
  <parent>
    <groupId>{group}</groupId>
    <artifactId>{parent}</artifactId>
    <version>{version}</version>
  </parent>
  <artifactId>{module}</artifactId>
{property_line}{dependencies}</project>
"""
    # A real baseline report for the new module must verify that its own main resource is on the classpath.
    resource = f"META-INF/{module}.properties"
    if kotlin:
        test = f"""package modulecheck.{slug}

import org.junit.jupiter.api.Assertions.assertEquals
import org.junit.jupiter.api.Test
import java.util.Properties

class ModuleContractTest {{
    @Test
    fun moduleIdentityIsOnClasspath() {{
        val properties = Properties()
        requireNotNull(javaClass.getResourceAsStream("/{resource}")).use {{ properties.load(it) }}
        assertEquals("{group}:{module}", properties.getProperty("module"))
    }}
}}
"""
    else:
        test = f"""package modulecheck.{slug};

import java.io.InputStream;
import java.util.Properties;
import org.junit.jupiter.api.Test;
import static org.junit.jupiter.api.Assertions.*;

class ModuleContractTest {{
    @Test
    void moduleIdentityIsOnClasspath() throws Exception {{
        Properties properties = new Properties();
        try (InputStream in = getClass().getResourceAsStream("/{resource}")) {{
            assertNotNull(in);
            properties.load(in);
        }}
        assertEquals("{group}:{module}", properties.getProperty("module"));
    }}
}}
"""
    language, extension = ("kotlin", "kt") if kotlin else ("java", "java")
    return {f"{module}/pom.xml": pom,
            f"{module}/src/main/resources/{resource}": f"module={group}:{module}\n",
            f"{module}/src/test/{language}/modulecheck/{slug}/ModuleContractTest.{extension}": test}


def _settings(text, modules, module):
    """Edit only init's unambiguous list/report lines. Reparse to prove the exact semantic delta."""
    doc = tomllib.loads(text)
    quality, workspace = doc["quality"], doc["workspace"]
    require(set(quality["modules"]) == set(modules) and quality["red"]["reports"] == "{module}/" + _pom.SUREFIRE
            and all(p.split("/")[0].casefold() != module for p in workspace["files"] + workspace["prefixes"]),
            "Maven modules and workspace must agree with the reactor")
    quality["modules"].append(module)
    workspace["files"].append(module + "/pom.xml")
    workspace["prefixes"].append(module + "/src/")
    report = module + "/" + _pom.SUREFIRE
    checks = quality["checks"]
    targets = set()
    for i, check in enumerate(checks):
        argv = check["argv"]
        if argv[0] != "mvn":
            continue
        groups = check.get("reports", {})
        require(groups and "verify" in argv and set(argv[1:]) <= {"-B", "-ntp", "-Dkotlin.compiler.daemon=false",
                "clean", "verify", "-o", "--offline"} and module not in groups and report not in groups.values()
                and any(pattern in groups.values() for pattern in (m + "/" + _pom.SUREFIRE for m in modules)),
                "Scaffolding requires full Maven verify checks and separate Surefire reports")
        groups[module] = report
        targets.add(i)
    require(targets, "No Maven verification group for this module")
    replacements = {("[quality]", "modules"): quality["modules"],
                    ("[workspace]", "files"): workspace["files"], ("[workspace]", "prefixes"): workspace["prefixes"]}
    section, index, lines = "", -1, []
    for line in text.splitlines(keepends=True):
        if line.startswith("["):
            section = line.strip()
            if section == "[[quality.checks]]":
                index += 1
        values = replacements.get((section, line.partition("=")[0].strip()))
        if values is not None:
            line = re.sub(r"\[.*\]", lambda _: array(values), line, count=1)
        elif section == "[[quality.checks]]" and index in targets and line.startswith("reports"):
            entry = f'"{module}" = "{report}"'
            if line.startswith("reports."):
                lines.append(f"reports.{entry}\n")
            else:
                line = line.replace("{", "{ " + entry + ",", 1)
            targets.remove(index)
        lines.append(line)
    if "module_layout" in quality:
        row = {"path": module, "unit_sources": ["src/test"], "unit_reports": [report], "depends_on": []}
        quality["module_layout"].append(row)
        lines.append(f'\n[[quality.module_layout]]\npath = "{module}"\nunit_sources = ["src/test"]\n'
                     f'unit_reports = ["{report}"]\ndepends_on = []\n')
    result = "".join(lines)
    require(not targets and tomllib.loads(result) == doc, "Use the Maven settings format generated by init")
    return result


def changes(root, names, read, scaffold, settings_path):
    """Return repository-relative path to UTF-8 text, including updated project settings."""
    require(scaffold["system"] == "maven", INVALID)
    module = scaffold["module"]
    poms = _pom.reactor(root, names, read)
    project = poms[""]
    modules = list(poms)[1:]
    require(modules and all("/" not in m for m in modules)
            and len({m.casefold() for m in modules}) == len(modules)
            and all(len(p.findall("artifactId")) == 1
                    and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", p.findtext("artifactId", "").strip())
                    for p in poms.values())
            and project.findtext("packaging", "").strip() == "pom"
            and all(len(project.findall(tag)) == 1 for tag in ("modules", "groupId", "packaging", "version"))
            and all((p.findtext("artifactId") or "").strip().casefold() != module for p in poms.values()), INVALID)
    changed = _child(project, module)
    pom = read(POM)
    require(pom.count("</modules>") == 1, INVALID)
    indent = re.search(r"(?m)^([ \t]*)<module>", pom)
    closing = re.search(r"(?m)^[ \t]*</modules>", pom)
    entry = f"<module>{module}</module>"
    if indent and closing:
        changed[POM] = pom[:closing.start()] + indent[1] + entry + "\n" + pom[closing.start():]
    else:
        changed[POM] = pom.replace("</modules>", entry + "</modules>")
    require(_pom.project_metadata(changed[POM]).modules == (*modules, module), INVALID)
    changed[settings_path] = _settings(read(settings_path), modules, module)
    return changed
