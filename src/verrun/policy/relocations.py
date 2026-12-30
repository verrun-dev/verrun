"""A preserve move transfers existing test methods. Additions get a separate proof."""
from ..core import safe_path
from ..kernel import require
from ..kernel.config_primitives import module_for
from ..technologies._jvm_test_rules import transferred_methods
from .moved_helpers import check_helpers


def check_tests(root, cfg, detail, edits):
    """Match each declared source to its own destinations, even for identical method names.

    Returns the files that belong to the move: the original and new test files and the helpers copied for them."""
    from ..intake import validate_relocations

    def key(loc):
        return loc["module"], loc["owner"], loc["method"]

    paths = validate_relocations(root, cfg, detail)
    originals, transferred = {}, {}
    for path in sorted(paths):
        prior = path in detail["delete_files"]
        require(path in edits and bool(edits[path]) != prior, f"Missing approved test move at {path}")
        text = safe_path(root, path).read_bytes().decode() if prior else edits[path]
        module = module_for(cfg["quality"], path)
        methods = transferred_methods(path, text)
        require(methods, f"Cannot identify all moved test methods in {path}")
        index = originals if prior else transferred
        for (owner, method), declaration in methods.items():
            identity = module, owner, method
            require(identity not in index, f"Ambiguous test move at {path} for {method}")
            index[identity] = path, declaration

    # Several checks can report one method, and each report group then declares its own move. GREEN reconciles
    # every group. In the source it is one method, and all its declared destinations must be intact copies.
    destinations, moved = {}, set()
    for move in detail["test_moves"]:
        destinations.setdefault(key(move["from"]), set()).update(map(key, move["to"]))
    for source, targets in destinations.items():
        origin, declaration = originals.pop(source, (None, None))
        require(declaration, f"Missing original test method for {source}")
        for expected in sorted(targets):
            path, copy = transferred.pop(expected, (None, None))
            require(copy == declaration,
                    f"Moved JVM test must keep its original annotated method and assertions, including the fixture at {expected}")
            moved.add((origin, path))
    require(not originals and not transferred,
            f"Undeclared moved test methods: {sorted(originals.keys() | transferred.keys())}")
    return paths | check_helpers(root, cfg, moved, edits)
