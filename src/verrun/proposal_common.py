"""What at least two of the proposal modules use: the constants and the helpers that write a proposed verrun.toml.

It holds only what two or more technologies use. Code that one technology alone uses stays in that technology's
module. It imports only the standard library.
"""
import json
from pathlib import Path
import re

ROOT_FILES = ("README.md", "AGENTS.md", "CHANGELOG.md", ".gitignore")
# What a repository may hold, beside files under .verrun/, and still be offered a starter.
STARTER_ALLOWED = ("README.md", "AGENTS.md", "LICENSE", "LICENSE.md", ".gitignore")
TOO_LONG = "its {name} is too long to be read whole, and a part of a build script is not a basis for the checks"
CUT = re.compile(r"\n\[\.\.\. cut at \d+ bytes\]\Z")  # how init marks a file it did not read to its end
JVM = {".kt": "Kotlin", ".java": "Java"}
RESOURCES = (".properties", ".yml", ".yaml", ".xml", ".sql", ".json", ".html", ".txt")
RED_NOTES = {
    ".kt": ("a kotlin.test or JUnit assertion", 'assertEquals(0, count, "{marker} reason")'),
    ".java": ("a JUnit assertion", 'assertEquals(0, count, "{marker} reason")'),
}


def array(values):
    return "[" + ", ".join(json.dumps(value) for value in values) + "]"


def jvm_sources(names, tracked, modules):
    """Index declared modules in one pass. Excluded tests count for reports but never appear as examples."""
    readable, declared = set(names), set(modules)
    tests, tested, extensions = [], set(), set()
    for name in names if tracked is None else tracked:
        module, path = "", name
        if modules:
            module, _, path = name.partition("/")
            if module not in declared:
                continue
        if not path.startswith("src/") or (suffix := Path(name).suffix) not in JVM:
            continue
        if path.startswith("src/test/"):
            tested.add(module)
            if name in readable:
                tests.append(name)
        if name in readable:
            extensions.add(suffix)
    return tests, sorted(extensions), [module for module in modules if module in tested]


def report_lines(modules, pattern):
    """Dotted keys keep long report maps readable and valid on Python 3.11 (TOML 1.0)."""
    groups = [f"{json.dumps(module)} = {json.dumps(f'{module}/{pattern}')}" for module in modules]
    if len(groups) > 2:
        return ["reports." + group for group in groups]
    return ["reports = { " + (", ".join(groups) or f"tests = {json.dumps(pattern)}") + " }"]


def existing(root, names):
    return [name for name in names if (root / name).is_file() and not (root / name).is_symlink()]


def header(project):
    return ["# Shared Verrun settings for this repository. Commit this file.",
            "# Proposed by init from the files named in its output, and accepted by a person at a terminal.",
            "# Providers, roles and pipelines are the engine's defaults; verrun.local.toml holds personal settings.",
            "schema_version = 2", f"project = {json.dumps(project)}", ""]


def classification(root, extensions, production, tests):
    documents = ["README.md", *existing(root, ("AGENTS.md", "CHANGELOG.md"))]
    return ["[classification]", f"source_extensions = {array(extensions)}",
            f"production_directories = {array(production)}", f"test_directories = {array(tests)}",
            'documentation_extensions = [".md"]', f"documentation_files = {array(documents)}",
            "documentation_directories = []"]


def resources(names, bases):
    """The resource extensions tracked under src/main/resources, in the order of RESOURCES, and why they are named."""
    found = {base + "src/main/resources/": set() for base in bases}
    for name in names:
        base, folder, _ = name.partition("src/main/resources/")
        if folder and base + folder in found and (suffix := Path(name).suffix) in RESOURCES:
            found[base + folder].add(suffix)
    added = [extension for extension in RESOURCES if any(extension in held for held in found.values())]
    if not added:
        return [], None
    holders = [folder for folder, held in found.items() if held]
    return added, (f"resource files ({', '.join(added)}) in {', '.join(holders)}: source_extensions names them "
                   "so that a task can change those files")


def starter_documents(project, about, source, tests, command, ignored):
    """The README.md and AGENTS.md of a starter, made without a model. The answer about the project stands as
    typed under its own heading, and the heading is left out when the answer is empty."""
    agents = ["# Agents", ""]
    if about.strip():
        agents += ["## About this project", "", about, ""]
    agents += ["## Where things belong", "", f"- Source: {source}", f"- Tests: {tests}", "",
               "## Tests", "", "Run the tests with one command:", "", f"    {command}", "",
               "## Secrets and build output", "",
               f"Do not commit secrets. Keep build output ({ignored}) out of commits.", ""]
    readme = [f"# {project}", "", "Run the tests:", "", f"    {command}", ""]
    return {"README.md": "\n".join(readme), "AGENTS.md": "\n".join(agents)}
