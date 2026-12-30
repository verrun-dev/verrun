"""Recognize Python test owners and collection rules without executing project code."""
import ast
from pathlib import PurePosixPath


MAX_IMPORT_DEPTH = 8
UNITTEST_BASES = {"TestCase", "IsolatedAsyncioTestCase"}


def direct_cases(text):
    """Recognize module-level unittest.TestCase subclasses without importing project code."""
    try:
        tree = ast.parse(text)
    except (SyntaxError, ValueError, RecursionError, MemoryError):
        return {}
    modules, bases, cases = set(), set(), {}
    for node in tree.body:
        if isinstance(node, ast.Import):
            modules.update(item.asname or item.name for item in node.names if item.name == "unittest")
        elif isinstance(node, ast.ImportFrom) and not node.level and node.module == "unittest":
            bases.update(item.asname or item.name for item in node.names if item.name in UNITTEST_BASES)
        elif isinstance(node, ast.ClassDef) and any(
                (isinstance(base, ast.Name) and base.id in bases)
                or (isinstance(base, ast.Attribute) and base.attr in UNITTEST_BASES
                    and isinstance(base.value, ast.Name) and base.value.id in modules)
                for base in node.bases):
            cases[node.name] = [item for item in node.body if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef))
                                and item.name.startswith("test")]
    return cases


def _resolve_import_paths(current_path, module, level):
    """Candidate repository-relative .py paths for a Python ImportFrom without importing code."""
    parts = PurePosixPath(current_path).parts
    base_parts = ()
    if level:
        if level > len(parts):
            return ()
        base_parts = parts[:-level]
        target_parts = (*base_parts, *(module.split(".") if module else ()))
        candidates = []
        if target_parts:
            candidates.append("/".join(target_parts) + ".py")
            candidates.append("/".join((*target_parts, "__init__.py")))
        return tuple(candidates)
    if not module:
        return ()
    mod_parts = tuple(module.split("."))
    prefixes = [(), ("src",), ("tests",)]
    if len(parts) > 1:
        prefixes.append(parts[:-1])
    seen, out = set(), []
    for prefix in prefixes:
        for rel in ("/".join((*prefix, *mod_parts)) + ".py", "/".join((*prefix, *mod_parts, "__init__.py"))):
            if rel not in seen:
                seen.add(rel)
                out.append(rel)
    return tuple(out)


