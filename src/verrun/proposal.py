"""A proposed verrun.toml for a repository init reads: its checks, workspace and classification.

Nothing here runs a command. A proposal is text with the evidence for each part, shown to the owner, and it
becomes the project's settings only when the owner says yes at a terminal. Three shapes are recognised: a Maven
project, a Gradle project of Java or Kotlin on the JVM that has the Gradle wrapper, and a Python project tested
with unittest. Anything else gets no proposal, and init keeps the settings that only let Verrun read the
repository.
"""
import json
from pathlib import Path
import re

ROOT_FILES = ("README.md", "AGENTS.md", "CHANGELOG.md", ".gitignore")
PYTHON_BUILD_FILES = ("pyproject.toml", "setup.py", "setup.cfg", "requirements.txt", "requirements-dev.txt")
JVM = {".kt": "Kotlin", ".java": "Java"}
RESOURCES = (".properties", ".yml", ".yaml", ".xml", ".sql", ".json", ".html", ".txt")
RED_NOTES = {
    ".kt": ("a kotlin.test or JUnit assertion", 'assertEquals(0, count, "{marker} reason")'),
    ".java": ("a JUnit assertion", 'assertEquals(0, count, "{marker} reason")'),
}


def array(values):
    return "[" + ", ".join(json.dumps(value) for value in values) + "]"


def existing(root, names):
    return [name for name in names if (root / name).is_file() and not (root / name).is_symlink()]


def header(project):
    return ["# Shared Verrun settings for this repository. Commit this file.",
            "# Proposed by init from the files named in its output, and accepted by a person at a terminal.",
            "# Providers, roles and pipelines are the engine's defaults; verrun.local.toml holds personal settings.",
            "schema_version = 2", f"project = {json.dumps(project)}", ""]


def classification(root, extensions, production, tests):
    documents = ["README.md", *existing(root, ("AGENTS.md",))]
    return ["[classification]", f"source_extensions = {array(extensions)}",
            f"production_directories = {array(production)}", f"test_directories = {array(tests)}",
            'documentation_extensions = [".md"]', f"documentation_files = {array(documents)}",
            "documentation_directories = []"]


def python_unittest(root, names, read, project):
    tests = [name for name in names if re.search(r"(^|/)test_[^/]*\.py$", name)]
    if not tests:
        return None
    folders = sorted({name.split("/")[0] for name in tests if "/" in name})
    if len(folders) != 1 or any("/" not in name for name in tests):
        return "its Python tests are not in one folder at the top of the repository"
    folder = folders[0]
    texts = [read(name) or "" for name in tests[:20]]
    if any(re.search(r"^\s*(import|from)\s+pytest\b", text, re.M) for text in texts):
        return "its tests use pytest, and so far Verrun verifies Python projects tested with unittest"
    if not any(re.search(r"^\s*(import|from)\s+unittest\b", text, re.M) for text in texts):
        return "its Python tests do not import unittest"
    sources = [name for name in names if name.endswith(".py") and not name.startswith(folder + "/")
               and name not in PYTHON_BUILD_FILES]
    if any("/" not in name for name in sources):
        return "it has Python modules at the top of the repository, outside any folder"
    if any(name.startswith("build/") for name in names):
        return "it keeps files in build/, where the test reports would be written"
    tops = sorted({name.split("/")[0] for name in sources})
    if not tops:
        return "it has Python tests and no Python source folder"
    path, production = ("src", ["src"]) if "src" in tops else (".", tops)
    runner = ["python3", "-B", "{engine_unittest_junit}", "--path", path, "--output"]
    lines = header(project) + [
        "[quality]", 'diff = ["git", "diff", "--check"]', 'build_directories = ["build", "__pycache__"]', "",
        "[quality.red]", f"argv = {array([*runner, 'build/red.xml', '{test_file}'])}", 'reports = "build/red.xml"',
        'failure_types = ["AssertionError"]', 'suite = "the name of the test file without .py"',
        'assertion = "a unittest assert method"', "example = 'self.assertEqual(0, count, \"{marker} reason\")'", "",
        "[[quality.checks]]", 'name = "UNITTEST"',
        f"argv = {array([*runner, 'build/tests.xml', '--discover', folder])}",
        'reports = { tests = "build/tests.xml" }', "",
        "[workspace]", f"files = {array(existing(root, (*ROOT_FILES[:1], *PYTHON_BUILD_FILES, *ROOT_FILES[1:])))}",
        f"prefixes = {array([top + '/' for top in dict.fromkeys([*production, folder])])}", "",
        *classification(root, [".py"], production, [folder])]
    evidence = [f"{len(tests)} test file{'s' * (len(tests) > 1)} in {folder}/ that import unittest, such as {tests[0]}",
                f"Python source in {', '.join(top + '/' for top in production)}: imported with --path {path}",
                "the engine's own unittest runner writes the JUnit XML reports to build/, which Git must ignore"]
    return {"shape": "a Python project tested with unittest", "text": "\n".join(lines) + "\n", "evidence": evidence,
            "commands": [" ".join([*runner, "build/tests.xml", "--discover", folder])]}


