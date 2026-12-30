"""A moved test keeps the test helpers it used. With a changed helper the same test can stop checking anything."""
from functools import cache
from pathlib import PurePosixPath

from ..core import enumerate_source, safe_path
from ..kernel import Blocked
from ..kernel.config_primitives import module_for
from ..technologies._jvm_names import SOURCES, parse, used
from ..technologies._jvm_test_rules import first_difference, only_lacks_lines

SHOWN = 10
COPY = ("Copy a helper file whole and unchanged; only its package name may differ. If that does not compile in the "
        "new module, change the original first, in a separate commit before the move: add the imports it needs, or "
        "give the part the moved tests use a file of its own")
TAKEN = ("The new module already has other code under that name. Give one of the two another name, or make the files "
         "the same, in a separate commit before the move, or leave the tests where they are")
REMOVE = "Remove or rename the new declaration, so that the moved tests still use the same code"


def listed(found, separator="; "):
    more = [f"{len(found) - SHOWN} more"] if len(found) > SHOWN else []
    return separator.join([*found[:SHOWN], *more])


def check_helpers(root, cfg, moved, edits, *, planned=False):
    """Follow the names the moved tests use, and the names their helpers use, from before to after the move.

    moved: each original test file with its new file. A name that came from test code must come from an unchanged copy
    of that file, and new test code must not take over a name that came from elsewhere. Returns the copies that only
    moved tests use, new or there already. Such a copy is part of the move: it has nothing new to prove on the original
    code, and it may need production code that moves with it.

    planned: nothing is delivered yet, and edits has only the moved tests. Then a name counts only when no other file
    can take it, and a file only when new lines alone cannot make it right."""
    try:
        return _follow(root, cfg, moved, edits, planned)
    finally:
        parse.cache_clear()


def _follow(root, cfg, moved, edits, planned):
    def module(path):
        return module_for(cfg["quality"], path)

    @cache
    def is_test(path):
        return path.endswith(SOURCES) and cfg["file_rules"].category(path) == "test"

    @cache
    def original(path):
        return safe_path(root, path).read_bytes().decode(errors="replace")

    @cache
    def before(where):
        """The test code of a module before the move."""
        return {path: original(path) for path in existing if is_test(path) and module(path) == where}

    @cache
    def after(where):
        """The test code of a module after the move, and all new code: a helper can end up in another module."""
        written = {path: text for path, text in edits.items() if path.endswith(SOURCES)}
        return {path: text for path, text in {**before(where), **written}.items() if text}

    def elsewhere(name, origin, path):
        """The test code of a third module that a moved test used. That file then has the name of its copy."""
        namesakes = {other: original(other) for other in existing
                     if PurePosixPath(other).name == PurePosixPath(path).name
                     and not (is_test(other) and module(other) == module(path))}
        found = used(origin, {**namesakes, origin: original(origin)}, module).get(name, [])
        return found if all(map(is_test, found)) else []

    def settled(name, target, path):
        """Whether the name means this file whatever is written later: two types with one full name do not compile in
        one source folder. Kotlin functions can share a name, and a wildcard import gives way to the own package."""
        user, other = (parse(file, after(module(target))[file]) for file in (target, path))
        folders = {str(PurePosixPath(file).parent).removesuffix(source.package.replace(".", "/"))
                   for file, source in ((target, user), (path, other))}
        return (other.offers[name.rpartition(".")[2]].is_type and len(folders) == 1
                and ("." in name or user.package == other.package))

    existing = {path for path in enumerate_source(root, cfg)[0]
                if path.endswith(SOURCES) and safe_path(root, path).is_file()}
    # A moved test that another one uses is compared method by method with its own original.
    destinations = {target for _, target in moved}
    copies, problems, seen, todo = set(), {}, set(), sorted(moved)
    while todo:
        origin, target = pair = todo.pop()
        if pair in seen:
            continue
        seen.add(pair)
        user = PurePosixPath(target).name
        earlier, visible = used(origin, before(module(origin)), module), after(module(target))
        for name, paths in used(target, visible, module).items():
            plain = name.rpartition(".")[2]
            if plain not in parse(origin, original(origin)).words:
                continue  # Another test class that moves into the same file brought this name, and answers for it.
            sources = {path: earlier.get(name) or elsewhere(name, origin, path) for path in paths
                       if path not in destinations and (not planned or settled(name, target, path))}
            same = {path: other for path, others in sources.items() for other in others
                    if not first_difference(original(other), visible[path])}
            todo += [(other, path) for path, other in same.items()]
            copies |= {path for path in same if not (path in existing and path in edits)}
            for path, others in sources.items():
                if path in same:
                    continue
                if planned and any(only_lacks_lines(original(other), visible[path]) for other in others):
                    continue
                if others and not same:
                    line = first_difference(original(others[0]), visible[path])
                    text = f"{path}: line {line} differs from {others[0]}, where {user} got {name} before the move"
                    advice = COPY
                elif is_test(path) and name not in parse(target, visible[target]).members and (
                        path in edits or parse(path, visible[path]).offers[plain].is_type):
                    text = f"{path} declares {name}, which {user} got from other code before the move"
                    advice = REMOVE
                else:
                    continue
                if path in existing and plain in parse(path, original(path)).offers and all(
                        first_difference(original(other), original(path)) for other in others):
                    advice = TAKEN
                problems.setdefault(path, (text, advice))
    if problems:
        # Name every file, so that one correction can mend them all. Paths and lines only, never source text.
        found, advice = zip(*(problems[path] for path in sorted(problems)))
        raise Blocked(". ".join(["Moved tests must keep the test helpers they used", listed(found),
                                 *dict.fromkeys(advice)]))

    # What a new test uses as well must pass on the original code together with that test.
    others = [path for path in edits if is_test(path) and edits[path] and path not in destinations | copies]
    while others:
        path = others.pop()
        shared = copies.intersection(*[set().union(*used(path, after(module(path)), module).values())])
        copies -= shared
        others += shared
    return copies
