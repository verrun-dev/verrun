"""Which repository lessons reach a role: lessons about the task first, then about its leads, never about files
that are gone. The refiner's leads are read from the evidence real discovery produces."""
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from verrun import lesson_review, lessons
from verrun.classification import FileRules
from verrun.core import Blocked
from verrun.discovery import LINKED_HEADING, TESTS_HEADING, discovery, listed_paths

JAVA = "src/main/java/x"
AUDIT = f"shared-lib/{JAVA}/shared/AuditLog.java"
COCHANGE = "Git co-change hints (untrusted paths to inspect, no write approval)"


def lesson(number, title, paths, *, roles=("refiner", "developer"), used=None, rule="Keep the sample totals."):
    return {"id": f"L{number:03}", "task_id": f"F{number:03}", "title": title, "rule": rule, "roles": list(roles),
            "paths": list(paths), "status": "active", "created_task": number,
            "last_used_task": number if used is None else used, "uses": 0}


def chosen(entries, **options):
    return [item["id"] for item in lessons.select_lessons(entries, role="developer", **options)[0]]


class Selection(unittest.TestCase):
    def test_only_direct_matches_survive_the_item_limit_and_refresh_never_moves_backwards(self):
        entries = [lesson(1, "Task", ["src/cart/"], used=42), lesson(2, "Lead", ["lib/"]),
                   lesson(3, "Nearby", ["src/other/"]), lesson(4, "General", [])]
        selected, text, omitted = lessons._select_with_fit(
            entries, role="developer", paths=["src/cart/a.py"], leads=["lib/b.py"], max_items=0)
        self.assertEqual((selected, text, omitted), ([], "", entries[:2]))
        # A second role saw the lead. Count a single use even if it also matched elsewhere.
        saved = lessons.mark_lessons_used(entries, ["L002"], task_id="F010", fit_ids=["L001", "L002"])
        self.assertEqual(saved[0], entries[0])
        self.assertEqual(saved[1], dict(entries[1], last_used_task=10, uses=1))

    def test_more_distinct_files_win_a_tie_before_recency(self):
        paths = ["src/app/api/a.py", "src/app/b.py", "src/app/c.py"]
        broad = lesson(1, "All three", ["src/app/"])
        recent = lesson(2, "One", [paths[0]], used=5)
        self.assertEqual(chosen([recent, broad], paths=paths, max_items=1), ["L001"])
        # A duplicate in discovery or a second matching pattern is still one file.
        recent["paths"].append("src/app/api/")
        pair = lesson(3, "Two", paths[1:])
        self.assertEqual(chosen([recent, pair], paths=paths[:2], leads=[paths[0], paths[2]]), ["L003", "L002"])

    def test_a_broad_lead_cannot_outrank_one_direct_hit(self):
        entries = [lesson(1, "Task", ["app/a.py"]), lesson(2, "Leads", ["lib/"]),
                   lesson(3, "Neighbour", ["app/b.py"]), lesson(4, "General", [])]
        self.assertEqual(chosen(entries, paths=["app/a.py"], leads=["lib/a.py", "lib/b.py"]),
                         ["L001", "L002", "L003", "L004"])

    def test_a_lesson_about_a_lead_follows_the_lessons_about_the_task(self):
        entries = [lesson(1, "Top folder", ["orders/src/other/"]), lesson(2, "Lead", ["shared/src/Audit.java"]),
                   lesson(3, "Task", ["orders/src/Order.java"]), lesson(4, "General", []),
                   lesson(5, "Elsewhere", ["billing/src/Invoice.java"])]
        self.assertEqual(chosen(entries, paths=["orders/src/Order.java"], leads=["shared/src/Audit.java"]),
                         ["L003", "L002", "L001", "L004"])
        # Without the lead the lesson is about another part of the repository and is left out, as before.
        self.assertEqual(chosen(entries, paths=["orders/src/Order.java"]), ["L003", "L001", "L004"])

    def test_the_nearest_folder_beats_a_newer_lesson_of_the_same_top_folder(self):
        near = lesson(1, "Near", ["src/app/cart/rules.py"])
        newer = [lesson(number, f"Far {number}", [f"src/tools/t{number}.py"]) for number in range(2, 8)]
        self.assertEqual(chosen([near, *newer], paths=["src/app/cart/total.py"])[0], "L001")
        self.assertEqual(len(chosen([near, *newer], paths=["src/app/cart/total.py"])), 5)

    def test_a_folder_written_without_its_slash_covers_the_files_below_it(self):
        entries = [lesson(1, "Folder", ["src/app/cart"]), lesson(2, "Prefix of a name", ["src/app/car"])]
        self.assertEqual(chosen(entries, paths=["src/app/cart/total.py"]), ["L001", "L002"])
        self.assertEqual(lessons._path_rank(["src/app/car"], ["src/app/cart/total.py"]), 2)

    def test_a_lesson_about_files_that_are_gone_is_not_selected_by_its_top_folder(self):
        entries = [lesson(1, "Gone", ["src/old/Removed.java"]), lesson(2, "Here", ["src/app/Kept.java"]),
                   lesson(3, "Gone folder", ["src/legacy/"]), lesson(4, "Kept folder", ["src/app/"])]
        listed = {"src/app/Kept.java", "src/app/New.java"}
        self.assertEqual([item["id"] for item in lessons.missing_lessons(entries, listed)], ["L001", "L003"])
        self.assertEqual(chosen(entries, paths=["src/web/Page.java"], existing=listed), ["L004", "L002"])
        self.assertEqual(chosen(entries, paths=["src/web/Page.java"]), ["L004", "L003", "L002", "L001"])
        # A task that adds the file again is about it, and gets the lesson.
        self.assertEqual(chosen(entries, paths=["src/old/Removed.java"], existing=listed)[0], "L001")


