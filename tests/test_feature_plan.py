"""A plan for a large new feature is refused unless every part of it can be done in the order returned.

The proposal is a group order for a JVM project, built here: no file is read and nothing is run.
"""
import copy
import json
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from verrun import feature_plan

EXISTING = frozenset({"pom.xml", "CHANGELOG.md", "README.md"})
REQUIREMENTS = ["ANTALL", "RABATT", "GEBYR", "TOTAL"]
MAIN, TEST = "src/main/kotlin/no/example/grouporder", "src/test/kotlin/no/example/grouporder"
CONTRACT, CONTROL = "docs/group-order/openapi.yaml", "build/feature-fasit.json"
SECRET = "hunter2-token"  # stands for text of the owner that no refusal may repeat


def _part(key, title, requirements, dependencies, implementation, tests, *, source=(), **extra):
    return {"id": key, "title": title, "requirements": list(requirements), "dependencies": list(dependencies),
            "requires_source": list(source), "implementation_files": list(implementation),
            "test_files": list(tests), **extra}


def group_order():
    """The worked example: contract first, then the domain rules, storage, the API and the documents."""
    return {"version": 1, "requirements": list(REQUIREMENTS), "parts": [
        _part("F001", "Contract of a group order", REQUIREMENTS, [], [
            "pom.xml", "contract/pom.xml", CONTRACT,
            f"contract/{MAIN}/contract/GroupOrderRequest.kt", f"contract/{MAIN}/contract/GroupOrderResponse.kt",
            f"contract/{MAIN}/contract/PriceLine.kt",
        ], [f"contract/{TEST}/contract/ContractShapeTest.kt"], carries=["pom.xml"], contract=CONTRACT),
        _part("F002", "Number of tickets in a group order", ["ANTALL"], ["F001"], [
            "pom.xml", "domain/pom.xml", f"domain/{MAIN}/domain/GroupOrder.kt",
            f"domain/{MAIN}/domain/GroupOrderId.kt", f"domain/{MAIN}/domain/TicketCount.kt",
        ], [f"domain/{TEST}/domain/TicketCountTest.kt"], source=["F001"], carries=["pom.xml"], control=CONTROL),
        _part("F003", "Group discount", ["RABATT"], ["F002"], [
            f"domain/{MAIN}/domain/Discount.kt", f"domain/{MAIN}/domain/DiscountPolicy.kt",
        ], [f"domain/{TEST}/domain/DiscountPolicyTest.kt"], control=CONTROL),
        _part("F004", "Order fee", ["GEBYR"], ["F002"], [
            f"domain/{MAIN}/domain/Fee.kt", f"domain/{MAIN}/domain/FeePolicy.kt",
        ], [f"domain/{TEST}/domain/FeePolicyTest.kt"], control=CONTROL),
        _part("F005", "Total price of a group order", ["TOTAL"], ["F003", "F004"], [
            f"domain/{MAIN}/domain/Money.kt", f"domain/{MAIN}/domain/Price.kt",
            f"domain/{MAIN}/domain/PriceCalculator.kt",
        ], [f"domain/{TEST}/domain/PriceCalculatorTest.kt"], control=CONTROL),
        _part("F006", "Storage of a group order", REQUIREMENTS, ["F002", "F005"], [
            "pom.xml", "storage/pom.xml", f"storage/{MAIN}/storage/GroupOrderEntity.kt",
            f"storage/{MAIN}/storage/GroupOrderMapper.kt", f"storage/{MAIN}/storage/GroupOrderRepository.kt",
            "storage/src/main/resources/db/changelog/001-group-order.xml",
            "storage/src/main/resources/db/changelog/db.changelog-master.xml",
        ], [f"storage/{TEST}/storage/GroupOrderMapperTest.kt", f"storage/{TEST}/storage/GroupOrderRepositoryIT.kt",
            "storage/src/test/resources/application-test.yml"], source=["F002"], carries=["pom.xml"]),
        _part("F007", "API of a group order", REQUIREMENTS, ["F001", "F006"], [
            "pom.xml", "api/pom.xml", f"api/{MAIN}/api/ApiErrorHandler.kt", f"api/{MAIN}/api/GroupOrderApplication.kt",
            f"api/{MAIN}/api/GroupOrderController.kt", f"api/{MAIN}/api/GroupOrderDtoMapper.kt",
            f"api/{MAIN}/api/GroupOrderService.kt", "api/src/main/resources/application.yml",
        ], [f"api/{TEST}/api/GroupOrderApiIT.kt", f"api/{TEST}/api/GroupOrderControllerTest.kt",
            f"api/{TEST}/api/GroupOrderDtoMapperTest.kt"],
            source=["F006"], carries=["pom.xml"], contract=CONTRACT, control=CONTROL),
        _part("F008", "Documents of a group order", REQUIREMENTS, ["F007"], [
            "CHANGELOG.md", "docs/group-order/README.md", "docs/group-order/pricing.md",
        ], [], carries=["CHANGELOG.md"]),
    ]}


