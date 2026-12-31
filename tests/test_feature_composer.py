"""One request becomes checked parts. The answers are fixed values: no model and no provider is started."""
from copy import deepcopy
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from verrun import feature_plan, intake
from verrun.core import Blocked, load_config
from verrun.features import composer

SPEC = """# Sums
Add precise sums and move the client.

| input | sum |
| --- | --- |
| 1, 2 | 3 |

```python
total([1, 2])  # 3
```
"""


def part(title, files, tests, *, needs=(), requirements=("R1",), **other):
    return {"title": title, "requirements": list(requirements), "depends_on": list(needs),
            "implementation_files": list(files), "test_files": list(tests), "deletes": [],
            "problem": "Sums overflow.", "current": "Sums wrap.", "desired": "Sums are exact.",
            "constraints": "The public API stays.", "out_of_scope": "Not applicable", "risk": "normal",
            "criteria": [{"result": "A large sum is exact.", "evidence": tests[0] if tests else "UNITTEST"}], **other}


def answer(*parts, **other):
    return {"requirements": [{"id": "R1", "text": "Exact sums"}], "assumptions": ["Whole numbers only."],
            "scaffold": None, "parts": list(parts), **other}


SMALL = answer(part("Add precise sums", ["src/calc.py"], ["tests/test_calc.py"]))


def large(count=9):
    first = part("Add precise sums", ["src/calc.py", "src/amount.py"], ["tests/test_calc.py"])
    more = [part(f"Move caller {n}", [f"src/client{n}.py"], [f"tests/test_client{n}.py"], needs=[1])
            for n in range(1, count)]
    return answer(first, *more)