def java_version(pom):
    for tag in ("java.version", "maven.compiler.release", "maven.compiler.target"):
        found = re.search(rf"<{re.escape(tag)}>\s*(\d+)\s*</{re.escape(tag)}>", pom)
        if found and int(found.group(1)) >= 11:
            return int(found.group(1)), tag
    return None, None


def resources(names, bases):
    """The resource extensions tracked under src/main/resources, in the order of RESOURCES, and why they are named."""
    found = {base + "src/main/resources/": {Path(name).suffix for name in names
                                           if name.startswith(base + "src/main/resources/")} & set(RESOURCES)
             for base in bases}
    added = [extension for extension in RESOURCES if any(extension in held for held in found.values())]
    if not added:
        return [], None
    holders = [folder for folder, held in found.items() if held]
    return added, (f"resource files ({', '.join(added)}) in {', '.join(holders)}: source_extensions names them "
                   "so that a task can change those files")


def maven(root, names, read, project):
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


GRADLE_SETTINGS = ("settings.gradle.kts", "settings.gradle")
GRADLE_BUILDS = ("build.gradle.kts", "build.gradle")
GRADLE_WRAPPER = ("gradlew", "gradle/wrapper/gradle-wrapper.properties", "gradle/wrapper/gradle-wrapper.jar")
GRADLE_FOLDERS = ["build", ".gradle"]  # where Gradle writes in a project folder; the Kotlin plugin adds .kotlin
GRADLE_REPORTS = "build/test-results/test/TEST-*.xml"
GRADLE_RUNS_ON = 17  # the oldest JDK a current Gradle itself starts on; an older toolchain is found by Gradle
QUOTED = r"""(?:"[^"$\\\n]+"|'[^'$\\\n]+')"""
STRING = r""""[^"\n]*"|'[^'\n]*'"""
PROJECT_NAME = r"[A-Za-z0-9][A-Za-z0-9._-]*"  # a folder at the top that can also name a group of reports
UNREADABLE = "its {name} could not be read: it is no plain text, or it holds text that looks like a credential"
TOO_LONG = "its {name} is too long to be read whole, and a part of a build script is not a basis for the checks"
CUT = re.compile(r"\n\[\.\.\. cut at \d+ bytes\]\Z")  # how init marks a file it did not read to its end


def without_comments(text):
    """A build script without its comments. What is inside a quoted text stays: a URL has a //, a pattern a /*."""
    return re.sub(rf"({STRING})|//[^\n]*|/\*.*?\*/", lambda found: found.group(1) or "", text, flags=re.S)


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


