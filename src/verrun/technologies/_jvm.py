"""Source and resource discovery shared by Maven and Gradle."""
from pathlib import Path

JVM = {".kt": "Kotlin", ".java": "Java"}
RESOURCES = (".properties", ".yml", ".yaml", ".xml", ".sql", ".json", ".html", ".txt")
RED_NOTES = {
    ".kt": ("a kotlin.test or JUnit assertion", 'assertEquals(0, count, "{marker} reason")'),
    ".java": ("a JUnit assertion", 'assertEquals(0, count, "{marker} reason")'),
}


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
