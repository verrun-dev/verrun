"""Exercise persisted suggest analysis through the CLI with fake models and real Python checks."""
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
import json
from pathlib import Path
import sys
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

import test_python_project as python
from test_suggest import suggestion
from test_verrun import FakeProviders
from verrun import main as app
from verrun.core import State, load_config, safe_path, sha
from verrun.intake import load_tasks, register
from verrun.providers import AgentResult, ProcessResult
from verrun.workflow import Workflow


REQUEST = "Fix add so that it adds\n\nReturn the sum of the two arguments. Leave double unchanged."
ANALYSIS = {"risk": "low", "pipeline": "fast", "red_suite": "test_calc"}


class Models(FakeProviders, python.Models):
    def __init__(self):
        FakeProviders.__init__(self)
        python.Models.__init__(self)
        self.item = suggestion(kind="bug", title=REQUEST.splitlines()[0], request=REQUEST,
                               files=[python.PRODUCTION, python.TEST], benefit="Callers get the sum.",
                               verification="A new regression checks that add(2, 2) returns 4.",
                               evidence=[{"file": python.PRODUCTION, "quote": python.BUG.strip(), "commit": ""}],
                               analysis=ANALYSIS.copy())

    def invoke(self, role, model, prompt, cwd, schema):
        if "suggestions" in json.loads(schema.read_text())["properties"]:
            self.calls.append(("suggest", role, cwd))
            return AgentResult(ProcessResult(["fake"], 0, 0.01, "", ""),
                               {"report": "Read add and its tests.", "suggestions": [self.item]},
                               model["model"], {}, "fake-suggest")
        result = python.Models.invoke(self, role, model, prompt, cwd, schema)
        self.calls.append((result.data["stage"], role, cwd))
        return result


class SuggestReuseTest(python.PythonProject):
    automatic = python.AutoBuildConsentTest.automatic

    def setUp(self):
        super().setUp()
        self.models = Models()

    def suggest(self):
        output, progress = StringIO(), StringIO()
        with patch.object(app.Providers, "ready", return_value=None), \
                patch.object(app.Providers, "invoke", side_effect=self.models.invoke), \
                redirect_stdout(output), redirect_stderr(progress):
            code = app.main(["suggest", "bug", "--json", "--subscription-only"], self.root)
        self.assertEqual(code, 0, output.getvalue() + progress.getvalue())
        return json.loads(output.getvalue())

    def test_suggest_to_new_auto_keeps_consent_red_green_and_independent_review(self):
        found = self.suggest()
        item, = found["suggestions"]
        self.assertEqual(item["request"], REQUEST)
        code, output = self.automatic("new", item["kind"], item["request"], "--max-calls", "3")
        self.assertEqual(code, 0, output)
        self.assertEqual([(stage, role) for stage, role, _ in self.models.calls],
                         [("suggest", "refiner"), ("tests", "test_writer"), ("implement", "developer"),
                          ("final-review", "code_reviewer")])
        question, = self.questions
        self.assertIn("generated code", question[0])
        self.assertEqual(question[1], [], "consent comes before the task's model calls")
        state = self.state()
        self.assertEqual(state["stage"], "COMPLETED")
        self.assertEqual(set(state["approvals"]), {"baseline", "final"})
        red, green = state["gates"][0], state["gates"][-1]
        self.assertEqual((red["failures"], green["accepted_red"], green["negative_red"]["accepted"]), (1, 1, 1))
        self.assertEqual(green["negative_red"]["records"][0]["red_tests"], red["red_tests"])
        self.assertEqual(state["refinement"]["implementation_files"], [python.PRODUCTION])
        self.assertEqual(state["refinement"]["test_files"], [python.TEST])
        self.assertIn(REQUEST, (self.root / ".verrun/local/tasks/F001/SPEC.md").read_text())

    def test_automatic_run_still_stops_when_build_consent_is_declined(self):
        self.suggest()
        code, output = self.automatic("new", "bug", REQUEST, answer="n\n")
        self.assertEqual(code, app.STOPPED, output)
        self.assertEqual([stage for stage, _, _ in self.models.calls], ["suggest"])
        self.assertEqual(self.state()["approvals"], {})

    def test_inexact_unverified_or_unsupported_analysis_runs_refine(self):
        for case in ("same title", "substring", "case", "kind", "bad quote", "malformed evidence",
                     "tampered answer", "unverified record", "recheck quote", "invalid JSON", "fingerprint",
                     "commit", "higher risk", "extra files", "invalid selector"):
            with self.subTest(case=case):
                self.setUp()
                request, kind = REQUEST, "bug"
                if case == "same title":
                    request = REQUEST.splitlines()[0] + "\n\nAnother requirement."
                if case == "substring":
                    request += "\nAlso change double."
                if case == "case":
                    request = REQUEST.lower()
                if case == "kind":
                    kind = "improvement"
                if case == "bad quote":
                    self.models.item["evidence"][0]["quote"] = "return a / b"
                if case == "malformed evidence":
                    self.models.item["evidence"] = [None]
                if case == "higher risk":
                    self.models.item["analysis"]["risk"] = "security"
                if case == "extra files":
                    self.models.item["files"].append(".gitignore")
                if case == "invalid selector":
                    self.models.item["analysis"]["red_suite"] = "other_test"
                found = self.suggest()
                run = self.root / found["record"]
                if case in {"tampered answer", "recheck quote", "invalid JSON"}:
                    path = run / "answer.json"
                    saved = json.loads(path.read_text())
                    saved["suggestions"][0]["evidence"][0]["quote"] = "return a / b"
                    path.write_text("{" if case == "invalid JSON" else json.dumps(saved))
                if case in {"unverified record", "recheck quote", "invalid JSON"}:
                    path = run / "result.json"
                    record = json.loads(path.read_text())
                    if case == "unverified record":
                        record.pop("verified_suggestions")
                    else:
                        record["verified_answer_sha256"] = sha((run / "answer.json").read_bytes())
                    path.write_text(json.dumps(record))
                if case == "fingerprint":
                    with (self.root / "README.md").open("a") as readme:
                        readme.write("\nUncommitted source change.\n")
                if case == "commit":
                    self.git("commit", "--allow-empty", "-qm", "A different commit with the same source")
                cfg = load_config(self.root / ".verrun/verrun.toml")
                key, _ = register(self.root, cfg, request, kind, "P1", [])
                load_tasks(self.root, cfg)
                task = cfg["tasks"][key]
                local = safe_path(self.root, cfg["verrun"]["local_directory"])
                with redirect_stdout(StringIO()):
                    Workflow(self.root, cfg, task, State(local / key, task), self.models, None).refine()
                self.assertEqual([stage for stage, _, _ in self.models.calls], ["suggest", "refine"])