def gradle(root, names, read, project, tracked=None):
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
    missing = [name for name in GRADLE_WRAPPER if not (root / name).is_file()
               or (tracked is not None and name not in tracked)]
    if missing:
        return (f"it is a Gradle project without the Gradle wrapper ({missing[0]} is missing or ignored by Git): "
                "Verrun runs ./gradlew, so that every run uses the Gradle version the project names")
    if not (root / "gradlew").stat().st_mode & 0o111:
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
    if re.search(r"multiplatform", texts, re.I) or any(re.search(r"(^|/)src/common(Main|Test)/", n) for n in names):
        return "it is a Kotlin Multiplatform project, which has other test tasks and source folders"
    if re.search(r"com\.android\b|^[ \t]*android\s*\{", texts, re.M) or any(
            name.endswith("AndroidManifest.xml") for name in names):
        return "it is an Android project, which has other test tasks and source folders"
    bases = [module + "/" for module in modules] or [""]
    extensions = sorted({Path(name).suffix for name in names if Path(name).suffix in JVM
                         and any(name.startswith(base + "src/") for base in bases)})
    added, said = resources(names, bases)
    folders = [*GRADLE_FOLDERS, *([".kotlin"] if ".kt" in extensions else [])]
    prefixes = ["gradle/", *(["buildSrc/"] if any(name.startswith("buildSrc/") for name in names) else []),
                *(bases if modules else ["src/"])]
    # Looked for among all files Git knows: init does not read inside a folder named build, and would not see it.
    built = [name for name in known if name.startswith(tuple(prefixes)) and set(name.split("/")[:-1]) & set(folders)]
    if built:
        return (f"it keeps {built[0]} in a folder named {next(p for p in built[0].split('/') if p in folders)}, "
                "where Gradle writes what it builds and the checks leave files out of a copy")
    if modules and any(name.startswith("src/") and Path(name).suffix in JVM for name in names):
        return "its root project has source of its own beside its Gradle projects"
    tests = [name for name in names if any(name.startswith(base + "src/test/") for base in bases)
             and Path(name).suffix in JVM]
    if not tests:
        return "it has a Gradle build and no Kotlin or Java tests under src/test"
    tested = [module for module in modules if any(name.startswith(module + "/src/test/") for name in tests)]
    versions = sorted({int(number) for number in
                       re.findall(r"\b(?:jvmToolchain|JavaLanguageVersion\.of)\(\s*(\d+)\s*\)", blanked(texts))})
    version = versions[0] if len(versions) == 1 and versions[0] >= GRADLE_RUNS_ON else None
    java = [f"java = {version}"] if version else []
    assertion, example = RED_NOTES[".kt" if ".kt" in extensions else ".java"]
    wrapper = ["./gradlew", "--no-daemon", "--console=plain"]
    red = [*wrapper, ":{module}:test" if modules else "test", "--tests", "{suite}"]
    verify = [*wrapper, "clean", "build"]
    groups = ", ".join(f"{json.dumps(module)} = {json.dumps(f'{module}/{GRADLE_REPORTS}')}" for module in tested)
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
        "reports = { " + (groups or f"tests = {json.dumps(GRADLE_REPORTS)}") + " }", "",
        "[workspace]", f"files = {array(top)}", f"prefixes = {array(list(dict.fromkeys(prefixes)))}", "",
        *classification(root, [*extensions, *added], ["*/src/main"] if modules else ["src/main"],
                        ["*/src/test"] if modules else ["src/test"])]
    declared = ("several Java toolchains" if len(versions) > 1 else f"a Java {versions[0]} toolchain" if versions
                else "no Java toolchain written as a number")
    evidence = [f"{(settings or builds)[0]} and the Gradle wrapper at the top of the repository: a Gradle project"
                + (f" with the projects {', '.join(modules)}" if modules else " with one project"),
                f"{len(tests)} {' and '.join(JVM[extension] for extension in extensions)} test "
                f"file{'s' * (len(tests) > 1)} under src/test, such as {tests[0]}",
                (f"a Java {version} toolchain in {', '.join(scripts)}: the checks run on JDK {version}" if version
                 else f"{declared} in the build scripts: the checks run on the JDK your shell uses"),
                "Gradle writes one JUnit XML report per test class to build/test-results/test/, which Git must ignore",
                "the checks get a Gradle home of their own (GRADLE_USER_HOME), so your personal gradle.properties and "
                "init scripts stay out; the first run downloads Gradle and the dependencies again",
                "the checks run in a copy that holds the files of [workspace] only: a file the build reads from "
                "another place, such as config/, must be added there"]
    if said:
        evidence.append(said)
    return {"shape": "a Gradle project", "text": "\n".join(lines) + "\n", "evidence": evidence,
            "commands": [" ".join(verify)]}


def propose(root, names, read, tracked=None):
    """names: the files Git tracks or would track that init may read. read: name -> text or None, never a secret.
    tracked: all the files Git tracks or would track, also those whose content is never read, or None.
    Returns a proposal, or the reason there is none as a sentence that completes "No proposal: ..."."""
    project = re.sub(r"[^A-Za-z0-9._-]+", "-", Path(root).name).strip("-") or "project"
    reasons = []
    # Gradle last: a repository that got a Maven or Python proposal before Gradle was read still gets it.
    for shape in (maven, python_unittest, lambda *given: gradle(*given, tracked=tracked)):
        found = shape(Path(root), names, read, project)
        if isinstance(found, dict):
            return found
        if found:
            reasons.append(found)
    return "; ".join(reasons) or ("it is neither a Maven project, a Gradle project with the wrapper, nor a Python "
                                  "project tested with unittest")
