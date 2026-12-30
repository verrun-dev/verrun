"""The seam between the guarded rules and the unguarded workflow: a frozen list of names, and no override that skips a rule."""
import ast
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
SRC = ROOT / "src" / "verrun"

from verrun import rules

# Methods that guarded code asks the unguarded workflow for. A name may leave this list. A new one needs a reason here.
ASKED = {
    "call_budget.py": {"call", "calls_made", "implementation_role", "keep_limit", "keep_round", "model_for", "note_intervention", "planned_calls", "review_roles", "say_findings", "spend"},
    "delivery.py": {"read_artifact"},
    "green_approval.py": {"checked_quality_records", "gate_line", "integration_coverage", "migration_gate"},
    "reverify.py": {"diff_text", "quality_summary", "read_artifact", "red_route"},
    "rules.py": {"artifact", "current_reviews", "diff_text", "finish_refinement", "model_for", "new_test", "read_agents", "read_artifact", "review_roles", "write_context"},
    "scope_requests.py": {"configure_scope", "red_route", "required_test_classes", "write_context"},
    "scope_to_plan.py": {"artifact", "calls_made", "configure_scope", "note_intervention", "shown"},
}


def methods(tree):
    return {c.name: {m.name: m for m in c.body if isinstance(m, ast.FunctionDef)} for c in tree.body if isinstance(c, ast.ClassDef)}


def calls_super(method):
    """Look for a call to the overridden method, not an unrelated call on super()."""
    for node in ast.walk(method):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == method.name:
            base = node.func.value
            if isinstance(base, ast.Call) and isinstance(base.func, ast.Name) and base.func.id == "super":
                return True
    return False


def asked_of(tree):
    """Names read as flow.x or self.flow.x, and as self.x inside Rules."""
    names = set()
    for node in tree.body:
        inside = isinstance(node, ast.ClassDef) and node.name == "Rules"
        for n in ast.walk(node):
            if isinstance(n, ast.Attribute):
                v = n.value
                direct = isinstance(v, ast.Name) and (v.id == "flow" or inside and v.id == "self")
                if direct or (isinstance(v, ast.Attribute) and v.attr == "flow"):
                    names.add(n.attr)
    return names


def boundary(src=SRC, guarded=None):
    """(what guarded files ask of methods only unguarded classes define, overrides of a guarded rule that skip super)"""
    guarded = {n for n in (guarded or rules.guarded_sources()) if n.endswith(".py")}
    trees = {str(p.relative_to(src)): ast.parse(p.read_text(encoding="utf-8")) for p in src.rglob("*.py")}
    family = [n for n in trees if "/" not in n and n.startswith("workflow") and n not in guarded]
    outside = {m for n in family for found in methods(trees[n]).values() for m in found}
    own = methods(trees["rules.py"])["Rules"]
    asked = {n: sorted((asked_of(trees[n]) & outside) - set(own)) for n in sorted(guarded & set(trees))}
    skipped = sorted(f"{n}:{c}.{m}" for n in family for c, found in methods(trees[n]).items() for m, body in found.items()
                     if m in own and not m.startswith("__") and not calls_super(body))
    return {n: a for n, a in asked.items() if a}, skipped


class ModuleBoundariesTest(unittest.TestCase):
    def test_guarded_code_asks_the_unguarded_workflow_for_no_new_method(self):
        asked, _ = boundary()
        self.assertEqual({n: sorted(set(a) - ASKED.get(n, set())) for n, a in asked.items() if set(a) - ASKED.get(n, set())}, {})

    def test_calling_an_unrelated_super_method_cannot_replace_the_guarded_one(self):
        source = "def approve(self): return super().prepare()"
        self.assertFalse(calls_super(ast.parse(source).body[0]))

    def test_an_unguarded_override_of_a_guarded_rule_calls_it(self):
        self.assertEqual(boundary()[1], [])


if __name__ == "__main__":
    unittest.main()
