"""Conservative import edges among already existing Java and Kotlin writers."""
import re

from verrun.technologies._jvm_methods import NON_CODE


class AmbiguousImport(ValueError):
    """More than one source declares the same imported type."""


_PACKAGE = re.compile(r"^[ \t]*package[ \t]+([\w.]+)[ \t]*;?[ \t]*$", re.M)
_IMPORT = re.compile(r"^[ \t]*import[ \t]+([\w.]+)(?:[ \t]+as[ \t]+\w+)?[ \t]*;?[ \t]*$", re.M)
_TOKEN = re.compile(r"[{}]|\b(?:class|interface|record|object)\s+(\w+)")


def imports(sources):
    """Resolve explicit imports of top-level types. A missing source contributes no evidence."""
    declarations, uses = {}, {}
    for path, text in sources.items():
        if not text or not path.endswith((".java", ".kt")):
            continue
        code = NON_CODE.sub(" ", text.replace("\r\n", "\n"))
        uses[path] = _IMPORT.findall(code)
        package = _PACKAGE.search(code)
        if not package:
            continue
        depth = 0
        for token in _TOKEN.finditer(code):
            if token[1] is None:
                depth += 1 if token[0] == "{" else -1
            elif depth == 0:
                declarations.setdefault(f"{package[1]}.{token[1]}", set()).add(path)
    edges = set()
    for path, names in uses.items():
        for name in names:
            matches = declarations.get(name, ())
            if len(matches) > 1:
                raise AmbiguousImport("Identify which module provides each imported type")
            edges.update((path, provider) for provider in matches if provider != path)
    return edges