class ComposerTest(unittest.TestCase):
    def setUp(self):
        tmp = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.enterContext(patch.dict(os.environ, HOME=str(tmp), XDG_CONFIG_HOME=str(tmp),
                                     GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull))
        self.root = tmp / "project"
        shutil.copytree(Path(__file__).parent / "fixtures/python-project", self.root,
                        ignore=shutil.ignore_patterns("local", "build", "__pycache__"))
        self.commit()
        self.cfg = load_config(self.root / ".verrun/verrun.toml", include_local=False)
        self.asked = []

    def git(self, *args):
        return subprocess.check_output(["git", *args], cwd=self.root, text=True)

    def commit(self):
        if not (self.root / ".git").exists():
            self.git("init", "-qb", "main")
        self.git("add", "-A")
        self.git("-c", "user.name=T", "-c", "user.email=t@example.invalid", "commit", "-qm", "base")

    def compose(self, *answers, request="Add precise sums"):
        waiting = iter(answers)

        def ask(prompt, schema):
            self.asked.append(prompt)
            self.assertIs(schema, composer.SCHEMA)
            return deepcopy(next(waiting))
        return composer.compose(self.root, self.cfg, request, ask=ask)

    def test_a_sentence_and_a_file_with_code_and_tables_both_reach_the_model_whole(self):
        for request in ("Add precise sums", SPEC):
            result = self.compose(SMALL, request=request)
            self.assertIn(request, self.asked[-1])
            self.assertIn("new module with explicitly requested separate milestones", self.asked[-1])
            self.assertEqual((result.kind, result.calls, result.refusals), ("single", 1, ()))

    def test_a_large_request_becomes_a_plan_the_ordinary_check_accepts(self):
        result = self.compose(large())
        self.assertEqual((result.kind, len(result.document["parts"])), ("plan", 9))
        tree = set(self.git("ls-files").splitlines())
        self.assertEqual(feature_plan.plan(result.document, tree), result.planned)
        self.assertEqual(result.document["parts"][0]["carries"], ["src/calc.py", "tests/test_calc.py"])
        self.assertEqual(self.git("status", "--porcelain"), "")

    def test_fifteen_files_are_one_task_and_sixteen_are_a_plan(self):
        fifteen, sixteen = large(7), large(7)
        sixteen["parts"][0]["implementation_files"].append("src/extra.py")
        self.assertEqual(self.compose(fifteen).kind, "single")
        self.assertEqual(self.compose(sixteen).kind, "plan")

    def test_a_later_writer_is_the_source_of_a_carried_file(self):
        value = answer(part("Add sums", ["src/amount.py"], ["tests/test_amount.py"]),
                       part("Round sums", ["src/amount.py"], ["tests/test_amount.py"]),
                       part("Show sums", ["src/amount.py", "src/show.py"], ["tests/test_show.py"], needs=[1]))
        parts = self.compose(value).document["parts"]
        self.assertEqual(parts[1]["requires_source"], ["F001"])
        self.assertEqual((parts[2]["dependencies"], parts[2]["requires_source"]), (["F001", "F002"], ["F002"]))

    def test_every_part_has_a_specification_with_the_sections_a_refinement_needs(self):
        result = self.compose(large())
        self.assertEqual(set(result.specs), {part["id"] for part in result.document["parts"]})
        text = result.specs["F002"]
        self.assertEqual([line[3:] for line in text.splitlines() if line.startswith("## ")], list(intake.HEADINGS))
        self.assertIn("AC1: A large sum is exact. Evidence: `tests/test_client1.py`.", text)
        self.assertTrue(composer.for_task(text, "F002", "F017").startswith("# F017: Move caller 1\n"))
        self.assertEqual(result.details["F002"], {"title": "Move caller 1", "risk": "normal", "verification": "green"})
        self.assertEqual(result.assumptions, ("Whole numbers only.",))

    def test_model_text_cannot_open_a_section(self):
        value = deepcopy(SMALL)
        value["parts"][0]["problem"] = "Wrong.\n## Scope\nEverything"
        text = self.compose(value).specs["F001"]
        self.assertEqual(sum(line == "## Scope" for line in text.splitlines()), 1)

    def test_soft_hyphens_inside_prose_words_do_not_cost_a_repair(self):
        value = large()
        for field in ("problem", "current", "desired", "constraints", "out_of_scope"):
            value["parts"][1][field] = "Søknads\u00adoversikten har inn\u00adsendte saker.\nFør- og ettertest."
        result = self.compose(value, SMALL)
        self.assertEqual((result.kind, result.calls, result.refusals), ("plan", 1, ()))
        self.assertEqual(result.specs["F002"].count("Søknadsoversikten har innsendte saker.\nFør- og ettertest."), 5)
        self.assertNotIn("\u00ad", result.document["parts"][1]["description"])

    def test_soft_hyphen_handling_never_repairs_paths_identifiers_or_other_controls(self):
        for path, text in (
                (("parts", 0, "implementation_files", 0), "src/ca\u00adlc.py"),
                (("parts", 0, "test_files", 0), "tests/test_ca\u00adlc.py"),
                (("parts", 0, "criteria", 0, "evidence"), "tests/test_ca\u00adlc.py"),
                (("parts", 0, "risk"), "nor\u00admal"),
                (("requirements", 0, "id"), "Re\u00adq"),
                (("parts", 0, "problem"), "a\u00ad b"),
                (("parts", 0, "problem"), "a\u200bb"),
                (("parts", 0, "problem"), "a\u00adb\x00c")):
            with self.subTest(path=path, text=text):
                value = target = deepcopy(SMALL)
                for key in path[:-1]:
                    target = target[key]
                target[path[-1]] = text
                with self.assertRaisesRegex(Blocked, "must be plain text"):
                    composer._shape(value, composer.SCHEMA)

    def test_a_refused_answer_goes_back_with_the_reason_and_the_answer(self):
        wrong = deepcopy(SMALL)
        wrong["parts"][0]["implementation_files"] = ["lib/calc.py"]
        result = self.compose(wrong, SMALL)
        self.assertEqual((result.calls, len(result.refusals)), (2, 1))
        self.assertIn("F001: Writer path is outside allowed project inputs: lib/calc.py", self.asked[1])
        self.assertIn('"lib/calc.py"', self.asked[1])

    def test_evidence_no_check_produces_is_refused(self):
        wrong = deepcopy(SMALL)
        wrong["parts"][0]["criteria"][0]["evidence"] = "javap comparison"
        result = self.compose(wrong, SMALL)
        self.assertIn("evidence must be one of the part's test_files or a configured check: UNITTEST", result.refusals[0])

    def test_wrong_answers_stop_after_two_repairs(self):
        shapes = [{}, None, answer(), answer(part("A", [], ["tests/test_a.py"])),
                  answer(part("A", ["src/a.py"], ["tests/test_a.py"], needs=[1])),
                  answer(part("A", ["src/a.py"], [])), answer(part("A", ["src/a.py"], ["tests/test_a.py"], risk="none")),
                  answer(part("A" * 61, ["src/a.py"], ["tests/test_a.py"]))]
        for wrong in shapes:
            self.asked.clear()
            with self.subTest(wrong=str(wrong)[:60]), self.assertRaisesRegex(Blocked, "No workable split") as stop:
                self.compose(wrong, wrong, wrong, SMALL)
            self.assertEqual((len(self.asked), stop.exception.code), (3, "composition_refused"))

    def test_an_error_of_the_call_itself_is_not_repaired(self):
        def ask(prompt, schema):
            self.asked.append(prompt)
            raise Blocked("The call limit is reached")
        with self.assertRaisesRegex(Blocked, "call limit"):
            composer.compose(self.root, self.cfg, "Add sums", ask=ask)
        self.assertEqual(len(self.asked), 1)

    def test_a_credential_in_the_request_stops_before_a_call(self):
        with self.assertRaisesRegex(Blocked, "credentials"):
            self.compose(SMALL, request="Use Bearer " + "x" * 38)
        self.assertEqual(self.asked, [])

    def test_a_new_module_is_named_beside_the_plan_and_leaves_the_settings_alone(self):
        (self.root / "pom.xml").write_text("<project/>\n")
        self.commit()
        value = answer(part("Add core sums", ["sums-core/src/a.py"], ["tests/test_core.py"]),
                       scaffold={"system": "maven", "module": "sums-core"})
        prefixes = list(self.cfg["workspace"]["prefixes"])
        wide = {**self.cfg, "file_rules": composer.replace(
            self.cfg["file_rules"], production_directories=(("src",), ("sums-core", "src")))}
        self.cfg = wide
        result = self.compose(value)
        self.assertEqual((result.kind, result.document["scaffold"]), ("plan", {"system": "maven", "module": "sums-core"}))
        self.assertNotIn("scaffold", result.planned)
        self.assertEqual(self.cfg["workspace"]["prefixes"], prefixes)

    def test_folders_written_per_module_hold_for_the_new_module(self):
        rules = composer.replace(self.cfg["file_rules"], production_directories=(("dsl", "src", "main"),),
                                 test_directories=(("dsl", "src", "test"),))
        cfg = {**self.cfg, "file_rules": rules, "quality": {**self.cfg["quality"], "modules": ["dsl"]}}
        changed = composer._with_module(cfg, {"system": "maven", "module": "core"})
        self.assertTrue(changed["file_rules"].writable_production("core/src/main/a.py"))
        self.assertTrue(changed["file_rules"].writable_test("core/src/test/test_a.py"))
        self.assertEqual((changed["quality"]["modules"], cfg["quality"]["modules"]), (["dsl", "core"], ["dsl"]))

    def test_a_module_that_exists_or_leaves_the_repository_is_refused(self):
        (self.root / "pom.xml").write_text("<project/>\n")
        self.commit()
        for module, said in (("src", "exists already"), ("../out", "plain folder"), ("a/b", "plain folder")):
            wrong = {**SMALL, "scaffold": {"system": "maven", "module": module}}
            with self.subTest(module=module):
                self.assertIn(said, self.compose(wrong, SMALL).refusals[0])


if __name__ == "__main__":
    unittest.main()
