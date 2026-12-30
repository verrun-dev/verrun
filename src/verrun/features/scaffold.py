"""One approved, flat Maven module in a clean private feature clone. Never runs a build."""
from pathlib import Path
import re
import subprocess
import tempfile
import tomllib

from .. import commit
from ..core import Blocked, load_config, require, safe_path, selected
from ..log_safety import read_regular
from ..proposal_common import array
from ..technologies import _pom

SETTINGS = ".verrun/verrun.toml"
POM = "pom.xml"
JUNIT = ("org.junit.jupiter", "junit-jupiter")
STDLIB = ("org.jetbrains.kotlin", "kotlin-stdlib")
NAME = re.compile(r"[a-z][a-z0-9]*(?:-[a-z0-9]+)*")
INVALID = "Use a flat Maven reactor with literal coordinates and inherited JUnit Jupiter"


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


def _edits(root, scaffold):
    require(isinstance(scaffold, dict) and set(scaffold) == {"system", "module"} and scaffold["system"] == "maven"
            and isinstance(scaffold["module"], str) and 1 <= len(scaffold["module"]) <= 64
            and NAME.fullmatch(scaffold["module"]), "Use one simple lowercase Maven module name")
    module = scaffold["module"]
    require(not root.is_symlink() and all(p.name.casefold() != module for p in root.iterdir()),
            "Module path already exists or is unsafe")
    try:
        tree = commit.tree(root, "HEAD", local_only=True)
        require(all(p.split("/")[0].casefold() != module for p in tree), "Module already exists in HEAD")

        def read(name):
            path = safe_path(root, name)
            require(tree.get(name, (None,))[0] == "100644" and path.stat().st_size <= 512_000,
                    "Scaffolding needs regular tracked Maven descriptors and settings")
            raw = read_regular(path)
            require(commit.text(root, "hash-object", "--no-filters", "--stdin", data=raw, local_only=True)
                    == tree[name][1], "Commit the Maven descriptors and settings first")
            return raw.decode()

        poms = _pom.reactor(root, set(tree), read)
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
        changed[SETTINGS] = _settings(read(SETTINGS), modules, module)
        with tempfile.TemporaryDirectory() as folder:
            settings = Path(folder) / "verrun.toml"
            settings.write_bytes(changed[SETTINGS].encode())
            cfg = load_config(settings, include_local=False)
        require(all(selected(cfg, name) for name in changed if name != SETTINGS)
                and any(cfg["file_rules"].writable_test(name) for name in changed),
                "The module is outside the Maven workspace or test rules")
        return changed
    except (OSError, ValueError, KeyError, TypeError, AttributeError, RecursionError, subprocess.SubprocessError) as error:
        raise Blocked(INVALID) from error


def validate(root, scaffold):
    """Preview every affected path for the owner without writing to the project."""
    return tuple(_edits(root, scaffold))


def prepare(clone, scaffold):
    """Apply the explicitly approved module in a clean, isolated clone. Return the new HEAD."""
    require(not clone.is_symlink() and (clone / ".git").is_dir() and not (clone / ".git").is_symlink(),
            "Scaffolding needs an isolated feature clone")

    def git(*args, **kwargs):
        return commit.text(clone, "-c", "core.hooksPath=/dev/null", "-c", "commit.gpgSign=false",
                           *args, local_only=True, **kwargs)

    require(re.fullmatch(r"verrun/batch/[0-9a-f]{32}", git("rev-parse", "--abbrev-ref", "HEAD"))
            and Path(git("rev-parse", "--show-toplevel")).resolve() == clone.resolve()
            and not git("remote") and not git("status", "--porcelain", "--untracked-files=all"),
            "Scaffolding needs a clean local feature clone")
    base = git("rev-parse", "HEAD")
    edits = _edits(clone, scaffold)
    attrs = git("check-attr", "-z", "filter", "working-tree-encoding", "ident", "--", *edits)
    require(all(value in {"unspecified", "unset"} for value in attrs.split("\0")[2::3]),
            "The scaffold paths use Git content transformations")
    with tempfile.TemporaryDirectory() as folder:
        index = Path(folder) / "index"
        git("read-tree", base, index=index)
        for name, content in edits.items():
            blob = git("hash-object", "-w", "--no-filters", "--stdin", data=content.encode())
            git("update-index", "--add", "--cacheinfo", f"100644,{blob},{name}", index=index)
        tree = git("write-tree", index=index)
    made = git("-c", "user.name=Verrun", "-c", "user.email=verrun@localhost",
               "commit-tree", tree, "-p", base, data=f"Add Maven module {scaffold['module']}\n".encode())
    require(commit.holds(clone, made, base, edits), "Unexpected scaffold commit contents")
    git("read-tree", "-m", "-u", base, made)
    try:
        git("update-ref", "HEAD", made, base)
    except BaseException:
        if git("rev-parse", "HEAD") == base:
            git("read-tree", "-m", "-u", made, base)
        raise
    return made
