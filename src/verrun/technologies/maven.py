"""The proposal for a Maven project. Nothing here runs a command or writes a file."""
import json
import re

from verrun.proposal_common import (ROOT_FILES, array, classification,
                                   existing, header, report_lines, starter_documents)
from verrun.technologies._jvm import JVM, RED_NOTES, jvm_sources, resources
from verrun.technologies._jvm_test_rules import class_rules
from verrun.technologies._spring_liquibase import proposal as liquibase_proposal
from verrun.technologies._pom import SKIP_LITERAL, SKIP_PROPERTY, SUREFIRE, maven_layout, maven_reports

__all__ = ["recognise"]
ORDER = 10
STARTER_ORDER = 20

STARTER = "Maven with Java 21"
TEST_COMMAND = "mvn test"
# Since Kotlin 2 the Maven plugin compiles in a daemon that stays alive after Maven exits. A check must leave
# no process behind, so a project with Kotlin sources compiles inside the Maven process instead.
KOTLIN_IN_PROCESS = "-Dkotlin.compiler.daemon=false"

POM = '''<?xml version="1.0" encoding="UTF-8"?>
<project xmlns="http://maven.apache.org/POM/4.0.0"
         xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance"
         xsi:schemaLocation="http://maven.apache.org/POM/4.0.0 https://maven.apache.org/xsd/maven-4.0.0.xsd">
  <modelVersion>4.0.0</modelVersion>

  <groupId>demo</groupId>
  <artifactId>{artifact}</artifactId>
  <version>1.0-SNAPSHOT</version>
  <packaging>jar</packaging>

  <properties>
    <maven.compiler.release>21</maven.compiler.release>
    <project.build.sourceEncoding>UTF-8</project.build.sourceEncoding>
  </properties>

  <dependencies>
    <dependency>
      <groupId>org.junit.jupiter</groupId>
      <artifactId>junit-jupiter</artifactId>
      <version>5.11.4</version>
      <scope>test</scope>
    </dependency>
  </dependencies>

  <build>
    <plugins>
      <plugin>
        <groupId>org.apache.maven.plugins</groupId>
        <artifactId>maven-compiler-plugin</artifactId>
        <version>3.13.0</version>
      </plugin>
      <plugin>
        <groupId>org.apache.maven.plugins</groupId>
        <artifactId>maven-surefire-plugin</artifactId>
        <version>3.5.3</version>
      </plugin>
    </plugins>
  </build>
</project>
'''

WORDS = '''package demo;

public final class Words {
    private Words() {
    }

    public static int count(String text) {
        String trimmed = text.trim();
        return trimmed.isEmpty() ? 0 : trimmed.split("\\\\s+").length;
    }
}
'''

WORDS_TEST = '''package demo;

import static org.junit.jupiter.api.Assertions.assertEquals;

import org.junit.jupiter.api.Test;

class WordsTest {
    @Test
    void countsWordsSplitOnWhiteSpace() {
        assertEquals(3, Words.count("one two  three"));
    }
}
'''


def artifact_id(name):
    """The folder name in lower case, every character outside a-z, 0-9 and - replaced by -; project if nothing is left."""
    cleaned = re.sub(r"[^a-z0-9-]", "-", name.lower())
    return cleaned if cleaned.strip("-") else "project"


def starter(project, about):
    """A small working project: the files it owns, and every file as text. Nothing is written here."""
    own = ("pom.xml", "src/main/java/demo/Words.java", "src/test/java/demo/WordsTest.java")
    files = {"pom.xml": POM.format(artifact=artifact_id(project)), "src/main/java/demo/Words.java": WORDS,
             "src/test/java/demo/WordsTest.java": WORDS_TEST,
             **starter_documents(project, about, "src/main/java/demo/", "src/test/java/demo/", TEST_COMMAND,
                                 "target/"),
             ".gitignore": "target/\n"}
    return own, files


