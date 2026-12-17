"""The engine records which call an answer came from; no model is asked to repeat it.

Everything runs against a synthetic repository with fake providers: no model and no build is started.
"""
from contextlib import redirect_stdout
from io import StringIO
import json

from test_resilience import Fixture, legacy
from verrun.core import Blocked, json_sha
from verrun.providers import BINDING_FIELDS, SCHEMA


class EngineBindingTest(Fixture):
    def setUp(self):
        super().setUp()
        self.change = lambda data: None
        self.started = 0
        original = self.providers.invoke

        def invoke(role, model, prompt, cwd, schema):
            self.started += 1
            self.prompt, self.schema = prompt, json.loads(schema.read_text())
            result = original(role, model, prompt, cwd, schema)
            for field in BINDING_FIELDS:
                result.data.pop(field, None)
            self.change(result.data)
            return result

        with redirect_stdout(StringIO()):
            self.flow = self.base.approved_flow()
        self.providers.invoke = invoke

    def plan(self):
        with redirect_stdout(StringIO()):
            return self.flow.invoke("plan", "planner", context=self.flow.plan_files_context())

    def saved(self):
        return sorted((self.flow.state.directory / "deliverables").glob("*.json"))

    def new(self, before):
        return [path for path in self.saved() if path not in before]

    def test_an_answer_without_the_fields_is_saved_with_those_of_its_call(self):
        before = self.saved()
        self.plan()
        [path] = self.new(before)
        result = json.loads(path.read_text())["result"]
        expected = {**self.flow.binding(), "stage": "plan"}
        self.assertEqual({name: result[name] for name in BINDING_FIELDS}, expected)
        self.assertEqual(set(expected), set(BINDING_FIELDS))

    def test_neither_the_prompt_nor_the_schema_asks_for_the_fields(self):
        self.plan()
        for name in BINDING_FIELDS:
            self.assertNotIn(name, self.schema["properties"])
            self.assertNotIn(f'"{name}"', self.prompt)
        self.assertNotIn(self.flow.data["baseline"]["fingerprint"], self.prompt)
        self.assertEqual(set(SCHEMA["required"]), {"report", "verdict", "changes"})

    def test_an_answer_with_another_value_is_refused_and_not_saved(self):
        for name in BINDING_FIELDS:
            with self.subTest(name):
                before = self.saved()
                self.change = lambda data: data.update({name: "other"})
                with self.assertRaisesRegex(Blocked, "Deliverable fields or task/input hashes differ"):
                    self.plan()
                self.assertEqual(self.new(before), [])

    def test_a_source_changed_while_the_model_worked_makes_the_answer_stale(self):
        target = self.root / legacy.PROD_PATH
        original = target.read_text()
        self.change = lambda data: target.write_text(original + "// edited meanwhile\n")
        with self.assertRaisesRegex(Blocked, "Source changed during execution"):
            self.plan()
        target.write_text(original)
        self.plan()
        self.assertEqual(self.started, 1, "the paid answer is used once its source is back")

    def test_a_saved_answer_is_reused_for_the_same_plan_only(self):
        self.plan()
        self.plan()
        self.assertEqual(self.started, 1, "the same call reads its saved answer")
        self.flow.data["plan"] = self.flow.artifact("another-plan.md", "# Another plan\n")
        self.plan()
        self.assertEqual(self.started, 2, "another plan asks again")

    def test_a_saved_answer_whose_fields_name_another_plan_is_refused(self):
        before = self.saved()
        self.plan()
        [path] = self.new(before)
        saved = json.loads(path.read_text())
        saved["result"]["plan_hash"] = "0" * 64
        saved["digest"] = json_sha(saved["result"])
        path.write_text(json.dumps(saved))
        with self.assertRaisesRegex(Blocked, "identifies stale inputs"):
            self.plan()

    def test_a_saved_answer_that_lacks_a_field_is_refused(self):
        before = self.saved()
        self.plan()
        [path] = self.new(before)
        saved = json.loads(path.read_text())
        del saved["result"]["plan_hash"]
        saved["digest"] = json_sha(saved["result"])
        path.write_text(json.dumps(saved))
        with self.assertRaisesRegex(Blocked, "Missing or invalid agent deliverable"):
            self.plan()


if __name__ == "__main__":
    import unittest
    unittest.main()
