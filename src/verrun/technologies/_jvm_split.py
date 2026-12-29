"""Conservative import and same-package edges among already existing Java and Kotlin writers."""
import re

from verrun.technologies._jvm_methods import NON_CODE


class AmbiguousImport(ValueError):
    """More than one source declares the same imported type."""


_PACKAGE = re.compile(r"^[ \t]*package[ \t]+([\w.]+)[ \t]*;?[ \t]*$", re.M)
_IMPORT = re.compile(r"^[ \t]*import[ \t]+([\w.]+)(?:[ \t]+as[ \t]+(\w+))?[ \t]*;?[ \t]*$", re.M)
_WILDCARD = re.compile(r"^[ \t]*import[ \t]+([\w.]+)\.\*[ \t]*;?[ \t]*$", re.M)
_TOKEN = re.compile(r"[{}]|\b(?:(private)\s+)?(?:(?:open|final|abstract|sealed|data|value|enum|inner|public|internal|protected|static|strictfp)\s+)*(?:class|interface|record|object|typealias)\s+(\w+)")
_QUALIFIED = re.compile(r"(?<![.\w])(?<!::)([A-Za-z_]\w*(?:\s*\.\s*[A-Za-z_]\w*)+)")
_MEMBER = re.compile(r"(?:\?\.|\.|::)\s*[A-Za-z_]\w*")
_IDENT = re.compile(r"\b[A-Za-z_]\w*\b")


def imports(sources):
    """Resolve explicit, wildcard, qualified, and same-package references to top-level types.

    A missing source contributes no evidence. Cross-package bare mentions without an
    import statement produce no edge. Member names after `.`, `?.`, or `::` are never
    matched as free identifiers.
    """
    declarations, explicit_uses, wildcard_uses, packages, active_idents, qualified_uses = {}, {}, {}, {}, {}, {}
    for path, text in sorted(sources.items()):
        if not text or not path.endswith((".java", ".kt")):
            continue
        code = NON_CODE.sub(" ", text.replace("\r\n", "\n"))
        explicit_uses[path] = _IMPORT.findall(code)
        wildcard_uses[path] = _WILDCARD.findall(code)
        body = _WILDCARD.sub(" ", _IMPORT.sub(" ", _PACKAGE.sub(" ", code)))
        qualified_uses[path] = [".".join(part.strip() for part in m.split(".")) for m in _QUALIFIED.findall(body)]
        active_idents[path] = set(_IDENT.findall(_MEMBER.sub(" ", body)))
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
    qualified_types = {}
    for qualified, owners in declarations.items():
        node = qualified_types
        for part in qualified.split("."):
            node = node.setdefault(part, {})
        node[None] = owners
        pkg, _, simple = qualified.rpartition(".")
        by_package.setdefault(pkg, {})[simple] = owners

    edges = set()
    for path in sorted(explicit_uses):
        shadowed = set()
        for name, alias in explicit_uses[path]:
            shadowed.add(alias or name.rsplit(".", 1)[-1])
            matches = declarations.get(name, ())
            if len(matches) > 1:
                raise AmbiguousImport("Identify which module provides each imported type")
            edges.update((path, provider) for provider in matches if provider != path)
        pkg = packages.get(path)
        pkg_decls = by_package.get(pkg, {}) if pkg else {}
        wildcards = sorted(set(wildcard_uses[path]))
        for chain in sorted(set(qualified_uses[path])):
            # Stop at the first member outside the package tree. Rebuilding every
            # prefix of a long method chain would take quadratic time.
            head = chain.partition(".")[0]
            node = qualified_types
            for part in chain.split("."):
                if part not in node:
                    break
                node = node[part]
                if not (matches := node.get(None)):
                    continue
                if (head in shadowed or head in pkg_decls
                        or any(head in by_package.get(wpkg, {}) for wpkg in wildcards)):
                    raise AmbiguousImport("Identify which module provides each imported type")
                if len(matches) > 1:
                    raise AmbiguousImport("Identify which module provides each imported type")
                edges.update((path, provider) for provider in matches if provider != path)
        for simple in sorted(active_idents[path] - shadowed):
            if simple in pkg_decls:
                matches = pkg_decls[simple]
                if len(matches) > 1:
                    raise AmbiguousImport("Identify which module provides each imported type")
                edges.update((path, provider) for provider in matches if provider != path)
                continue
            wildcard_matches = {
                provider
                for wpkg in wildcards
                for provider in by_package.get(wpkg, {}).get(simple, ())
            }
            if len(wildcard_matches) > 1:
                raise AmbiguousImport("Identify which module provides each imported type")
            edges.update((path, provider) for provider in wildcard_matches if provider != path)
    return edges