def recognise(root, names, read, project, tracked):
    if "pom.xml" not in names:
        return None
    build = getattr(names, "_read_build", read)
    candidates = set(names)
    inventory = set(names if tracked is None else tracked)

    def read_pom(name):
        descriptor = root / name
        if "/" in name and (descriptor.parent.is_symlink() or descriptor.is_symlink() or not descriptor.is_file()):
            return None
        return build(name)

    try:
        projects = maven_layout(candidates & inventory, read_pom)
        skips = {metadata.skip_its for metadata in projects.values()}
        if "literal" in skips:
            return SKIP_LITERAL
        if "property" in skips:
            return SKIP_PROPERTY
        enterprise = maven_reports(projects, inventory)
    except ValueError as error:
        return str(error)
    metadata = projects[""]
    modules = metadata.modules
    bases = [module + "/" for module in modules] or [""]
    tests, extensions, tested = jvm_sources(names, tracked, modules)
    if not tests:
        return "it has a pom.xml and no Kotlin or Java tests under src/test"
    added, said = resources(names, bases)
    version, tag = metadata.version, metadata.property_name
    java = [f"java = {version}"] if version else []
    assertion, example = RED_NOTES[".kt" if ".kt" in extensions else ".java"]
    reports = SUREFIRE
    green_reports = ([f"reports.{json.dumps(label)} = {json.dumps(pattern)}"
                      for label, pattern in enterprise.items()] if enterprise else report_lines(tested, reports))
    kotlin = [KOTLIN_IN_PROCESS] if ".kt" in extensions else []
    red = ["mvn", "-B", "-ntp", *kotlin, *(["-pl", "{module}"] if modules else []), "clean", "test",
           "-Dtest={class}"]
    verify = ["mvn", "-B", "-ntp", *kotlin, "clean", "verify"]
    untested = [module for module in modules if module not in tested]
    units = {module: module for module in tested} if modules else {"": "tests"}
    if enterprise:
        units = {pattern.removesuffix(SUREFIRE).rstrip("/"): label
                 for label, pattern in enterprise.items() if pattern.endswith(SUREFIRE)}
    rules, note = class_rules(tests, inventory, read, "MAVEN", units)
    migrations, migration_notes = liquibase_proposal(bases, inventory, names, read)
    lines = header(project) + [
        "[quality]", 'diff = ["git", "diff", "--check"]', *([f"modules = {array(modules)}"] if modules else []),
        'build_directories = ["target"]', 'cache_env = "MAVEN_REPO_LOCAL"', "",
        "[quality.red]", 'selector_kind = "jvm_class"', f"argv = {array(red)}",
        f"reports = {json.dumps(('{module}/' if modules else '') + reports)}", *java, 'uses = ["maven"]',
        'failure_types = ["org.opentest4j.AssertionFailedError", "java.lang.AssertionError"]',
        'output = ["BUILD FAILURE", "There are test failures"]',
        'suite = "the fully qualified test class, package.ClassName"', f"assertion = {json.dumps(assertion)}",
        f"example = '{example}'", "",
        "[[quality.checks]]", 'name = "MAVEN"', f"argv = {array(verify)}", *java, 'uses = ["maven"]',
        *green_reports, "",
        *rules, *migrations,
        "[workspace]", f"files = {array(existing(root, ('pom.xml', *ROOT_FILES)))}",
        f"prefixes = {array([base + 'src/' for base in bases] if not modules else bases)}", "",
        *classification(root, [*extensions, *added], ["*/src/main"] if modules else ["src/main"],
                        ["*/src/test"] if modules else ["src/test"])]
    evidence = ["pom.xml at the top of the repository: a Maven project"
                + (f" with the modules {', '.join(modules)}" if modules else " with one module"),
                f"{len(tests)} {' and '.join(JVM[extension] for extension in extensions)} test "
                f"file{'s' * (len(tests) > 1)} under src/test, such as {tests[0]}{note}",
                (f"<{tag}>{version}</{tag}> in pom.xml: the checks run on JDK {version}" if version
                 else "pom.xml names no Java version: the checks run on the JDK your shell uses"),
                "Surefire writes the JUnit XML reports to target/, which Git must ignore"]
    if kotlin:
        evidence.append(f"Kotlin sources under src: the commands carry {KOTLIN_IN_PROCESS}, since the Kotlin "
                        "compiler daemon outlives the build and a check that leaves a process behind is stopped")
    if untested and not enterprise:
        evidence.append(f"no test files under src/test in {', '.join(untested)}: they write no report, so reports "
                        "names none of them; a module needs a line under reports once it gets its first test")
    if enterprise:
        evidence.append("Maven Failsafe is bound to the verify lifecycle and writes separate integration test reports")
    if any(project.testcontainers for project in projects.values()):
        evidence.append("The Maven build declares a Testcontainers dependency")
    evidence.extend(migration_notes)
    if said:
        evidence.append(said)
    return {"shape": "a Maven project", "text": "\n".join(lines) + "\n", "evidence": evidence,
            "commands": [" ".join(verify)]}
