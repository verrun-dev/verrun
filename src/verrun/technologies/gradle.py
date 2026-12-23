"""Java or Kotlin with the Gradle wrapper, or the Java starter with a local Gradle installation."""
import json
from pathlib import Path
import re

from verrun.proposal_common import (CUT, ROOT_FILES, TOO_LONG, array, classification,
                                   existing, header, report_lines, starter_documents)
from verrun.technologies._gradle import (GRADLE_BUILDS, GRADLE_IT, GRADLE_REPORTS, GRADLE_SETTINGS,
                                         blanked, gradle_modules, gradle_signals, without_comments)
from verrun.technologies._jvm import JVM, RED_NOTES, jvm_sources, resources
from verrun.technologies._jvm_test_rules import class_rules
from verrun.technologies._spring_liquibase import proposal as liquibase_proposal

__all__ = ["recognise"]
ORDER = 30
STARTER_ORDER = 30
STARTER = "Gradle with Java 17"
BUILD_SCRIPT_LANGUAGES = ((".gradle.kts", "Kotlin DSL build scripts"),)

GRADLE_WRAPPER = ("gradlew", "gradle/wrapper/gradle-wrapper.properties", "gradle/wrapper/gradle-wrapper.jar")
GRADLE_FOLDERS = ["build", ".gradle"]  # where Gradle writes in a project folder; the Kotlin plugin adds .kotlin
GRADLE_RUNS_ON = 17  # the oldest JDK a current Gradle itself starts on; an older toolchain is found by Gradle
UNREADABLE = "its {name} could not be read: it is no plain text, or it holds text that looks like a credential"

STARTER_SCRIPTS = {
    "settings.gradle.kts": 'rootProject.name = "words"\n',
    "build.gradle.kts": """// Verrun starter for an installed Gradle and JDK 17.
plugins { java }
repositories { mavenCentral() }
java { toolchain { languageVersion.set(JavaLanguageVersion.of(17)) } }
dependencies {
    testImplementation("org.junit.jupiter:junit-jupiter:5.11.4")
    testRuntimeOnly("org.junit.platform:junit-platform-launcher:1.11.4")
}
tasks.test { useJUnitPlatform() }
""",
}


def starter(project, about):
    files = {
        **STARTER_SCRIPTS,
        "src/main/java/demo/Words.java": r'''package demo;

public class Words {
    public static int count(String text) {
        return text.isBlank() ? 0 : text.trim().split("\\s+").length;
    }
}
''',
        "src/test/java/demo/WordsTest.java": '''package demo;

import org.junit.jupiter.api.Test;
import static org.junit.jupiter.api.Assertions.assertEquals;

class WordsTest {
    @Test
    void countsWordsSplitOnWhitespace() {
        assertEquals(3, Words.count("one two  three"));
    }
}
''',
    }
    return tuple(files), {
        **files,
        **starter_documents(project, about, "src/main/java/demo/", "src/test/java/demo/", "gradle test",
                            "build/ and .gradle/"),
        ".gitignore": "build/\n.gradle/\n",
    }


def uses_installed_gradle(root, names, read, known):
    """Only our exact starter scripts may opt in. Never bypass a partial or ignored wrapper."""
    if not all(name in names and read(name) == script for name, script in STARTER_SCRIPTS.items()):
        return False
    return not any(name in known or (root / name).exists() or (root / name).is_symlink()
                   for name in (*GRADLE_WRAPPER, "gradlew.bat", "gradle.properties", "buildSrc", "gradle"))