ANSWERS = {  # the owner's answers: what one order of ten and one of nine tickets must give
    "ti-billetter": {"antall": 10, "enhetspris": 100, "rabatt": 100, "gebyr": 25, "total": 925},
    "ni-billetter": {"antall": 9, "enhetspris": 100, "rabatt": 0, "gebyr": 25, "total": 925},
}


def small(*parts):
    return {"version": 1, "requirements": ["R1"], "parts": list(parts)}


def one(key="F001", files=("a.py",), tests=("test_a.py",), dependencies=(), **extra):
    return _part(key, "A part", ["R1"], dependencies, files, tests, **extra)


class FeaturePlanTests(unittest.TestCase):
    def refused(self, document, existing=frozenset(), *, where, rule=""):
        with self.assertRaises(ValueError) as caught:
            feature_plan.plan(document, set(existing))
        message = str(caught.exception)
        self.assertTrue(message.startswith(where + ":"), message)
        self.assertIn(rule, message)
        self.assertNotIn(SECRET, message)
        return message

    def test_scaffold_is_a_single_explicit_base_change_and_never_a_writer(self):
        shell = {"system": "maven", "module": "shop-core"}
        first = {"kind": "scaffold", **shell}
        doc = small(first, one())
        expected = {**small(one()), "scaffold": shell}
        for form in (doc, small({"kind": "scaffold", "id": "F000", "scaffold": shell}, one()), expected):
            original = copy.deepcopy(form)
            self.assertEqual(feature_plan.plan(form, set()), expected)
            self.assertEqual(form, original)
        self.refused({**doc, "scaffold": shell}, where="parts[0]")
        self.refused(small(one(), first), where="parts[1].kind")
        self.refused(small(first, first, one()), where="parts[0].kind")
        self.refused(small(first, one("F000")), where="parts")
        self.refused(small(first), where="parts")
        self.refused(small({**first, "implementation_files": ["src/other.py"]}, one()), where="scaffold")
        self.refused(small({**first, "module": "../outside"}, one()), where="scaffold")
        self.refused(small(one(kind="arbitrary")), where="parts[0].kind")

    def test_the_example_is_a_plan_of_thirty_to_sixty_new_files_in_a_workable_order(self):
        document = group_order()
        before = copy.deepcopy(document)
        planned = feature_plan.plan(document, set(EXISTING))
        self.assertEqual(document, before)  # the proposal is not changed
        self.assertEqual(planned, json.loads(json.dumps(planned)))
        self.assertEqual(list(planned), ["version", "requirements", "parts"])
        self.assertEqual((planned["version"], planned["requirements"]), (1, REQUIREMENTS))
        self.assertEqual([part["id"] for part in planned["parts"]],
                         ["F001", "F002", "F003", "F004", "F005", "F006", "F007", "F008"])
        seen = set()
        for part in planned["parts"]:
            self.assertEqual(tuple(part), feature_plan.PART_KEYS)
            self.assertLessEqual(set(part["dependencies"]), seen)
            seen.add(part["id"])
        files = {name for part in planned["parts"] for name in part["implementation_files"] + part["test_files"]}
        new = files - EXISTING
        self.assertTrue(30 <= len(new) <= 60, len(new))
        self.assertEqual(files & EXISTING, {"pom.xml", "CHANGELOG.md"})
        self.assertEqual(feature_plan.owner_review(planned), [])
        self.assertEqual(feature_plan.plan(group_order(), set(EXISTING)), planned)  # the same answer every time

    def test_parts_that_are_ready_together_keep_the_order_the_owner_wrote(self):
        document = small(one("F030", ["c.py"], ["test_c.py"], ["F010"]), one("F020", ["b.py"], ["test_b.py"]),
                         one("F010", ["a.py"], ["test_a.py"]), one("F005", ["d.py"], ["test_d.py"], ["F020"]))
        order = [part["id"] for part in feature_plan.plan(document, set())["parts"]]
        self.assertEqual(order, ["F020", "F010", "F030", "F005"])

    def test_a_file_name_that_is_not_relative_posix_is_refused_without_being_repeated(self):
        for name in (f"/etc/{SECRET}", f"../{SECRET}", f"src/../{SECRET}", f"src\\{SECRET}", f"C:/{SECRET}",
                     f".git/{SECRET}", f".verrun/{SECRET}", f"src//{SECRET}", f"./{SECRET}", f"{SECRET}/",
                     f"~/{SECRET}", f"src/{SECRET}\n", f" {SECRET}", "", 7, None):
            with self.subTest(name=name):
                self.refused(small(one(files=[name])), where="parts[0].implementation_files[0]",
                             rule="repository-relative POSIX")
        self.refused(small(one(tests=[f"../{SECRET}"])), where="parts[0].test_files[0]")

    def test_a_requirement_must_be_listed_and_must_belong_to_a_part_with_a_test_file(self):
        document = small(one())
        document["requirements"] = ["R1", "R2"]
        self.refused(document, where="requirements[1]", rule="belongs to no part that has a test file")
        document["parts"].append(_part("F002", "Only a document", ["R2"], [], ["docs/b.md"], []))
        self.refused(document, where="requirements[1]", rule="belongs to no part that has a test file")
        document["parts"][1]["test_files"] = ["test_b.py"]
        self.assertEqual(len(feature_plan.plan(document, set())["parts"]), 2)
        unknown = small(one())
        unknown["parts"][0]["requirements"] = ["R1", SECRET]
        self.refused(unknown, where="parts[0].requirements[1]", rule="not among the requirements")
        empty = small(one())
        empty["parts"][0]["requirements"] = []
        self.refused(empty, where="parts[0].requirements", rule="at least one entry")
        self.refused({"version": 1, "requirements": [], "parts": [one()]}, where="requirements")

    def test_a_duplicate_is_refused_wherever_it_stands(self):
        twice = small(one())
        twice["requirements"] = ["R1", "R1"]
        self.refused(twice, where="requirements", rule="same ID twice")
        self.refused(small(one(), one(files=["b.py"], tests=["test_b.py"])), where="parts[1].id", rule="earlier part")
        self.refused(small(one(files=["a.py", "a.py"])), where="parts[0]", rule="same file twice")
        self.refused(small(one(files=["a.py"], tests=["A.py"])), where="parts[0]", rule="same file twice")
        self.refused(small(one(), one("F002", ["b.py"], ["test_b.py"], ["F001", "F001"])),
                     where="parts[1].dependencies", rule="same ID twice")

    def test_two_parts_cannot_write_one_file_unless_the_later_builds_on_the_earlier(self):
        first, second = one(), one("F002", ["a.py"], ["test_b.py"])
        self.refused(small(first, second), where="parts[1]", rule="file of another part without carrying it on")
        second = one("F002", ["a.py"], ["test_b.py"], ["F001"], carries=["a.py"])  # ordered, but no source required
        self.refused(small(first, second), where="parts[1].requires_source", rule="wrote a carried file last")
        second["requires_source"] = ["F001"]
        self.assertEqual(len(feature_plan.plan(small(first, second), set())["parts"]), 2)
        third = one("F003", ["A.py"], ["test_c.py"], ["F001"], source=["F001"], carries=["A.py"])  # skips F002
        self.refused(small(first, second, third), where="parts[2].requires_source", rule="wrote a carried file last")
        third.update(dependencies=["F002"], requires_source=["F002"])
        self.assertEqual(len(feature_plan.plan(small(first, second, third), set())["parts"]), 3)
        outside = one("F002", ["b.py"], ["test_b.py"], [], source=["F001"])
        self.refused(small(first, outside), where="parts[1].requires_source", rule="not among the dependencies")

    def test_a_new_file_that_exists_already_is_refused_unless_the_part_carries_it_on(self):
        self.refused(small(one()), {"a.py"}, where="parts[0]", rule="exists already")
        self.refused(small(one()), {"A.PY"}, where="parts[0]", rule="exists already")
        self.refused(small(one()), {"test_a.py"}, where="parts[0]", rule="exists already")
        carried = small(one(carries=["a.py"]))
        self.assertEqual(len(feature_plan.plan(carried, {"a.py"})["parts"]), 1)
        self.refused(carried, where="parts[0].carries", rule="no earlier part writes")
        self.refused(small(one(carries=[f"{SECRET}.py"])), where="parts[0].carries", rule="files of this part")

    def test_a_cycle_and_a_missing_predecessor_are_refused(self):
        cycle = small(one("F001", dependencies=["F003"]), one("F002", ["b.py"], ["test_b.py"]),
                      one("F003", ["c.py"], ["test_c.py"], ["F001"]))
        self.refused(cycle, where="parts", rule="cycle among the parts at positions 0, 2")
        self.refused(small(one(dependencies=["F001"])), where="parts[0]", rule="depends on itself")
        self.refused(small(one(dependencies=["F009"])), where="parts[0].dependencies[0]",
                     rule="not in the proposal")
        self.refused(small(one(dependencies=[SECRET])), where="parts[0].dependencies[0]", rule="invalid ID")

    def test_a_list_holds_sixteen_files_and_a_part_over_fifteen_is_named_for_the_owner(self):
        sixteen = [f"src/f{index}.py" for index in range(16)]
        self.assertEqual(len(feature_plan.plan(small(one(files=sixteen)), set())["parts"]), 1)
        for count, named in ((15, ["F001"]), (14, [])):  # with the one test file: 16 files and 15
            planned = feature_plan.plan(small(one(files=sixteen[:count])), set())
            self.assertEqual(feature_plan.owner_review(planned), named)
        self.refused(small(one(files=sixteen + ["src/f16.py"])), where="parts[0].implementation_files",
                     rule="more than 16 files")
        self.refused(small(one(tests=[f"tests/test_{index}.py" for index in range(17)])),
                     where="parts[0].test_files", rule="more than 16 files")
        self.refused(small(one(files=[], tests=[])), where="parts[0]", rule="writes no file")

    def test_the_shape_of_the_proposal_is_checked_before_anything_else(self):
        self.refused([], where="document")
        self.refused({**small(one()), SECRET: 1}, where="document")
        for version in (2, "1", True, 1.0):
            self.refused({**small(one()), "version": version}, where="version")
        self.refused(small(), where="parts")
        self.refused(small(SECRET), where="parts[0]", rule="must be a table")
        self.refused(small({**one(), SECRET: 1}), where="parts[0]", rule="must have id, title")
        self.refused(small({key: value for key, value in one().items() if key != "requires_source"}),
                     where="parts[0]", rule="must have id, title")
        self.refused(small(one(key=SECRET)), where="parts[0].id", rule="invalid ID")
        self.refused(small({**one(), "title": f"{SECRET}\n"}), where="parts[0].title")
        self.refused(small({**one(), "dependencies": SECRET}), where="parts[0].dependencies")
        with self.assertRaises(ValueError):
            feature_plan.plan(small(one()), ["a.py"])

    def test_a_control_is_no_file_of_the_plan_and_a_contract_is_there_before_its_part(self):
        self.refused(small(one(control="test_a.py")), where="parts[0].control", rule="not written by the plan")
        self.refused(small(one(control=f"../{SECRET}")), where="parts[0].control", rule="repository-relative POSIX")
        self.refused(small(one(contract="api.yaml")), where="parts[0].contract", rule="neither exists nor")
        self.assertEqual(len(feature_plan.plan(small(one(contract="api.yaml")), {"api.yaml"})["parts"]), 1)
        writer = one("F002", ["api.yaml"], ["test_b.py"])
        self.refused(small(one(contract="api.yaml"), writer), where="parts[0].contract", rule="neither exists nor")
        reader = one(contract="api.yaml", dependencies=["F002"])
        self.assertEqual([part["id"] for part in feature_plan.plan(small(reader, writer), set())["parts"]],
                         ["F002", "F001"])

    def test_a_right_total_does_not_hide_a_wrong_count_and_discount_for_nine_tickets(self):
        self.assertEqual(feature_plan.differences(ANSWERS, copy.deepcopy(ANSWERS)), [])
        rounded_up = copy.deepcopy(ANSWERS)  # nine tickets priced as ten: 10 * 100 - 100 + 25 is 925 as well
        rounded_up["ni-billetter"].update(antall=10, rabatt=100)
        self.assertEqual(rounded_up["ni-billetter"]["total"], ANSWERS["ni-billetter"]["total"])
        self.assertEqual(feature_plan.differences(ANSWERS, rounded_up), ["ni-billetter.antall", "ni-billetter.rabatt"])
        fee = copy.deepcopy(ANSWERS)
        fee["ti-billetter"].update(gebyr=30, total=930)
        self.assertEqual(feature_plan.differences(ANSWERS, fee), ["ti-billetter.gebyr", "ti-billetter.total"])
        self.assertEqual(feature_plan.differences(ANSWERS, {"ti-billetter": ANSWERS["ti-billetter"]}),
                         [f"ni-billetter.{field}" for field in sorted(ANSWERS["ni-billetter"])])

    def test_answers_are_whole_numbers_and_nothing_in_them_is_run(self):
        for answers, observed in (({}, {}), ({"a": {}}, {}), ({"a": {"total": "925"}}, {}),
                                  ({"a": {"total": True}}, {}), ({"a": {"total": 925.0}}, {}),
                                  ({"a": {"total": 925}}, {"a": {"total": f"__import__('os').system('{SECRET}')"}}),
                                  ({"a": {"total": 925}}, {"a": [925]}), ([], {})):
            with self.subTest(answers=answers, observed=observed):
                with self.assertRaises(ValueError) as caught:
                    feature_plan.differences(answers, observed)
                self.assertNotIn(SECRET, str(caught.exception))

    def test_the_module_reads_no_file_and_runs_nothing(self):
        source = Path(feature_plan.__file__).read_text(encoding="utf-8")
        imports = [line for line in source.splitlines() if line.startswith(("import ", "from "))]
        self.assertEqual(imports, ["import re"])
        for word in ("eval(", "exec(", "open(", "subprocess", "__import__", "compile("):
            self.assertNotIn(word, source.replace("re.compile(", ""))


