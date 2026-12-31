"""Human-readable names use checkout-local feature history and leave delivery IDs intact."""
from contextlib import redirect_stdout
from io import StringIO
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from verrun import main as app
from verrun.core import Blocked, sha
from verrun.features import private, receipts
from verrun.providers import Providers


KEY = "feature-012345abcdef"
OTHER = "feature-123456abcdef"
TITLE = "Forbedre saksbehandlers innsyn i saker"


class FeatureNamesTest(unittest.TestCase):
    def setUp(self):
        home = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.enterContext(patch.dict(os.environ, HOME=str(home), XDG_CONFIG_HOME=str(home),
                                     GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1"))
        self.enterContext(patch.object(app, "at_terminal", return_value=False))
        self.enterContext(patch.object(Providers, "invoke", side_effect=AssertionError("unexpected model call")))
        self.root = home / "shop"
        shutil.copytree(Path(__file__).parent / "fixtures/python-project", self.root,
                        ignore=shutil.ignore_patterns("local", "build", "__pycache__"))
        subprocess.run(["git", "init", "-q"], cwd=self.root, check=True)
        self.local = self.root / ".verrun/local"

    def store(self, key=KEY, title="Original request", *, completed=True):
        stage = "COMPLETED" if completed else "PAUSED"
        tip = "b" * 40 if completed else None
        part = dict(id="F001", title="Display cases", stage=stage, calls=0, stops=0, corrections=0,
                    test_corrections=0, reasons=[], requirements=["R1"], dependencies=[], commit=tip)
        if completed:
            part.update(tests=3, review="APPROVED", verification="GREEN", profile="standard", exception=False)
        item = dict(schema=1, id=key, title=title, kind="feature", stage=stage, parts=[part], runs=[],
                    start="a" * 40, tip=tip, pin="c" * 64, integrated=int(completed), scaffold=None,
                    changed_files=2 if completed else None, acceptance=False, request=None, scope_files=2,
                    resumes=0, composition_calls=0, interventions={}, correction_reasons={}, autonomous=False,
                    started="2025-01-01T12:00:00Z", updated="2025-01-01T12:01:00Z", active_seconds=60)
        receipts.save(self.local, item)
        return item

    def output(self, *args):
        with redirect_stdout(StringIO()) as stream:
            code = app.main(list(args), self.root)
        self.assertEqual(code, 0, stream.getvalue())
        return stream.getvalue()

    def data(self, *args):
        return json.loads(self.output(*args, "--json"))

    def test_rename_and_inspect_a_delivery_after_the_private_clone_has_gone(self):
        target = private.location(self.root, KEY, create=True)
        target.mkdir(mode=0o700)
        original = self.store()
        target.rmdir()
        self.output("rename", KEY, TITLE)
        self.assertFalse(target.exists())
        entry, = self.data("list")["tasks"]
        self.assertEqual((entry["id"], entry["title"], entry["stage"]), (KEY, TITLE, "COMPLETED"))
        listing = self.output("list")
        self.assertIn(KEY, listing)
        self.assertIn(TITLE, listing)
        for verb in ("status", "show", "report"):
            with self.subTest(verb=verb):
                text = self.output(verb, TITLE.upper())
                self.assertIn(TITLE, text)
                self.assertIn(KEY, text)
                by_name = self.data(verb, TITLE.lower())
                self.assertEqual(by_name, self.data(verb, KEY))
                if verb == "status":
                    self.assertEqual(by_name["tasks"], [entry])
                else:
                    self.assertEqual(by_name["title"], TITLE)
                    for field in ("id", "stage", "pin", "start", "tip", "parts"):
                        self.assertEqual(by_name[field], original[field])
        self.assertFalse(target.exists())

    def test_names_are_exact_and_case_insensitive_including_norwegian_letters(self):
        name = "Åpne søknadsoversikten"
        self.store(title=name)
        self.assertEqual(self.data("report", name.upper())["id"], KEY)
        with self.assertRaises(Blocked):
            self.output("report", "Åpne søknad")

    def test_literal_title_with_branch_prefix_does_not_select_another_order(self):
        self.store(title="verrun/innsyn")
        self.store(OTHER, "innsyn")
        self.assertEqual(self.data("report", "verrun/innsyn")["id"], KEY)
        other = receipts.read(self.local, OTHER)
        receipts.save(self.local, dict(other, slug="innsyn"))
        for verb in ("report", "status", "show"):
            with self.assertRaisesRegex(Blocked, "More than one matching name"):
                self.output(verb, "verrun/innsyn")
        self.assertEqual(self.data("report", "innsyn")["id"], OTHER)
        self.output("rename", KEY, "Oppfølging")
        self.assertEqual(self.data("report", "verrun/innsyn")["id"], OTHER)

    def test_ambiguous_names_leave_both_features_addressable_by_id(self):
        self.store(KEY, TITLE)
        self.store(OTHER, TITLE.upper())
        for verb in ("status", "show", "report"):
            with self.subTest(verb=verb), self.assertRaises(Blocked) as problem:
                self.output(verb, TITLE)
            for key in (KEY, OTHER):
                self.assertIn(key, str(problem.exception))
        for key in (KEY, OTHER):
            self.assertEqual(self.data("report", key)["id"], key)

    def test_invalid_names_leave_the_saved_title_intact(self):
        self.store()
        before = self.data("report", KEY)
        for name in ("", "   ", "F001", OTHER, "next\nline", "hidden\x1b[2J", "Bearer " + "x" * 40):
            with self.subTest(name=name), self.assertRaises(Blocked):
                self.output("rename", KEY, name)
        self.assertEqual(self.data("report", KEY), before)

    def test_same_title_on_different_commits_only_offers_resume_on_matching_head(self):
        def snapshot(message):
            subprocess.run(["git", "-c", "user.name=Test", "-c", "user.email=test@example.invalid",
                            "commit", "--allow-empty", "-qm", message], cwd=self.root, check=True)
            return subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=self.root, text=True).strip()

        old = snapshot("First attempt")
        receipts.save(self.local, dict(self.store(KEY, TITLE, completed=False), start=old))
        current = snapshot("Updated project settings")
        receipts.save(self.local, dict(self.store(OTHER, TITLE, completed=False), start=current))
        with patch.object(private, "location", side_effect=AssertionError("must not open the clone")):
            self.assertIn(f"different start commit {old[:12]}", self.output("list"))
            for view in (self.output("status"), self.output("status", KEY), self.output("report", KEY)):
                self.assertIn(f"HEAD is {current[:12]}", view)
                self.assertNotIn("feature --resume " + KEY, view)
            self.assertIn("feature --resume " + OTHER, self.output("status", OTHER))
            self.assertEqual(self.data("report", KEY)["start"], old)
            self.assertEqual(self.data("list")["tasks"], self.data("status")["tasks"])
            with self.assertRaisesRegex(Blocked, "More than one matching name"):
                self.output("status", TITLE)

    def test_resume_resolves_the_name_before_locating_the_private_order(self):
        self.store(title=TITLE, completed=False)
        with patch.object(app, "at_terminal", return_value=True), patch.object(app.ui, "in_ci", return_value=False), \
                patch.object(private, "location", side_effect=Blocked("stop before resume")) as locate, \
                self.assertRaisesRegex(Blocked, "stop before resume"):
            self.output("feature", "--resume", TITLE.upper())
        locate.assert_called_once_with(self.root, KEY)

    def test_named_single_feature_preserves_the_original_request(self):
        request = "Show the submitted date in the case list."
        self.output("feature", "--name", TITLE, request)
        task = self.local / "tasks/F001"
        metadata = json.loads((task / "intake.json").read_text())
        self.assertEqual(metadata["title"], TITLE)
        self.assertEqual(metadata["intake_hash"], sha(request.encode()))
        self.assertEqual((task / "SPEC.md").read_text().partition("## Request\n\n")[2], request + "\n")

    def test_named_refactor_uses_its_branch_in_commands_and_title_in_the_report(self):
        target = private.location(self.root, KEY, create=True)
        target.mkdir(mode=0o700)
        target.with_suffix(".json").write_text("{}")
        item = dict(self.store(title=TITLE, completed=False), slug="innsyn", kind="refactor")
        receipts.save(self.local, item)
        for view in (self.output("list"), self.output("status"), self.output("report", KEY)):
            self.assertLess(view.index(TITLE), view.index("Request ID: " + KEY))
            self.assertIn("verrun/innsyn", view)
        self.assertTrue(self.output("report", KEY).startswith("# `" + TITLE + "`"))
        self.output("rename", KEY, "Se sak $(date)")
        for verb in ("status", "report"):
            view = self.output(verb, "verrun/innsyn")
            self.assertIn("Se sak $(date)", view)
            self.assertIn("feature --resume verrun/innsyn", view)
            self.assertNotIn("--resume Se sak", view)
        self.assertEqual(self.data("report", "verrun/innsyn")["id"], KEY)

    def test_conflicting_branch_alias_offers_only_stable_resume_id(self):
        item = dict(self.store(title=TITLE, completed=False), slug="innsyn")
        receipts.save(self.local, item)
        self.store(OTHER, "Verrun/INNSYN")
        for view in (self.output("status"), self.output("status", KEY), self.output("report", KEY)):
            self.assertNotIn("feature --resume verrun/innsyn", view)
            self.assertIn("feature --resume " + KEY, view)


if __name__ == "__main__":
    unittest.main()