def recognise(root, names, read, project, tracked):
    """tracked: every file Git tracks or would track, when the caller knows more than the names it may read."""
    settings = [name for name in GRADLE_SETTINGS if name in names]
    builds = [name for name in GRADLE_BUILDS if name in names]
    if not settings and not builds:
        return None
    if "pom.xml" in names:
        return "it has a Gradle build beside its pom.xml, and which of them builds the project cannot be read"
    if len(settings) > 1 or len(builds) > 1:
        return f"it has both {' and '.join(settings if len(settings) > 1 else builds)} at the top of the repository"
    known = names if tracked is None else tracked
    source = read
    read = getattr(names, "_read_build", read)
    missing = [name for name in GRADLE_WRAPPER if not (root / name).is_file()
               or (tracked is not None and name not in tracked)]
    installed = bool(missing) and uses_installed_gradle(root, names, read, known)
    if missing and not installed:
        return (f"it is a Gradle project without the Gradle wrapper ({missing[0]} is missing or ignored by Git): "
                "Verrun runs ./gradlew, so that every run uses the Gradle version the project names")
    if not installed and not (root / "gradlew").stat().st_mode & 0o111:
        return "its gradlew is not executable, and the checks start it as ./gradlew (chmod +x gradlew)"
    nested = [name for name in names if "/" in name and name.rsplit("/", 1)[1] in GRADLE_SETTINGS
              and not name.startswith("buildSrc/") and "/src/" not in "/" + name]
    if nested:
        return f"it holds more than one Gradle build ({nested[0]}), and so far Verrun verifies one per repository"
    script = read(settings[0]) if settings else ""
    if script is None:
        return UNREADABLE.format(name=settings[0])
    if CUT.search(script):
        return TOO_LONG.format(name=settings[0])
    modules = gradle_modules(script)
    if isinstance(modules, str):
        return modules
    scripts = [name for module in ["", *(module + "/" for module in modules)] for name in
               (module + script for script in GRADLE_BUILDS) if name in names]
    if any(not any(f"{module}/{script}" in names for script in GRADLE_BUILDS) for module in modules):
        return "its Gradle projects are not folders at the top of the repository, each with a build script"
    read_whole = {name: read(name) for name in [*scripts, "gradle/libs.versions.toml"] if name in names}
    unread = next((name for name, text in read_whole.items() if text is None), None)
    if unread:
        return UNREADABLE.format(name=unread)
    cut = next((name for name, text in read_whole.items() if CUT.search(text)), None)
    if cut:
        return TOO_LONG.format(name=cut)
    texts = "\n".join(without_comments(text) for text in read_whole.values())
    integration, containers = gradle_signals([script, *read_whole.values()], known)
    if integration:
        return "Gradle integrationTest needs manual configuration for the task and for separate unit and integration reports"
    if re.search(r"multiplatform", texts, re.I) or any(re.search(r"(^|/)src/common(Main|Test)/", n) for n in names):
        return "it is a Kotlin Multiplatform project, which has other test tasks and source folders"
    if re.search(r"com\.android\b|^[ \t]*android\s*\{", texts, re.M) or any(
            name.endswith("AndroidManifest.xml") for name in names):
        return "it is an Android project, which has other test tasks and source folders"
    bases = [module + "/" for module in modules] or [""]
    tests, extensions, tested = jvm_sources(names, tracked, modules)
    added, said = resources(names, bases)
    folders = [*GRADLE_FOLDERS, *([".kotlin"] if ".kt" in extensions else [])]
    prefixes = ["src/"] if installed else [
        "gradle/", *(["buildSrc/"] if any(name.startswith("buildSrc/") for name in names) else []),
        *(bases if modules else ["src/"])]
    # Looked for among all files Git knows: init does not read inside a folder named build, and would not see it.
    built = [name for name in known if name.startswith(tuple(prefixes)) and set(name.split("/")[:-1]) & set(folders)]
    if built:
        return (f"it keeps {built[0]} in a folder named {next(p for p in built[0].split('/') if p in folders)}, "
                "where Gradle writes what it builds and the checks leave files out of a copy")
    if modules and any(name.startswith("src/") and Path(name).suffix in JVM for name in names):
        return "its root project has source of its own beside its Gradle projects"
    if not tests:
        return "it has a Gradle build and no Kotlin or Java tests under src/test"
    versions = sorted({int(number) for number in
                       re.findall(r"\b(?:jvmToolchain|JavaLanguageVersion\.of)\(\s*(\d+)\s*\)", blanked(texts))})
    version = versions[0] if len(versions) == 1 and versions[0] >= GRADLE_RUNS_ON else None
    java = [f"java = {version}"] if version else []
    assertion, example = RED_NOTES[".kt" if ".kt" in extensions else ".java"]
    runner = ["gradle" if installed else "./gradlew", "--no-daemon", "--console=plain"]
    red = [*runner, ":{module}:test" if modules else "test", "--tests", "{suite}"]
    verify = [*runner, "clean", "build"]
    top = existing(root, (*settings, *builds, "gradle.properties", "gradlew", *ROOT_FILES))
    units = {module: module for module in tested} if modules else {"": "tests"}
    rules, note = class_rules(tests, known, source, "GRADLE", units)
    migrations, migration_notes = liquibase_proposal(bases, known, names, source)
    lines = header(project) + [
        "[quality]", 'diff = ["git", "diff", "--check"]', *([f"modules = {array(modules)}"] if modules else []),
        f"build_directories = {array(folders)}", 'cache_env = "GRADLE_USER_HOME"', "",
        "[quality.red]", 'selector_kind = "jvm_class"', f"argv = {array(red)}",
        f"reports = {json.dumps(('{module}/' if modules else '') + GRADLE_REPORTS)}", *java,
        'failure_types = ["org.opentest4j.AssertionFailedError", "java.lang.AssertionError"]',
        'suite = "the fully qualified test class, package.ClassName"', f"assertion = {json.dumps(assertion)}",
        f"example = '{example}'", "",
        "[[quality.checks]]", 'name = "GRADLE"', f"argv = {array(verify)}", *java,
        *report_lines(tested, GRADLE_REPORTS), "",
        *rules, *migrations,
        "[workspace]", f"files = {array(top)}", f"prefixes = {array(list(dict.fromkeys(prefixes)))}", "",
        *classification(root, [*extensions, *added], ["*/src/main"] if modules else ["src/main"],
                        ["*/src/test"] if modules else ["src/test"])]
    declared = ("several Java toolchains" if len(versions) > 1 else f"a Java {versions[0]} toolchain" if versions
                else "no Java toolchain written as a number")
    build = ("The Verrun starter uses the installed gradle command and JDK 17" if installed else
             f"{(settings or builds)[0]} and the Gradle wrapper at the top of the repository: a Gradle project"
             + (f" with the projects {', '.join(modules)}" if modules else " with one project"))
    evidence = [build,
                f"{len(tests)} {' and '.join(JVM[extension] for extension in extensions)} test "
                f"file{'s' * (len(tests) > 1)} under src/test, such as {tests[0]}{note}",
                (f"a Java {version} toolchain in {', '.join(scripts)}: the checks run on JDK {version}" if version
                 else f"{declared} in the build scripts: the checks run on the JDK your shell uses"),
                "Gradle writes one JUnit XML report per test class to build/test-results/test/, which Git must ignore",
                "the checks get a Gradle home of their own (GRADLE_USER_HOME), so your personal gradle.properties and "
                "init scripts stay out; the first run downloads " +
                ("the test dependencies" if installed else "Gradle and the dependencies again"),
                "the checks run in a copy that holds the files of [workspace] only: a file the build reads from "
                "another place, such as config/, must be added there"]
    evidence.extend(migration_notes)
    if said:
        evidence.append(said)
    if containers:
        evidence.append("The Gradle build declares a Testcontainers dependency")
    return {"shape": "a Gradle project", "text": "\n".join(lines) + "\n", "evidence": evidence,
            "commands": [" ".join(verify)]}
