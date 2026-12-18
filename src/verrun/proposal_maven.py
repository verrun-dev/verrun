"""The proposal for a Maven project. Nothing here runs a command or writes a file."""
import json
from pathlib import Path
import re

from .proposal_common import (JVM, RED_NOTES, ROOT_FILES, array, classification, existing, header, resources,
                              starter_documents)

__all__ = ["recognise"]

STARTER = "Maven with Java 21"
TEST_COMMAND = "mvn test"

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


def java_version(pom):
    for tag in ("java.version", "maven.compiler.release", "maven.compiler.target"):
        found = re.search(rf"<{re.escape(tag)}>\s*(\d+)\s*</{re.escape(tag)}>", pom)
        if found and int(found.group(1)) >= 11:
            return int(found.group(1)), tag
    return None, None


def recognise(root, names, read, project, tracked):
    if "pom.xml" not in names:
        return None
    pom = read("pom.xml")
    if pom is None:
        return "its pom.xml could not be read as text"
    modules = re.findall(r"<module>\s*([^<\s]+)\s*</module>", pom)
    if any("/" in module or not (root / module / "pom.xml").is_file() for module in modules):
        return "its Maven modules are not folders at the top of the repository"
    bases = [module + "/" for module in modules] or [""]
    tests = [name for name in names if any(name.startswith(base + "src/test/") for base in bases)
             and Path(name).suffix in JVM]
    if not tests:
        return "it has a pom.xml and no Kotlin or Java tests under src/test"
    extensions = sorted({Path(name).suffix for name in names if Path(name).suffix in JVM
                         and any(name.startswith(base + "src/") for base in bases)})
    added, said = resources(names, bases)
    version, tag = java_version(pom)
    java = [f"java = {version}"] if version else []
    assertion, example = RED_NOTES[".kt" if ".kt" in extensions else ".java"]
    reports = "target/surefire-reports/TEST-*.xml"
    red = ["mvn", "-B", "-ntp", *(["-pl", "{module}"] if modules else []), "clean", "test", "-Dtest={class}"]
    verify = ["mvn", "-B", "-ntp", "clean", "verify"]
    tested = [module for module in modules if any(name.startswith(module + "/src/test/") for name in tests)]
    untested = [module for module in modules if module not in tested]
    groups = ", ".join(f"{json.dumps(module)} = {json.dumps(f'{module}/{reports}')}" for module in tested)
    lines = header(project) + [
        "[quality]", 'diff = ["git", "diff", "--check"]', *([f"modules = {array(modules)}"] if modules else []),
        'build_directories = ["target"]', "",
        "[quality.red]", f"argv = {array(red)}",
        f"reports = {json.dumps(('{module}/' if modules else '') + reports)}", *java, 'uses = ["maven"]',
        'failure_types = ["org.opentest4j.AssertionFailedError", "java.lang.AssertionError"]',
        'output = ["BUILD FAILURE", "There are test failures"]',
        'suite = "the fully qualified test class, package.ClassName"', f"assertion = {json.dumps(assertion)}",
        f"example = '{example}'", "",
        "[[quality.checks]]", 'name = "MAVEN"', f"argv = {array(verify)}", *java, 'uses = ["maven"]',
        "reports = { " + (groups or f"tests = {json.dumps(reports)}") + " }", "",
        "[workspace]", f"files = {array(existing(root, ('pom.xml', *ROOT_FILES)))}",
        f"prefixes = {array([base + 'src/' for base in bases] if not modules else bases)}", "",
        *classification(root, [*extensions, *added], ["*/src/main"] if modules else ["src/main"],
                        ["*/src/test"] if modules else ["src/test"])]
    evidence = ["pom.xml at the top of the repository: a Maven project"
                + (f" with the modules {', '.join(modules)}" if modules else " with one module"),
                f"{len(tests)} {' and '.join(JVM[extension] for extension in extensions)} test "
                f"file{'s' * (len(tests) > 1)} under src/test, such as {tests[0]}",
                (f"<{tag}>{version}</{tag}> in pom.xml: the checks run on JDK {version}" if version
                 else "pom.xml names no Java version: the checks run on the JDK your shell uses"),
                "Surefire writes the JUnit XML reports to target/, which Git must ignore"]
    if untested:
        evidence.append(f"no test files under src/test in {', '.join(untested)}: they write no report, so reports "
                        "names none of them; a module needs a line under reports once it gets its first test")
    if said:
        evidence.append(said)
    return {"shape": "a Maven project", "text": "\n".join(lines) + "\n", "evidence": evidence,
            "commands": [" ".join(verify)]}
