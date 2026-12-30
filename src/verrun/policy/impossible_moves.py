"""Some moves of tests cannot be delivered by any writer. They are refused with the scope, before they cost calls."""
from pathlib import PurePosixPath

from ..core import safe_path
from ..kernel import Blocked
from ..kernel.config_primitives import module_for
from ..technologies._jvm_test_rules import follow_tests, moved_text, transferred_methods
from .moved_helpers import check_helpers, listed

STAY = ("It cannot be proved that such a file keeps its tests. Leave it where it is, or ask the owner to change it in "
        "a separate commit before the move")
KEEP = ("A moved test keeps its method name, its language and the code around it. Only the module, package and class "
        "can change. Each test method in a deleted file needs a test_moves entry and a destination of its own")


def check_request(root, cfg, detail, paths):
    """Refuse the moves that check_tests or the compiler would refuse whatever is delivered.

    paths: the original and new test files.
    The writer has no say in the text of a moved test, so the engine can write it and judge it already. All that
    depends on what a writer can still do is left to check_tests."""
    if not paths:
        return  # Only production files are deleted. The refinement then has no test_moves.
    deleted = paths.intersection(detail["delete_files"])
    texts = {path: safe_path(root, path).read_bytes().decode() for path in sorted(deleted)}
    found = {path: follow_tests(path, text) for path, text in texts.items()}
    files = {(path in deleted, module_for(cfg["quality"], path), PurePosixPath(path).stem): path for path in paths}

    def place(location, *, old):
        owner = location["owner"]
        file = files[old, location["module"], owner.partition("$")[0].rpartition(".")[2]]
        return file, (owner, location["method"])

    # Several checks can report one method. In the source it is one, and it goes to all the places they declare.
    routes = sorted({(*place(move["from"], old=True), *place(to, old=False))
                     for move in detail["test_moves"] for to in move["to"]})
    if problems := mistakes(found, routes):
        shown = ["".join(filter(str.isprintable, text)) for text in problems]
        raise Blocked(". ".join(["These tests cannot move as declared", listed(shown),
                                 *dict.fromkeys(problems.values())]))
    check_helpers(root, cfg, *correct_files(texts, found, routes), planned=True)


def mistakes(found, routes):
    """What is wrong with the moves themselves, all at once, so that one correction can mend it: {problem: advice}."""
    name, problems, arrived, around = ".".join, {}, {}, {}
    for path, (tests, reason) in found.items():
        declared = {test for origin, test, _, _ in routes if origin == path}
        if reason:
            problems[f"{path}: {reason}"] = STAY
            continue
        for text, some in (("no move for", tests.keys() - declared), ("no test method", declared - tests.keys())):
            if some:
                problems[f"{path}: {text} {listed(sorted(map(name, some)), ', ')}"] = KEEP
    for origin, test, target, copy in routes:
        if test[1] != copy[1]:
            problems[f"{name(test)} cannot become {name(copy)}"] = KEEP
        if PurePosixPath(origin).suffix != PurePosixPath(target).suffix:
            problems[f"{origin} cannot become {target}"] = KEEP
        first = arrived.setdefault((target, copy[1]), (origin, test, copy))
        if first != (origin, test, copy):
            problems[f"{first[1][1]} in {first[0]} and {test[1]} in {origin} cannot both become {copy[1]} in "
                     f"{target}"] = KEEP
        if test in found[origin][0]:
            code = found[origin][0][test][1]
            other, expected = around.setdefault(target, (origin, code))
            if code != expected:
                problems[f"{other} and {origin} cannot become one file, {target}: the code around their tests "
                         "differs"] = KEEP
    return problems


def correct_files(texts, found, routes):
    """The moved files as every correct writer delivers them. One that the engine cannot write is left out."""
    moved, edits = set(), dict.fromkeys(texts, "")
    for target in {target for _, _, target, _ in routes}:
        arriving = [(origin, test, copy) for origin, test, path, copy in routes if path == target]
        origin, test, copy = arriving[0]
        tests, here = found[origin][0], {test for path, test, _ in arriving if path == origin}
        text = moved_text(texts[origin], [body for test, (body, _) in tests.items() if test not in here],
                          test[0].partition("$")[0], copy[0].partition("$")[0])
        # The tests of other classes join the first one.
        body, joined = tests[test][0], [found[path][0][test][0] for path, test, _ in arriving if path != origin]
        text = text.replace(body, "\n".join([*joined, body]), 1)
        if transferred_methods(target, text) == {copy: found[path][0][test] for path, test, copy in arriving}:
            edits[target] = text
            moved |= {(path, target) for path, _, _ in arriving}
    return moved, edits
