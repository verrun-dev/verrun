"""Source and resource discovery shared by Maven and Gradle."""
from graphlib import CycleError, TopologicalSorter
from pathlib import Path, PurePosixPath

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


def validate_graph(graph):
    try:
        TopologicalSorter(graph).prepare()
    except CycleError:
        raise ValueError("module dependencies form a cycle") from None


def nested_sources(modules, names, inventory):
    """Like jvm_sources, split at a source root instead of the first slash."""
    tests, languages, tested = [], set(), set()
    allowed, candidates = set(names), set(modules)
    for path in inventory:
        if "/src/" not in "/" + path or not path.endswith((".java", ".kt")):
            continue
        module = next((p.as_posix() for p in PurePosixPath(path).parents if p.as_posix() in candidates), None)
        if not module or not path.startswith(module + "/src/"):
            raise ValueError("nested JVM sources outside declared modules need manual configuration")
        if path.startswith(module + "/src/test/"):
            tested.add(module)
            if path in allowed:
                tests.append(path)
        if path in allowed:
            languages.add(PurePosixPath(path).suffix)
    if not tests:
        raise ValueError("the modules have no Java or Kotlin tests under src/test")
    if len({name.replace("/", "-") for name in modules}) != len(modules):
        raise ValueError("ambiguous nested JVM module report labels")
    return sorted(tests), sorted(languages), sorted(tested)
