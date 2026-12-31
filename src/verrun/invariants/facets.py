"""The engine files an approval is bound to, found through imports and told apart by what they protect.

Every file sources() finds is bound: the facets security and evidence together are exactly those files, and a
file no list below names counts as security. The facet prompts is the wording of the model prompts. It binds
no approval: which prompts were in force is recorded with each approval and shown in the receipt.
"""
import ast
from functools import lru_cache
from pathlib import Path
import re
import warnings

from ..kernel import json_sha, require, sha

ENGINE = Path(__file__).resolve().parents[1]

REPORTER = "unittest_junit.py"  # writes the test reports of a project that asks for it

# Controller modules whose behavior an approval depends on: configuration and state rules, provider
# sandboxing, the build gates, scope validation, and this file.
GUARDED = ("core.py", "providers.py", "quality.py", "intake.py", "rules.py", "classification.py",
           "reverify.py", "checkpoints.py", "scope_requests.py", "review_tracking.py",
           "green_requirements.py", "feature_evidence.py", "migration_evidence.py", "baseline_cache.py",
           REPORTER)

# What reads, runs and compares the build evidence. A name ending in / is a whole package.
EVIDENCE = ("evidence/", "verification/", "quality.py", "reverify.py", "checkpoints.py", "baseline_cache.py",
            "build_execution.py", "build_profiles.py", "class_evidence.py", "dependency_cache.py",
            "feature_evidence.py", "green_approval.py", "green_preflight.py", "green_requirements.py",
            "migration_evidence.py", "module_red.py", "test_selectors.py", REPORTER,
            "verification_coverage.py")
# The files that decide writes, access, approvals and the call budget. The rest of the security facet are
# readers and helpers these files import. This list is measured, not a boundary: nothing is unbound by it.
CORE = ("invariants/", "kernel/", "policy/", "provider_adapters/", "call_budget.py", "classification.py",
        "core.py", "intake.py", "provider_contract.py", "providers.py", "review_tracking.py", "rules.py",
        "scope_requests.py")

# How a line looks on the terminal. The walk follows their imports, so engine code they start to use is bound,
# but their own text is not hashed. tests/test_guarded_closure_ceiling.py holds them to deciding nothing.
PRESENTATION = ("cli.py", "progress.py", "terminal_blocks.py")


@lru_cache(maxsize=128)
def internal_imports(source, parts):
    """Cache syntax analysis only, keyed by the exact source bytes and package."""
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        tree = ast.parse(source)
    modules = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for item in node.names:
                module = item.name.split(".")
                if module[0] == "verrun":
                    modules.append(tuple(module[1:]))
        elif isinstance(node, ast.ImportFrom):
            if node.level:
                if node.level > len(parts) + 1:
                    continue
                base = list(parts[:len(parts) - node.level + 1])
                module = base + (node.module.split(".") if node.module else [])
            elif node.module == "verrun" or (node.module or "").startswith("verrun."):
                module = node.module.split(".")[1:]
            else:
                continue
            modules.append(tuple(module))
            modules.extend(tuple(module + item.name.split(".")) for item in node.names if item.name != "*")
    return tuple(modules)


# Only the inert package header may vary by release. Any extra statement, import,
# alternate spelling or non-release value falls back to hashing every byte.
_RELEASE_HEADER = re.compile(rb'("""[^"]*"""\n\n__version__ = ")[0-9]+\.[0-9]+\.[0-9]+(?:b[0-9]+)?("\n)')


def _bound_source(name, source):
    if name == "__init__.py" and (header := _RELEASE_HEADER.fullmatch(source)):
        return header[1] + b"<release>" + header[2]
    return source


def sources(directory=None, roots=GUARDED):
    """Hash enforcement roots and their internal import closure without importing a module."""
    directory = (directory or ENGINE).resolve()
    pending = set(roots) | {"__init__.py"}
    digests, walked = {}, set()
    # Resolve a shared import prefix once in this walk only. Every new check rereads the files.
    visited = set()

    def add_module(parts):
        for end in range(1, len(parts) + 1):
            prefix = parts[:end]
            if prefix in visited:
                continue
            visited.add(prefix)
            module = directory.joinpath(*prefix)
            for path in (module / "__init__.py", module.with_suffix(".py")):
                if path.is_file():
                    pending.add(path.relative_to(directory).as_posix())

    while pending:
        name = pending.pop()
        if name in walked:
            continue
        walked.add(name)
        path = directory / name
        require(path.is_file() and path.resolve() == path, f"Guarded controller source is missing or linked: {name}")
        source = path.read_bytes()
        if name not in PRESENTATION:
            digests[name] = sha(_bound_source(name, source))
        for module in internal_imports(source, Path(name).parts[:-1]):
            add_module(module)
    return dict(sorted(digests.items()))


def _named(name, entries):
    return any(name.startswith(entry) if entry.endswith("/") else name == entry for entry in entries)


def groups(found):
    """The bound files in three groups without overlap: core, evidence and support."""
    result = {"core": [], "evidence": [], "support": []}
    for name in sorted(found):
        result["evidence" if _named(name, EVIDENCE) else "core" if _named(name, CORE) else "support"].append(name)
    return result


def facets(directory=None):
    """One hash per facet: security (core and support), evidence and prompts."""
    directory = (directory or ENGINE).resolve()
    found = sources(directory)
    evidence = set(groups(found)["evidence"])
    return {"security": json_sha({name: value for name, value in found.items() if name not in evidence}),
            "evidence": json_sha({name: value for name, value in found.items() if name in evidence}),
            "prompts": json_sha({path.name: sha(path.read_bytes())
                                 for path in sorted((directory / "prompts").glob("*.txt"))})}


def in_force(directory=None):
    """What an approval records about the engine besides its binding: eight characters for each facet."""
    return {name: value[:8] for name, value in facets(directory).items()}


def engine_id(directory=None):
    """Eight characters that name the security facet of this engine, for people to compare."""
    return facets(directory)["security"][:8]
