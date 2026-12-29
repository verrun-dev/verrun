"""A sibling's GREEN test cannot prove a new test module promised by the approved plan."""
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from verrun.core import Blocked
from verrun.evidence.inventory import MethodId
from verrun.feature_evidence import check_python_methods
from verrun.workflow import Workflow


PROMISED = "tests/test_order_flow.py"
SIBLING = "tests/test_units.py"
EMPTY = "import unittest\nclass OrderFlow(unittest.TestCase):\n    def check_flow(self): return True\n"
CASE = "import unittest\nclass Units(unittest.TestCase):\n    def test_units(self): pass\n"


class PythonFlow(Workflow):
    """Exercise the workflow's common fresh/saved proof check with no unrelated gates."""
    def __init__(self, root):
        self.root = root
        self.cfg = {"pipelines": {"standard": {}, "fast": {"plan": False}}, "quality": {}}
        self.pipeline = "standard"
        self.task = {"test_files": [SIBLING, PROMISED], "verification": "green"}
        self.data = {"plan": {"sha256": "a" * 64}, "plan_files": {
            "plan_sha256": "a" * 64, "files": [{"path": PROMISED, "change": "create"}]},
            "baseline": {"manifest": {}}, "edits": {SIBLING: CASE, PROMISED: EMPTY}}

    def green_test_additions(self):
        return self.data["edits"]

    def required_test_classes(self, **kwargs):
        return ()

    def python_proof_inputs(self):
        return self.green_test_additions(), ()

    def new_method_scope(self):
        return None


class PlannedPythonProofTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.flow = PythonFlow(self.root)
        self.methods = {MethodId("", SIBLING, "Units.test_units"): 1}

    def record(self):
        check_python_methods(self.root, self.flow.data["baseline"]["manifest"], self.flow.green_test_additions(),
                             {}, {"unit": self.methods}, evidence=self.root)

    def verify(self):
        self.flow.check_feature_tests([{"passed": True}], self.root)

    def test_missing_discovery_names_the_file_even_when_the_same_report_has_a_passing_sibling(self):
        self.record()
        for _ in range(2):
            with self.assertRaisesRegex(Blocked, r"MISSING_EVIDENCE.*tests/test_order_flow\.py"):
                self.verify()

    def test_dynamic_discovery_in_the_promised_file_is_enough(self):
        self.methods[MethodId("", PROMISED, "OrderFlow.test_generated")] = 1
        self.record()
        self.verify()

    def test_unplanned_support_and_superseded_plans_add_no_obligations(self):
        self.record()
        self.flow.pipeline = "fast"
        self.verify()
        self.flow.pipeline = "standard"
        self.flow.data["plan"]["sha256"] = "b" * 64
        self.verify()
        del self.flow.data["plan_files"]
        self.verify()

    def test_support_path_is_not_a_discovery_module(self):
        support = "tests/fixtures.py"
        self.flow.data["edits"][support] = self.flow.data["edits"].pop(PROMISED)
        self.flow.data["plan_files"]["files"][0]["path"] = support
        self.flow.task["test_files"] = [SIBLING, support]
        self.record()
        self.verify()
