"""Java or Kotlin with the Gradle wrapper, or the Java starter with a local Gradle installation."""
import json
from pathlib import Path
import re

from verrun.proposal_common import (CUT, ROOT_FILES, TOO_LONG, array, classification,
                                   existing, header, report_lines, starter_documents)
from verrun.technologies._pom import descriptor, module_tests
from verrun.technologies._jvm import JVM, RED_NOTES, jvm_sources, resources

__all__ = ["recognise"]
ORDER = 30
STARTER_ORDER = 30
STARTER = "Gradle with Java 17"
BUILD_SCRIPT_LANGUAGES = ((".gradle.kts", "Kotlin DSL build scripts"),)

GRADLE_SETTINGS = ("settings.gradle.kts", "settings.gradle")
GRADLE_BUILDS = ("build.gradle.kts", "build.gradle")
GRADLE_WRAPPER = ("gradlew", "gradle/wrapper/gradle-wrapper.properties", "gradle/wrapper/gradle-wrapper.jar")
GRADLE_FOLDERS = ["build", ".gradle"]  # where Gradle writes in a project folder; the Kotlin plugin adds .kotlin
GRADLE_IT = "build/test-results/integrationTest/TEST-*.xml"
GRADLE_REPORTS = "build/test-results/test/TEST-*.xml"
GRADLE_RUNS_ON = 17  # the oldest JDK a current Gradle itself starts on; an older toolchain is found by Gradle
QUOTED = r"""(?:"[^"$\\\n]+"|'[^'$\\\n]+')"""
STRING = r""""[^"\n]*"|'[^'\n]*'"""
PROJECT_NAME = r"[A-Za-z0-9][A-Za-z0-9._-]*"  # a folder at the top that can also name a group of reports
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


def without_comments(text):
    """A build script without its comments. What is inside a quoted text stays: a URL has a //, a pattern a /*."""
    return re.sub(rf"({STRING})|//[^\n]*|/\*.*?\*/", lambda found: found.group(1) or "", text, flags=re.S)


def gradle_signals(scripts, names):
    text = "\n".join(without_comments(script) for script in scripts)
    named_task = r"""\b(?:register|create|named|task)\s*(?:<[^<>\n]+>\s*)?\(?\s*["']integrationTest["']"""
    integration = bool(re.search(r"\bintegrationTest\b", blanked(text)) or
                       re.search(named_task, text) or
                       any(re.search(r"(?:^|/)src/integrationTest/", name) for name in names))
    return integration, bool(re.search(r"\borg\.testcontainers\b", text))


def blanked(text):
    """A script with what is inside every quoted text replaced by spaces: where a statement stands, and what is
    code, can then be read without reading into a name or a pattern."""
    return re.sub(STRING, lambda found: '"' + " " * (len(found.group(0)) - 2) + '"', text)


def governed(before):
    """Whether the statement that follows this text belongs to a condition or a loop without braces, also when that
    stands on a line of its own."""
    before = before.rstrip()
    if re.search(r"(\b(else|do|return)|->|\?:|&&|\|\||=|\?)\Z", before):
        return True
    if not before.endswith(")"):
        return False
    depth = 0
    for at in range(len(before) - 1, -1, -1):
        depth += (before[at] == ")") - (before[at] == "(")
        if depth == 0:
            return re.search(r"\b(if|for|while|when|switch)\s*\Z", before[:at]) is not None
    return True


