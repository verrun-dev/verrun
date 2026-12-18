"""What at least two of the proposal modules use: the constants and the helpers that write a proposed verrun.toml.

It holds only what two or more technologies use. Code that one technology alone uses stays in that technology's
module. It imports only the standard library.
"""
import json
from pathlib import Path

ROOT_FILES = ("README.md", "AGENTS.md", "CHANGELOG.md", ".gitignore")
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
    documents = ["README.md", *existing(root, ("AGENTS.md", "CHANGELOG.md"))]
    return ["[classification]", f"source_extensions = {array(extensions)}",
            f"production_directories = {array(production)}", f"test_directories = {array(tests)}",
            'documentation_extensions = [".md"]', f"documentation_files = {array(documents)}",
            "documentation_directories = []"]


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
