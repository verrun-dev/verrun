"""Architecture invariants: domain packages, zero regressions on cycles, layering, and policy boundaries."""
import ast
import importlib
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from verrun import rules, validate_prompt_guide

SRC_VERRUN = ROOT / "src" / "verrun"
DOMAIN_PACKAGES = (
    "verrun.kernel",
    "verrun.spi",
    "verrun.policy",
    "verrun.verification",
    "verrun.technologies",
    "verrun.provider_adapters",
    "verrun.engine",
    "verrun.cli_commands",
)
EXTRA_PACKAGES = (
    "verrun.evidence",
    "verrun.workflow_steps",
    "verrun.task_views",
)
ACYCLIC_CORE_MODULES = {
    "verrun.core",
    "verrun.providers",
    "verrun.build_profiles",
    "verrun.build_execution",
    "verrun.commit",
    "verrun.delivery",
    "verrun.rules",
    "verrun.source_requirements",
    "verrun.metrics",
}
ACYCLIC_CORE_PREFIXES = (
    "verrun.kernel",
    "verrun.spi",
    "verrun.policy",
    "verrun.verification",
    "verrun.evidence",
    "verrun.technologies",
    "verrun.provider_adapters",
    "verrun.engine",
)


def _module_map():
    mods = {}
    for path in sorted(SRC_VERRUN.rglob("*.py")):
        rel = path.relative_to(SRC_VERRUN.parent).with_suffix("")
        parts = list(rel.parts)
        if parts[-1] == "__init__":
            parts = parts[:-1]
        mods[".".join(parts)] = path
    return mods


def _import_edges(mods, *, include_local):
    edges = {mod: set() for mod in mods}
    for mod, path in mods.items():
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        is_pkg = path.name == "__init__.py"
        pkg_parts = mod.split(".") if is_pkg else mod.split(".")[:-1]
        nodes = ast.walk(tree) if include_local else tree.body
        for node in nodes:
            targets = []
            if isinstance(node, ast.Import):
                targets = [alias.name for alias in node.names if alias.name.startswith("verrun")]
            elif isinstance(node, ast.ImportFrom):
                if node.level > 0:
                    up = node.level - 1
                    prefix = pkg_parts[:-up] if up > 0 else pkg_parts
                    base = ".".join(prefix + ([node.module] if node.module else []))
                elif node.module and node.module.startswith("verrun"):
                    base = node.module
                else:
                    continue
                if base.startswith("verrun"):
                    if base in mods:
                        targets.append(base)
                    targets.extend(f"{base}.{alias.name}" for alias in node.names if f"{base}.{alias.name}" in mods)
            for target in targets:
                current = target
                while current and current not in mods and "." in current:
                    current = current.rsplit(".", 1)[0]
                if current in mods and current != mod:
                    edges[mod].add(current)
    return edges


def _sccs(edges):
    index = 0
    stack = []
    on_stack = set()
    indices = {}
    lowlink = {}
    found = []

    def strongconnect(node):
        nonlocal index
        indices[node] = index
        lowlink[node] = index
        index += 1
        stack.append(node)
        on_stack.add(node)
        for neighbor in sorted(edges[node]):
            if neighbor not in indices:
                strongconnect(neighbor)
                lowlink[node] = min(lowlink[node], lowlink[neighbor])
            elif neighbor in on_stack:
                lowlink[node] = min(lowlink[node], indices[neighbor])
        if lowlink[node] == indices[node]:
            component = []
            while True:
                item = stack.pop()
                on_stack.remove(item)
                component.append(item)
                if item == node:
                    break
            if len(component) > 1:
                found.append(sorted(component))

    for node in sorted(edges):
        if node not in indices:
            strongconnect(node)
    return found


class ArchitectureInvariantsTest(unittest.TestCase):
    def test_domain_packages_exist_and_are_importable(self):
        for name in (*DOMAIN_PACKAGES, *EXTRA_PACKAGES):
            with self.subTest(package=name):
                module = importlib.import_module(name)
                self.assertTrue(hasattr(module, "__path__"), f"{name} must be a package")

    def test_no_top_level_import_cycles_anywhere(self):
        mods = _module_map()
        cycles = _sccs(_import_edges(mods, include_local=False))
        self.assertEqual(cycles, [], f"Top-level import cycles found: {cycles}")

    def test_core_and_domain_packages_have_no_cycles_including_local_imports(self):
        mods = _module_map()
        edges = _import_edges(mods, include_local=True)
        cycles = _sccs(edges)
        def protected(name):
            return (name in ACYCLIC_CORE_MODULES
                    or any(name == p or name.startswith(p + ".") for p in ACYCLIC_CORE_PREFIXES))
        bad = [comp for comp in cycles if any(protected(name) for name in comp)]
        self.assertEqual(bad, [], f"Protected domain modules remain in import cycles: {bad}")

    def test_kernel_imports_nothing_outside_kernel(self):
        mods = _module_map()
        edges = _import_edges(mods, include_local=True)
        kernel_mods = [m for m in mods if m == "verrun.kernel" or m.startswith("verrun.kernel.")]
        self.assertTrue(kernel_mods)
        for mod in kernel_mods:
            outside = sorted(dep for dep in edges[mod]
                             if dep != "verrun.kernel" and not dep.startswith("verrun.kernel."))
            with self.subTest(module=mod):
                self.assertEqual(outside, [], f"{mod} must not import outside verrun.kernel")

    def test_spi_imports_only_kernel_and_evidence_types(self):
        mods = _module_map()
        edges = _import_edges(mods, include_local=True)
        spi_mods = [m for m in mods if m == "verrun.spi" or m.startswith("verrun.spi.")]
        self.assertTrue(spi_mods)
        for mod in spi_mods:
            bad = sorted(dep for dep in edges[mod]
                         if not (dep == "verrun.spi" or dep.startswith("verrun.spi.")
                                 or dep == "verrun.kernel" or dep.startswith("verrun.kernel.")
                                 or dep == "verrun.evidence.types"))
            with self.subTest(module=mod):
                self.assertEqual(bad, [], f"{mod} imported forbidden dependencies: {bad}")

    def test_policy_hash_boundary_matches_layered_architecture(self):
        guarded = rules.guarded_sources()
        for rel in (
            "kernel/__init__.py",
            "kernel/errors.py",
            "kernel/hashing.py",
            "kernel/fs.py",
            "kernel/git.py",
            "kernel/config_primitives.py",
            "policy/candidate.py",
            "verification/isolated_profiles.py",
            "evidence/types.py",
        ):
            with self.subTest(guarded=rel):
                self.assertIn(rel, guarded)
        for rel in list(guarded):
            with self.subTest(unguarded_check=rel):
                self.assertFalse(rel.startswith("engine/"), f"{rel} must stay outside policy_hash")
                self.assertFalse(rel.startswith("cli_commands/"), f"{rel} must stay outside policy_hash")

    def test_validate_prompt_guide_rejects_python_below_311(self):
        message = validate_prompt_guide.check_python_version((3, 9, 6))
        self.assertIsNotNone(message)
        self.assertIn("Python 3.11+", message)
        self.assertIn("3.9.6", message)
        self.assertIsNone(validate_prompt_guide.check_python_version((3, 11, 0)))
        with patch.object(validate_prompt_guide, "check_python_version", return_value="too old"):
            self.assertEqual(validate_prompt_guide.main([]), 1)


if __name__ == "__main__":
    unittest.main()