def bridge_refactor():
    """Expand, migrate, contract: a new client, the callers moved to it, and the old bridge removed last."""
    return {"version": 1, "requirements": ["SAME"], "parts": [
        _part("F001", "Add the new client", ["SAME"], [], ["src/new_client.py"], ["tests/test_new_client.py"]),
        _part("F002", "Move the callers", ["SAME"], ["F001"], ["src/orders.py"], ["tests/test_orders.py"],
              carries=["src/orders.py", "tests/test_orders.py"]),
        _part("F003", "Remove the old bridge", ["SAME"], ["F002"], ["src/old_bridge.py"], ["tests/test_orders.py"],
              source=["F002"], carries=["src/old_bridge.py", "tests/test_orders.py"], deletes=["src/old_bridge.py"]),
    ]}


BRIDGE_FILES = frozenset({"src/old_bridge.py", "src/orders.py", "tests/test_orders.py"})


class DeletesTest(unittest.TestCase):
    def refused(self, document, where, rule, existing=BRIDGE_FILES):
        with self.assertRaises(ValueError) as caught:
            feature_plan.plan(document, set(existing))
        self.assertIn(where, str(caught.exception))
        self.assertIn(rule, str(caught.exception))

    def test_the_last_part_of_a_refactoring_may_delete_a_file_it_carries(self):
        planned = feature_plan.plan(bridge_refactor(), set(BRIDGE_FILES))
        self.assertEqual([part.get("deletes") for part in planned["parts"]], [None, None, ["src/old_bridge.py"]])

    def test_a_plan_without_deletions_has_no_deletes_key(self):
        planned = feature_plan.plan(group_order(), set(EXISTING))
        self.assertFalse(any("deletes" in part for part in planned["parts"]))

    def test_a_deleted_file_must_be_an_implementation_file_the_part_carries(self):
        document = bridge_refactor()
        document["parts"][2]["deletes"] = ["src/orders.py"]
        self.refused(document, "parts[2].deletes", "implementation files this part carries")
        document = bridge_refactor()
        document["parts"][2]["deletes"] = ["tests/test_orders.py"]
        self.refused(document, "parts[2].deletes", "implementation files this part carries")
        document = bridge_refactor()
        document["parts"][2]["implementation_files"].append("src/new.py")
        document["parts"][2]["deletes"] = ["src/new.py"]
        self.refused(document, "parts[2].deletes", "implementation files this part carries")
        document = bridge_refactor()
        document["parts"][2]["deletes"] = ["src/old_bridge.py", "src/old_bridge.py"]
        self.refused(document, "parts[2].deletes", "each once")

    def test_a_file_that_was_never_there_cannot_be_deleted(self):
        self.refused(bridge_refactor(), "parts[2].carries", "does not exist",
                     existing=BRIDGE_FILES - {"src/old_bridge.py"})

    def test_only_the_last_part_of_a_plan_deletes_files(self):
        for extra in (_part("F004", "Bring it back", ["SAME"], ["F003"], ["src/old_bridge.py"], [],
                            source=["F003"], carries=["src/old_bridge.py"]),
                      _part("F004", "Document it", ["SAME"], ["F003"], ["docs/client.md"], [],
                            contract="src/old_bridge.py"),
                      _part("F004", "Unrelated work", ["SAME"], [], ["src/other.py"], ["tests/test_other.py"])):
            with self.subTest(title=extra["title"]):
                document = bridge_refactor()
                document["parts"].append(extra)
                self.refused(document, "parts[2].deletes", "only the last part of a plan deletes files")

    def test_the_last_part_is_the_last_in_the_returned_order_not_in_the_proposal(self):
        document = bridge_refactor()
        document["parts"].reverse()
        planned = feature_plan.plan(document, set(BRIDGE_FILES))
        self.assertEqual([part["id"] for part in planned["parts"]], ["F001", "F002", "F003"])
        self.assertEqual(planned["parts"][-1]["deletes"], ["src/old_bridge.py"])

    def test_an_earlier_part_may_still_read_the_file_as_its_contract(self):
        document = bridge_refactor()
        document["parts"][1]["contract"] = "src/old_bridge.py"
        feature_plan.plan(document, set(BRIDGE_FILES))

    def test_the_last_part_cannot_name_a_file_it_deletes_as_its_contract(self):
        document = bridge_refactor()
        document["parts"][2]["contract"] = "src/old_bridge.py"
        self.refused(document, "parts[2].contract", "names a file that this part deletes")

    def test_names_that_differ_only_in_case_are_one_file(self):
        document = bridge_refactor()
        document["parts"][2]["deletes"] = ["src/Old_Bridge.py"]
        self.refused(document, "parts[2].deletes", "implementation files this part carries")

    def test_a_refusal_never_repeats_the_file_name(self):
        document = bridge_refactor()
        document["parts"][2]["deletes"] = [f"src/{SECRET}.py"]
        with self.assertRaises(ValueError) as caught:
            feature_plan.plan(document, set(BRIDGE_FILES))
        self.assertNotIn(SECRET, str(caught.exception))