def _testcase_classes(path, text, read_source, *, _seen=None, _depth=0):
    """Collect module-level direct and indirect unittest.TestCase subclasses without executing project code."""
    if _depth > MAX_IMPORT_DEPTH or not isinstance(text, str):
        return {}
    seen = set() if _seen is None else _seen
    if path in seen:
        return {}
    seen.add(path)
    try:
        tree = ast.parse(text)
    except (SyntaxError, ValueError, RecursionError, MemoryError):
        return {}

    unittest_modules = set()
    direct_bases = set()
    imported_bases = {}  # local_name -> (module_path_candidates, remote_name)
    modules = {}
    class_nodes = {}

    for node in tree.body:
        if isinstance(node, ast.Import):
            for item in node.names:
                if item.name == "unittest":
                    unittest_modules.add(item.asname or item.name)
                else:
                    modules[item.asname or item.name] = (item.name, 0)
        elif isinstance(node, ast.ImportFrom):
            if not node.level and node.module == "unittest":
                for item in node.names:
                    if item.name in UNITTEST_BASES:
                        direct_bases.add(item.asname or item.name)
            else:
                paths = _resolve_import_paths(path, node.module, node.level)
                if paths:
                    for item in node.names:
                        if item.name != "*":
                            imported_bases[item.asname or item.name] = (paths, item.name)
                            module = ".".join(filter(None, (node.module, item.name)))
                            modules[item.asname or item.name] = (module, node.level)
        elif isinstance(node, ast.ClassDef):
            class_nodes[node.name] = node

    known = set()
    memo = {}

    def is_unittest_base(expr):
        if isinstance(expr, ast.Name):
            if expr.id in direct_bases or expr.id in known:
                return True
            if expr.id in class_nodes:
                return resolves_to_testcase(expr.id)
            if expr.id in imported_bases:
                return resolves_imported(expr.id)
        elif isinstance(expr, ast.Attribute):
            module = ast.unparse(expr.value)
            if expr.attr in UNITTEST_BASES and module in unittest_modules:
                return True
            if module in modules:
                name = module + "." + expr.attr
                imported_bases[name] = (_resolve_import_paths(path, *modules[module]), expr.attr)
                return resolves_imported(name)
        return False

    def resolves_imported(local_name):
        if local_name in memo:
            return memo[local_name]
        memo[local_name] = False
        paths, remote_name = imported_bases[local_name]
        for candidate_path in paths:
            src = read_source(candidate_path)
            if src is None:
                continue
            remote_cases = _testcase_classes(
                candidate_path, src, read_source, _seen=set(seen), _depth=_depth + 1)
            if remote_name in remote_cases:
                memo[local_name] = True
                return True
        return False

    def resolves_to_testcase(name):
        if name in known:
            return True
        if name in memo:
            return memo[name]
        memo[name] = False
        node = class_nodes.get(name)
        if node is None:
            return False
        if any(is_unittest_base(base) for base in node.bases):
            known.add(name)
            memo[name] = True
            return True
        return False

    cases = {}
    for name, node in class_nodes.items():
        if resolves_to_testcase(name):
            cases[name] = [item for item in node.body if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef))
                           and item.name.startswith("test")]
    return cases


def _fixtures(tree):
    """Identify pytest fixture declarations by their import, without loading the project."""
    modules = {item.asname or item.name for node in tree.body if isinstance(node, ast.Import)
               for item in node.names if item.name == "pytest"}
    aliases = {item.asname or item.name for node in tree.body if isinstance(node, ast.ImportFrom)
               and not node.level and node.module == "pytest" for item in node.names if item.name == "fixture"}

    def is_fixture(node):
        if isinstance(node, ast.Call):
            node = node.func
        return ((isinstance(node, ast.Name) and node.id in aliases)
                or (isinstance(node, ast.Attribute) and node.attr == "fixture"
                    and isinstance(node.value, ast.Name) and node.value.id in modules))

    scopes = [("", tree)] + [(node.name, node) for node in tree.body if isinstance(node, ast.ClassDef)]
    return {(owner, fn.name) for owner, scope in scopes for fn in scope.body
            if isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)) and any(map(is_fixture, fn.decorator_list))}


def _attributes(path, text, read_source, done, depth=0):
    """{class: {name: the (file, class) whose method it is, or None for any other value}} for the module-level classes
    of a file, with what they inherit from files that can be read. done holds the files read so far."""
    if depth > MAX_IMPORT_DEPTH:
        return {}
    if path in done:
        return done[path]
    attributes = done[path] = {}  # already there for a file that imports itself through another one
    try:
        tree = ast.parse(text)
    except (SyntaxError, ValueError, RecursionError, MemoryError):
        return attributes
    fixtures, classes, modules = _fixtures(tree), {}, {}

    def inherited(base):
        if isinstance(base, ast.Name):
            if base.id in attributes:
                return attributes[base.id]
            files, name = classes.get(base.id, ((), ""))
        elif isinstance(base, ast.Attribute):
            files, name = modules.get(ast.unparse(base.value), ()), base.attr
        else:
            return {}
        for file in files:
            source = read_source(file)
            if source is not None:
                return _attributes(file, source, read_source, done, depth + 1).get(name, {})
        return {}

    for node in tree.body:
        if isinstance(node, ast.Import):
            modules.update((item.asname or item.name, _resolve_import_paths(path, item.name, 0)) for item in node.names)
        elif isinstance(node, ast.ImportFrom):
            for item in node.names:
                module = ".".join(filter(None, (node.module, item.name)))
                classes[item.asname or item.name] = _resolve_import_paths(path, node.module, node.level), item.name
                modules[item.asname or item.name] = _resolve_import_paths(path, module, node.level)
        elif isinstance(node, ast.ClassDef):
            found = {}
            for base in reversed(node.bases):  # the leftmost base decides
                found.update(inherited(base))
            for item in node.body:
                if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    found[item.name] = None if (node.name, item.name) in fixtures else (path, node.name)
                else:  # test_tax = None takes an inherited test away
                    found.update((part.id, None) for part in ast.walk(item)
                                 if isinstance(part, ast.Name) and isinstance(part.ctx, ast.Store))
            attributes[node.name] = found
    return attributes


