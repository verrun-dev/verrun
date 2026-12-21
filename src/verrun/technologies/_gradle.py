"""Read static Gradle build metadata without loading a proposal extension."""
import re

GRADLE_SETTINGS = ("settings.gradle.kts", "settings.gradle")
GRADLE_BUILDS = ("build.gradle.kts", "build.gradle")
GRADLE_IT = "build/test-results/integrationTest/TEST-*.xml"
GRADLE_REPORTS = "build/test-results/test/TEST-*.xml"
QUOTED = r"""(?:"[^"$\\\n]+"|'[^'$\\\n]+')"""
STRING = r""""[^"\n]*"|'[^'\n]*'"""
PROJECT_NAME = r"[A-Za-z0-9][A-Za-z0-9._-]*"  # a folder at the top that can also name a group of reports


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