class PinnedScopeTest(unittest.TestCase):
    PART = {"test_files": ["tests/test_orders.py"], "implementation_files": ["src/old_bridge.py"]}

    def detail(self, **extra):
        return {"test_files": ["tests/test_orders.py"], "implementation_files": ["src/old_bridge.py"], **extra}

    def test_a_part_without_deletions_refuses_a_refinement_that_deletes(self):
        self.assertTrue(feature_plan.scope_matches(self.PART, self.detail()))
        self.assertTrue(feature_plan.scope_matches(self.PART, self.detail(delete_files=[])))
        self.assertFalse(feature_plan.scope_matches(self.PART, self.detail(delete_files=["src/old_bridge.py"])))

    def test_a_part_that_deletes_needs_exactly_the_pinned_deletions(self):
        for key in ("deletes", "delete_files"):
            with self.subTest(key=key):
                part = {**self.PART, key: ["src/old_bridge.py"]}
                self.assertTrue(feature_plan.scope_matches(part, self.detail(delete_files=["src/old_bridge.py"])))
                self.assertFalse(feature_plan.scope_matches(part, self.detail()))
                self.assertFalse(feature_plan.scope_matches(part, self.detail(delete_files=["src/orders.py"])))


if __name__ == "__main__":
    unittest.main()
