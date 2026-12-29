"""Find tracked repository contracts used by JVM tests while proposing the initial workspace."""
from pathlib import PurePosixPath
import re

from verrun.technologies._jvm_methods import NON_CODE

_CONTRACTS = {f"{stem}.{ext}" for stem in ("openapi", "swagger") for ext in ("yaml", "yml", "json")}
# Consume comments and standalone strings before looking for an actual path constructor.
_CONTRACT_CALL = re.compile(
    NON_CODE.pattern + r'|\b(?:Path\.of|Paths\.get|File)\s*\(\s*'
    r'(?P<parents>(?:"\.\."\s*,\s*)*)"(?P<up>(?:\.\./)*)(?:\./)?(?P<name>[\w.-]+)"\s*\)', re.S)


def root_contracts(names, bases, extra_roots=()):
    """Resolve literal test inputs from the module working directory, without opening a contract."""
    indexed = getattr(names, "_indexed_regular", None)
    read = getattr(names, "_read_sample", None)
    if not indexed or not read:
        return []
    candidates = {name for name in _CONTRACTS.intersection(names) if indexed(name)}
    if not candidates:
        return []
    # Match entire source roots, including nested modules, without scanning every module per file.
    sources = {base + "src/test" for base in bases}.union(extra_roots)
    roots = {PurePosixPath(root): ("/" + root).rpartition("/src/")[0].count("/") for root in sources}
    found = set()
    for path in sorted(names):
        if found == candidates:
            break
        if not path.endswith((".java", ".kt")):
            continue
        depth = next((roots[p] for p in PurePosixPath(path).parents if p in roots), None)
        if depth is None:
            continue
        try:
            source = read(path)
        except OSError:
            continue
        if not source or not any(name in source for name in candidates):
            continue
        # Only an exact number of parent steps resolves to the repository root.
        for match in _CONTRACT_CALL.finditer(source):
            if match["name"] in candidates and match["parents"].count(",") + match["up"].count("/") == depth:
                found.add(match["name"])
    return sorted(found)