def _heirs(path, text, read_source):
    """{((file, class), method): the classes of this file that inherit the method from it}."""
    heirs = {}
    for heir, found in _attributes(path, text, read_source, {}).items():
        for name, owner in found.items():
            if owner not in (None, (path, heir)):
                heirs.setdefault((owner, name), []).append(heir)
    return heirs


def collected_methods(path, text, declarations, read_source, known, native, new_file):
    """Use actual test owners first, then the discovery conventions of unittest and pytest."""
    cases = _testcase_classes(path, text, read_source)
    try:
        tree = ast.parse(text)
    except (SyntaxError, ValueError, RecursionError, MemoryError):
        return []  # such a file declares nothing either
    fixtures = _fixtures(tree)
    removed = {target.id for node in tree.body if isinstance(node, ast.Delete)
               for target in node.targets if isinstance(target, ast.Name)}
    filename = PurePosixPath(path).name
    test_file = filename.startswith("test") or filename.endswith("_test.py")
    new_module = new_file and test_file
    # In an existing file an inherited test may be an old one that moved to the mixin, and not a new test.
    heirs = _heirs(path, text, read_source) if new_module else {}
    reported = any(known(item) for owner, name in declarations
                   for item in (owner, *heirs.get(((path, owner), name), ())))
    # A new test module with only unrecognised classes may be missing its TestCase base.
    # Do not let a different file supply the only proof that anything was collected.
    unreported = native and new_module and not cases and not reported

    def missing(owner, name):
        # A runner reports an inherited test under each class that inherits it. A class in the reports has run,
        # and may have dropped a test when it was made, so only a class that is missing there must show one.
        return [(heir, name) for heir in heirs.get((owner, name), ()) if heir not in removed and not known(heir)
                and (heir in cases or (not native and heir.startswith("Test")))]

    # A test that a new module inherits from another file is new here, also when that file is not.
    required, inherited = [], [test for owner, name in heirs if owner[0] != path and name.startswith("test")
                               for test in missing(owner, name)]
    for owner, name in declarations:
        if owner in cases and owner in removed:
            # A deleted TestCase base is discovered through its surviving concrete subclasses.
            children = [node.name for node in tree.body
                        if isinstance(node, ast.ClassDef) and node.name in cases and node.name not in removed
                        and any(isinstance(base, ast.Name) and base.id == owner for base in node.bases)]
            required += [(child, name) for child in children or [owner]]
        elif owner in cases:
            required.append((owner, name))
        elif (owner, name) in fixtures or filename == "conftest.py":
            continue
        elif known(owner):
            required.append((owner, name))
        elif owner:
            if unreported or (owner.startswith("Test") and not (native and cases)):
                required.append((owner, name))
            else:
                inherited += missing((path, owner), name)
        elif not native or (not cases and test_file):
            required.append((owner, name))
    if native:
        return required + inherited
    # Other reports may leave out the class, and then equal names cannot be told apart. One result is enough to show
    # that the file ran. The last heir is not an abstract base of the others.
    return required or inherited[-1:]