class Reader(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve()
        (self.root / ".verrun").mkdir()

    def stopped(self, text):
        (self.root / lessons.LESSONS_PATH).write_text(text)
        with self.assertRaises(Blocked) as raised:
            lesson_review.read(self.root)
        return str(raised.exception)

    def test_the_message_names_the_entry_and_the_check_and_nothing_from_the_file(self):
        good = lessons.format_lessons_toml([lesson(1, "First", []), lesson(2, "Second", [])])
        message = self.stopped(good.replace('roles = ["refiner", "developer"]', 'roles = ["refiner", "gh0st-value"]', 1))
        self.assertIn("Entry 1 (L001): roles must be a non-empty list of unique known roles.", message)
        self.assertNotIn("gh0st-value", message)
        message = self.stopped(good + 'kind = "unknown-key-value"\n')
        self.assertIn("Entry 2 (L002) has a missing or unknown key.", message)
        self.assertNotIn("unknown-key-value", message)
        message = self.stopped(good.replace('title = "Second"', 'title = "' + "t" * 81 + '"'))
        self.assertIn("Entry 2 (L002) has an invalid ID, title, rule, task ID or path.", message)
        self.assertNotIn("tttt", message)
        message = self.stopped(good.replace('id = "L002"', 'id = "made-up-id"'))
        self.assertIn("Entry 2 has an invalid", message)
        self.assertNotIn("made-up-id", message)

    def test_the_place_named_is_the_one_the_reader_stopped_at(self):
        # Regression: an entry that is no table and an ID of the wrong shape were said to have an invalid
        # title, rule, task ID or path; the checks of the whole file were passed over, so a later entry was
        # named for a wrong schema version and nothing was said about two entries with one ID.
        good = lessons.format_lessons_toml([lesson(1, "First", []), lesson(2, "Second", [])])
        self.assertIn("Entry 1 is not a table.", self.stopped("schema_version = 1\nlessons = [1, 2]\n"))
        self.assertIn("lessons is not a list", self.stopped("schema_version = 1\nlessons = 3\n"))
        message = self.stopped(good.replace("schema_version = 1", "schema_version = 3").replace("uses = 0", "uses = -1"))
        self.assertIn("Its schema_version is not 1.", message)
        self.assertNotIn("Entry", message)
        self.assertIn("It holds another key than schema_version and lessons.",
                      self.stopped('note = "made-up-key-value"\n' + good))
        self.assertIn("Two entries have the same ID.", self.stopped(good.replace('id = "L002"', 'id = "L001"')))
        self.assertIn("Two active entries have the same title and rule.",
                      self.stopped(good.replace('title = "Second"', 'title = "First"')))
        long = "L" + "9" * 300
        message = self.stopped(good.replace('id = "L002"', f'id = "{long}"').replace('status = "active"', 'status = "x"'))
        self.assertIn("Entry 1 (L001): status must be active or retired.", message)
        message = self.stopped(good.replace('id = "L001"', f'id = "{long}"').replace('status = "active"', 'status = "x"'))
        self.assertIn("Entry 1: status must be active or retired.", message)
        self.assertNotIn("9999", message)

    def test_broken_toml_and_a_valid_file(self):
        self.assertIn("It is not valid TOML", self.stopped("schema_version = 1\n[[lessons]\n"))
        (self.root / lessons.LESSONS_PATH).write_text(lessons.format_lessons_toml([lesson(1, "First", [])]))
        self.assertEqual(lessons.locate_invalid(self.root), "")
        self.assertEqual([item["id"] for item in lesson_review.read(self.root)], ["L001"])


class RefinerLeads(unittest.TestCase):
    """The refiner's lessons are chosen from what discovery really shows it."""

    def evidence(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        root = Path(folder.name).resolve()
        orders = f"orders-service/{JAVA}/orders"
        files = {AUDIT: "package x.shared;\n\npublic class AuditLog {}\n",
                 f"{orders}/OrderJpaRepository.java": "package x.orders;\n\npublic interface OrderJpaRepository {}\n",
                 f"{orders}/OrderService.java": ("package x.orders;\n\nimport x.orders.OrderJpaRepository;\n"
                                                 "import x.shared.AuditLog;\n\npublic class OrderService {}\n"),
                 f"{orders}/OrderController.java": ("package x.orders;\n\nimport x.orders.OrderService;\n\n"
                                                    "public class OrderController {}\n")}
        for number in range(8):
            files[f"{orders}/Order{chr(65 + number)}Policy.java"] = f"package x.orders;\n\nclass Order{chr(65 + number)}Policy {{}}\n"
        for name, text in files.items():
            (root / name).parent.mkdir(parents=True, exist_ok=True)
            (root / name).write_text(text)
        environment = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
        for args in (["init", "-q"], ["add", "-A"],
                     ["-c", "user.name=T", "-c", "user.email=t@example.invalid", "commit", "-qm", "synthetic"]):
            subprocess.run(["git", *args], cwd=root, env=environment, check=True, capture_output=True)
        cfg = {"workspace": {"files": [], "prefixes": ["orders-service/", "shared-lib/"]},
               "file_rules": FileRules((".java",), (("*", "src", "main"),), (("*", "src", "test"),), (), (), ())}
        with patch("verrun.discovery.shutil.which", return_value=None):
            paths, text = discovery(root, cfg, {"id": "F031"}, "# F031 · Cancel an order\n\nCancel an order in orders-service\n")
        return files, paths, text

    def flow(self, pinned, files):
        manifest = {name: {"kind": "F", "sha256": "0" * 64} for name in files}
        # No configuration and no provider: the lessons of a task depend on its state, the role and the evidence.
        return SimpleNamespace(root=None, task={}, data={"lesson_context": pinned, "approvals": {},
                                                         "baseline": {"manifest": manifest}})

    def test_configured_source_roots_do_not_make_unrelated_folders_relevant(self):
        rules = FileRules((".py", ".kt"), (("src",), ("*", "src", "main")), (("tests",),), (), (), ())
        for root in ("src", "tests", "shop/src/main/kotlin/com/acme"):
            with self.subTest(root=root):
                target = f"{root}/api/Orders.kt"
                neighbour = f"{root}/api/Invoices.kt"
                database = f"{root}/db/Orders.kt"
                entries = [lesson(1, "Database", [f"{root}/db/"]), lesson(2, "API", [f"{root}/api/"]),
                           lesson(3, "Neighbour", [neighbour]), lesson(4, "General", []),
                           lesson(5, "Other role", [target], roles=["tester"])]
                flow = self.flow(entries, [target, neighbour, database])
                flow.cfg = {"file_rules": rules}
                flow.data["refinement"] = {"implementation_files": [target]}
                used = {}
                lesson_review.context(flow, "developer", {}, used)
                self.assertEqual(list(used), ["L002", "L003", "L004"])
                leads = {"Git co-change hints": database + " changed with " + target}
                used = {}
                lesson_review.context(flow, "refiner", leads, used)
                self.assertEqual(list(used), ["L002", "L001", "L003", "L004"])

    def test_a_lesson_about_a_file_that_is_only_a_linked_lead_reaches_the_refiner(self):
        files, paths, text = self.evidence()
        # The audit log is in another module than every suggested path, and discovery names it only as a lead.
        self.assertNotIn(AUDIT, paths)
        self.assertIn(AUDIT, listed_paths(text))
        self.assertFalse([path for path in paths if path.startswith("shared-lib/")])
        pinned = [lesson(1, "Audit", [AUDIT], rule="Every state change writes one audit line."),
                  lesson(2, "Elsewhere", ["billing-service/src/Invoice.java"])]
        evidence = {"Targeted discovery": text, "Suggested context paths": "\n".join(paths)}
        used = {}
        shown = lesson_review.context(self.flow(pinned, [*files, "billing-service/src/Invoice.java"]), "refiner",
                                      evidence, used)
        self.assertIn("[L001] Audit: Every state change writes one audit line.", shown)
        self.assertNotIn("L002", shown)
        self.assertEqual(list(used), ["L001"])
        # Only the refiner reads the evidence of discovery. Another role is given the approved files.
        approved = self.flow(pinned, files)
        approved.data["refinement"] = {"implementation_files": [path for path in paths if "OrderService" in path]}
        self.assertEqual(lesson_review.context(approved, "developer", evidence, None), "")

    def test_a_line_of_the_evidence_is_a_lead_only_when_it_names_a_file_of_the_baseline(self):
        text = LINKED_HEADING + "\na/core/Status.java · imported by OrderService\nmade/up/Path.java · names OrderService"
        evidence = {"Targeted discovery": text}
        self.assertEqual(lesson_review.secondary_leads(evidence), ["a/core/Status.java", "made/up/Path.java"])
        self.assertEqual(lesson_review.secondary_leads(evidence, {"a/core/Status.java"}), ["a/core/Status.java"])
        pinned = [lesson(1, "Made up", ["made/up/"]), lesson(2, "Status", ["a/core/"])]
        shown = lesson_review.context(self.flow(pinned, ["a/core/Status.java", "made/up/Other.java"]), "refiner",
                                      evidence, None)
        self.assertIn("[L002] Status", shown)
        self.assertNotIn("L001", shown)

    def test_completion_calls_no_lesson_gone_that_the_task_used_or_that_is_about_its_own_files(self):
        # Regression: the baseline lacks the files the task added, so the lesson about one of them was shown
        # to the developer, counted as used and then named as one whose files no longer exist.
        pinned = [lesson(1, "New", ["src/app/New.java"]), lesson(2, "Guide", ["docs/guide.md"]),
                  lesson(3, "Kept", ["src/app/Kept.java"]), lesson(4, "Folder", ["src/new/"])]
        flow = self.flow(pinned, ["src/app/Kept.java"])
        flow.task = {"id": "F003", "test_files": [], "implementation_files": []}
        flow.data.update(runs=[], refinement={"implementation_files": ["src/app/New.java", "src/new/Added.java"],
                                              "test_files": []})
        said = []
        with patch.object(lesson_review.progress, "say", said.append):
            lesson_review.announce(flow)
        self.assertEqual(said[0], "[VERRUN] Names no file among the source files this task began with · L002")
        self.assertIn("approve F003 --lessons", said[1])  # the line never stands alone
        flow.data["baseline"]["manifest"]["docs/guide.md"] = {"kind": "F", "sha256": "0" * 64}
        said.clear()
        with patch.object(lesson_review.progress, "say", said.append):
            lesson_review.announce(flow)
        self.assertEqual(said, [])

    def test_co_change_hints_and_every_list_of_discovery_are_leads(self):
        evidence = {"Targeted discovery": "\n\n".join([
            "Relevant status:\n",
            "Vertical examples (untrusted, unapproved)\nController: a/web/OrderController.java\n"
            "Service: a/service/OrderService.java · 12 KB, larger than a usual example\n"
            "No eligible tracked example for: Security, Migration",
            LINKED_HEADING + "\nb/core/Status.java · imported by OrderService",
            TESTS_HEADING + "\na/test/OrderFlowIT.java",
            "a/web/OrderController.java\n1: Service: not/a/path.java"]),
            COCHANGE: "docs/orders.md changed with a/service/OrderService.java in 3 commits\nunrelated line"}
        self.assertEqual(lesson_review.secondary_leads(evidence),
                         ["a/web/OrderController.java", "a/service/OrderService.java", "b/core/Status.java",
                          "a/test/OrderFlowIT.java", "docs/orders.md"])
        pinned = [lesson(1, "Docs", ["docs/orders.md"]), lesson(2, "Status", ["b/core/"])]
        flow = SimpleNamespace(root=None, task={}, data={"lesson_context": pinned, "approvals": {}})
        shown = lesson_review.context(flow, "refiner", evidence, None)
        self.assertIn("[L001] Docs", shown)
        self.assertIn("[L002] Status", shown)


if __name__ == "__main__":
    unittest.main()
