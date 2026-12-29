"""Read static Gradle build metadata without loading a proposal extension."""
import re

GRADLE_SETTINGS = ("settings.gradle.kts", "settings.gradle")
GRADLE_BUILDS = ("build.gradle.kts", "build.gradle")
QUOTED = r"""(?:"[^"$\\\n]+"|'[^'$\\\n]+')"""
STRING = r""""[^"\n]*"|'[^'\n]*'"""
PROJECT_NAME = r"[A-Za-z0-9][A-Za-z0-9._-]*"  # a folder at the top that can also name a group of reports


def without_comments(text):
    """A build script without its comments. What is inside a quoted text stays: a URL has a //, a pattern a /*."""
    return re.sub(rf"({STRING})|//[^\n]*|/\*.*?\*/", lambda found: found.group(1) or "", text, flags=re.S)


# Literal Test task declarations in the Kotlin and Groovy DSLs. Do not infer a task
# from the name of a directory alone (the conventional integrationTest is the exception).
_TEST_TYPE = r"(?:org\.gradle\.api\.tasks\.testing\.Test|Test|JvmTestSuite)\b"
_NAME = rf"""["']({PROJECT_NAME})["']"""
_TASKS = tuple(re.compile(pattern) for pattern in (
    rf"\b(?:register|create|named)\s*<\s*{_TEST_TYPE}\s*>\s*\(\s*{_NAME}\s*[,)]",
    rf"\b(?:register|create|named|task)\s*\(\s*(?:name\s*:\s*)?{_NAME}\s*,\s*(?:type\s*:\s*)?{_TEST_TYPE}",
    rf"\btask\s+({PROJECT_NAME})\s*\(\s*type\s*:\s*{_TEST_TYPE}",
    rf"\bval\s+({PROJECT_NAME})\s+by\s+(?:tasks\.)?(?:registering|creating)\s*[<(]\s*{_TEST_TYPE}",
    rf"\b({PROJECT_NAME})\s*\(\s*JvmTestSuite\s*\)\s*\{{",
))
_NAMED_IT = re.compile(r"""\b(?:register|create|named|task)\s*\(?\s*["']integrationTest["']""")


def gradle_tasks(script):
    """Non-unit Test tasks. A quoted example of a declaration is not a declaration."""
    text = without_comments(script)
    bare = blanked(text)
    tasks = {m[1] for pattern in _TASKS for m in pattern.finditer(text) if bare[m.start()] != " "}
    if re.search(r"\bintegrationTest\b", bare) or any(bare[m.start()] != " " for m in _NAMED_IT.finditer(text)):
        tasks.add("integrationTest")
    return tasks - {"test"}


def gradle_signals(scripts, names):
    text = "\n".join(scripts)
    integration = bool(gradle_tasks(text) or any(re.search(r"(?:^|/)src/integrationTest/", n) for n in names))
    return integration, bool(re.search(r"\borg\.testcontainers\b", without_comments(text)))


def gradle_layout(modules, settings, scripts, names):
    """Resolve extra Test tasks to their owning projects for both proposal and verification."""
    integration, containers = gradle_signals([settings, *scripts.values()], names)
    tasks = []
    for module in ["", *modules]:
        base = module + "/" if module else ""
        extra = gradle_tasks("\n".join(scripts.get(base + name, "") for name in GRADLE_BUILDS))
        if any(name.startswith(base + "src/integrationTest/") for name in names):
            extra.add("integrationTest")
        if extra and modules and not module:
            raise ValueError("Gradle test tasks at the root need manual report configuration for their projects")
        tasks.extend((module, task) for task in sorted(extra))
    if integration and not tasks:
        raise ValueError("Gradle integration tests need manual report configuration for their projects")
    return tasks, containers


def gradle_task_report(task):
    return f"build/test-results/{task}/TEST-*.xml"


GRADLE_REPORTS = gradle_task_report("test")
GRADLE_IT = gradle_task_report("integrationTest")


def gradle_reports(units, tasks):
    reports = {}
    for module, task in [(unit, "test") for unit in units] + tasks:
        name = {"test": "unit", "integrationTest": "integration"}.get(task, "integration-" + task)
        label = f"{module}-{name}" if module else name
        if label in reports:
            raise ValueError(f"Gradle report label {label} is ambiguous. Configure separate test groups.")
        reports[label] = (module + "/" if module else "") + gradle_task_report(task)
    return reports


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


def describe_coverage(names, read, found, *, descriptor, module_tests):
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
        tasks, containers = gradle_layout(modules, settings_text, texts, names)
        if containers and "Testcontainers dependency" not in found.signals:
            found.signals.append("Testcontainers dependency")
        for task in sorted({task for _, task in tasks}):
            found.signals.append(f"Gradle {task}")
        if tasks or modules:
            units = [module for module in modules if module_tests(names, module + "/", "src/test/")]
            found.required.update(gradle_reports(units if modules else [""], tasks))
