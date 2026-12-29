"""Conservative import and same-package edges among already existing Java and Kotlin writers."""
import re

from verrun.technologies._jvm_methods import NON_CODE


class AmbiguousImport(ValueError):
    """More than one source declares the same imported type."""


_PACKAGE = re.compile(r"^[ \t]*package[ \t]+([\w.]+)[ \t]*;?[ \t]*$", re.M)
_IMPORT = re.compile(r"^[ \t]*import[ \t]+([\w.]+)(?:[ \t]+as[ \t]+\w+)?[ \t]*;?[ \t]*$", re.M)
_WILDCARD = re.compile(r"^[ \t]*import[ \t]+([\w.]+)\.\*[ \t]*;?[ \t]*$", re.M)
_TOKEN = re.compile(r"[{}]|\b(?:(private)\s+)?(?:(?:open|final|abstract|sealed|data|value|enum|inner|public|internal|protected|static|strictfp)\s+)*(?:class|interface|record|object|typealias)\s+(\w+)")
_IDENT = re.compile(r"\b[A-Za-z_]\w*\b")


def imports(sources):
    """Resolve explicit, wildcard, and same-package references to top-level types.

    A missing source contributes no evidence. Cross-package bare mentions without an
    import statement produce no edge.
    """
    declarations, explicit_uses, wildcard_uses, packages, active_idents = {}, {}, {}, {}, {}
    for path, text in sorted(sources.items()):
        if not text or not path.endswith((".java", ".kt")):
            continue
        code = NON_CODE.sub(" ", text.replace("\r\n", "\n"))
        explicit_uses[path] = _IMPORT.findall(code)
        wildcard_uses[path] = _WILDCARD.findall(code)
        body = _WILDCARD.sub(" ", _IMPORT.sub(" ", _PACKAGE.sub(" ", code)))
        active_idents[path] = set(_IDENT.findall(body))
        package = _PACKAGE.search(code)
        if not package:
            continue
        pkg = package[1]
        packages[path] = pkg
        depth = 0
        for token in _TOKEN.finditer(code):
            if token[2] is None:
                depth += 1 if token[0] == "{" else -1
            elif depth == 0 and not token[1]:
                declarations.setdefault(f"{pkg}.{token[2]}", set()).add(path)

    by_package = {}
    for qualified, owners in declarations.items():
        pkg, _, simple = qualified.rpartition(".")
        by_package.setdefault(pkg, {})[simple] = owners

    edges = set()
    for path in sorted(explicit_uses):
        shadowed = set()
        for name in explicit_uses[path]:
            shadowed.add(name.rsplit(".", 1)[-1])
            matches = declarations.get(name, ())
            if len(matches) > 1:
                raise AmbiguousImport("Identify which module provides each imported type")
            edges.update((path, provider) for provider in matches if provider != path)
        idents = active_idents[path]
        for pkg in wildcard_uses[path]:
            for simple, matches in by_package.get(pkg, {}).items():
                if simple in shadowed or simple not in idents:
                    continue
                if len(matches) > 1:
                    raise AmbiguousImport("Identify which module provides each imported type")
                edges.update((path, provider) for provider in matches if provider != path)
        pkg = packages.get(path)
        if pkg:
            for simple, matches in by_package.get(pkg, {}).items():
                if simple in shadowed or simple not in idents:
                    continue
                if len(matches) > 1:
                    raise AmbiguousImport("Identify which module provides each imported type")
                edges.update((path, provider) for provider in matches if provider != path)
    return edges