def gradle_modules(settings):
    """The projects a settings script includes, as the folders they are in, or the reason they cannot be read.

    Only an include of quoted names that stands alone is read: include("app", "core") and include 'app', 'core'.
    One inside a block or after a condition may not happen, and anything computed when the build starts is not
    guessed at."""
    text = without_comments(settings)
    bare = blanked(text)
    if re.search(r"\bincludeBuild\b", bare):
        return "it is a composite build (includeBuild), and so far Verrun verifies one Gradle build per repository"
    if re.search(r"\bincludeFlat\b|\b(?:project|findProject)\s*\(|\.children\b|\.projectDir\b", bare):
        return "its settings script moves or renames a project, so its folder cannot be read from its name"
    if re.search(r"\bapply\b\s*\(?\s*from\b", bare):
        return "its settings script applies another script, which can include projects that cannot be read here"
    modules = []
    statement = re.compile(r"include\b[ \t]*(\(([^()]*)\)|(?:[^\n(]*,\s*\n)*[^\n(]*)")
    for place in re.finditer(r"\binclude\b", bare):
        before = bare[:place.start()]
        if before.count("{") > before.count("}") or before.rsplit("\n", 1)[-1].strip() or governed(before):
            return ("its settings script includes a project inside a block or after a condition, so whether it is "
                    "included cannot be read without running it")
        found = statement.match(text, place.start())
        arguments = found.group(2) if found.group(2) is not None else found.group(1)
        # a comma after the last name is Kotlin's, inside the parentheses; without them it would continue the line
        form = rf"\s*{QUOTED}(\s*,\s*{QUOTED})*\s*" + (r"(,\s*)?" if found.group(2) is not None else "")
        if not re.fullmatch(form, arguments):
            return ("its settings script computes the projects it includes (include "
                    + " ".join(arguments.split())[:60] + "), so they cannot be read without running it")
        modules += [name[1:-1].removeprefix(":") for name in re.findall(QUOTED, arguments)]
    nested = next((module for module in modules if ":" in module or "/" in module), None)
    if nested:
        return (f"it has nested Gradle projects ({nested}), and so far Verrun verifies projects that are folders "
                "at the top of the repository")
    odd = next((module for module in modules if not re.fullmatch(PROJECT_NAME, module)), None)
    if odd is not None:
        return f"its Gradle project {odd!r} has a name Verrun cannot use for a folder and a group of reports"
    return list(dict.fromkeys(modules))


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
    lines = header(project) + [
        "[quality]", 'diff = ["git", "diff", "--check"]', *([f"modules = {array(modules)}"] if modules else []),
        f"build_directories = {array(folders)}", 'cache_env = "GRADLE_USER_HOME"', "",
        "[quality.red]", f"argv = {array(red)}",
        f"reports = {json.dumps(('{module}/' if modules else '') + GRADLE_REPORTS)}", *java,
        'failure_types = ["org.opentest4j.AssertionFailedError", "java.lang.AssertionError"]',
        'suite = "the fully qualified test class, package.ClassName"', f"assertion = {json.dumps(assertion)}",
        f"example = '{example}'", "",
        "[[quality.checks]]", 'name = "GRADLE"', f"argv = {array(verify)}", *java,
        *report_lines(tested, GRADLE_REPORTS), "",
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
                f"file{'s' * (len(tests) > 1)} under src/test, such as {tests[0]}",
                (f"a Java {version} toolchain in {', '.join(scripts)}: the checks run on JDK {version}" if version
                 else f"{declared} in the build scripts: the checks run on the JDK your shell uses"),
                "Gradle writes one JUnit XML report per test class to build/test-results/test/, which Git must ignore",
                "the checks get a Gradle home of their own (GRADLE_USER_HOME), so your personal gradle.properties and "
                "init scripts stay out; the first run downloads " +
                ("the test dependencies" if installed else "Gradle and the dependencies again"),
                "the checks run in a copy that holds the files of [workspace] only: a file the build reads from "
                "another place, such as config/, must be added there"]
    if said:
        evidence.append(said)
    if containers:
        evidence.append("The Gradle build declares a Testcontainers dependency")
    return {"shape": "a Gradle project", "text": "\n".join(lines) + "\n", "evidence": evidence,
            "commands": [" ".join(verify)]}


def describe_coverage(names, read, found):
    settings = sorted(names.intersection(GRADLE_SETTINGS))
    builds = sorted(names.intersection(GRADLE_BUILDS))
    if settings or builds:
        found.signals.append("Gradle test")
        if len(settings) > 1 or len(builds) > 1:
            raise ValueError("its Gradle build has competing descriptors and needs manual report configuration")
        settings_text = descriptor(read, settings[0]) if settings else ""
        modules = gradle_modules(settings_text)
        if isinstance(modules, str):
            raise ValueError(modules)
        scripts = builds + [f"{module}/{name}" for module in modules for name in GRADLE_BUILDS
                            if f"{module}/{name}" in names]
        if "gradle/libs.versions.toml" in names:
            scripts.append("gradle/libs.versions.toml")
        texts = {name: descriptor(read, name) for name in scripts}
        integration, containers = gradle_signals([settings_text, *texts.values()], names)
        if containers and "Testcontainers dependency" not in found.signals:
            found.signals.append("Testcontainers dependency")
        if integration:
            found.signals.append("Gradle integrationTest")
            bases = ["", *(module + "/" for module in modules)]
            it_bases = [base for base in bases if module_tests(names, base, "src/integrationTest/")
                        or gradle_signals([texts.get(base + name, "") for name in GRADLE_BUILDS], ())[0]]
            if not it_bases or (modules and "" in it_bases):
                raise ValueError("Gradle integrationTest needs manual report configuration for its projects")
            unit_bases = [base for base in bases if module_tests(names, base, "src/test/")] or it_bases
            found.required.update({base.replace("/", "-") + "gradle-unit": base + GRADLE_REPORTS
                                   for base in unit_bases})
            found.required.update({base.replace("/", "-") + "gradle-integration": base + GRADLE_IT
                                   for base in it_bases})
