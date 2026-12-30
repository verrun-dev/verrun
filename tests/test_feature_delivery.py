"""Two green deliveries can still fail an independent check of the whole feature."""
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

from verrun import main as app, providers
from verrun.build_execution import LocalExecution
from verrun.intake import HEADINGS

ACCEPTANCE = "acceptance/whole.py"
OWNER_CHECK = """import pathlib, sys
sys.path.insert(0, str(pathlib.Path(sys.argv[1]) / "src"))
from step2 import value
raise SystemExit(0 if value(7) == 9 else 2)
"""


class FakeSandbox(LocalExecution):
    """Exercise the permit path with only the synthetic fixture's local Python and Git checks."""
    mode = "isolated"
    isolated = True
    java_checked = False

    @staticmethod
    def available():
        return True

    def __init__(self):
        self.private = tempfile.TemporaryDirectory()
        super().__init__(Path(self.private.name).resolve())
        self.cache = self.scratch_root / "cache"
        self.cache.mkdir()

    def cleanup(self):
        self.private.cleanup()


def part(n):
    needs = ["F001"] if n == 2 else []
    return {"id": f"F{n:03}", "title": f"Add number step {n}", "requirements": [f"R{n}"],
            "dependencies": needs, "requires_source": needs,
            "implementation_files": [f"src/step{n}.py"], "test_files": [f"tests/test_step{n}.py"]}


def response(key, stage):
    n = int(key[1:])
    step = part(n)
    test = (f"import unittest\nfrom step{n} import value\n\nclass Step{n}Test(unittest.TestCase):\n"
            f"    def test_result(self):\n        self.assertEqual(value(0), {n})\n")
    body = ("def value(x):\n    return x + 1\n" if n == 1 else
            "from step1 import value as previous\n\ndef value(x):\n    return previous(x) + (x != 7)\n")
    report = f"# {key} · {step['title']}\n\n" + "\n".join(f"## {h}\n\nSynthetic scope.\n" for h in HEADINGS)
    return {
        "refine": {"report": report,
                   "refinement": {"outcome": "ready", "risk": "low", "pipeline": "fast",
                                  "verification": "green", "title": step["title"],
                                  "paths": ["src/calc.py", "tests/test_calc.py"],
                                  "test_files": step["test_files"], "implementation_files": step["implementation_files"],
                                  "findings": ["src/calc.py exists"], "red_suite": None, "test_updates": []}},
        "tests": {"changes": [{"path": step["test_files"][0], "before": "", "after": test}]},
        "implement": {"changes": [{"path": step["implementation_files"][0], "before": "", "after": body}]},
        "final-review": {"verdict": "APPROVED", "test_changes_required": False},
    }[stage]


def git(root, *args):
    return subprocess.check_output(["git", *args], cwd=root, text=True).strip()


class FeatureDeliveryTest(unittest.TestCase):
    def cli(self, root, *args, expected=0):
        with redirect_stdout(StringIO()) as out:
            code = app.main(list(args), root)
        self.assertEqual(code, expected, out.getvalue())
        if "run-all" in args:
            self.assertIn("Checking the private branch before integration", out.getvalue())
            self.assertNotIn("merge it yourself", out.getvalue())
            self.assertNotIn("Nothing is merged or pushed for you", out.getvalue())
        if "--json" in args:
            return json.loads(out.getvalue())

    def test_green_parts_do_not_override_owner_rejection(self):
        temp = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        env = {k: os.environ[k] for k in ("PATH", "LANG", "TMPDIR", "LC_ALL", "LC_CTYPE") if k in os.environ}
        env.update(HOME=str(temp), GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull)
        self.enterContext(patch.dict(os.environ, env, clear=True))
        owner, clone = temp / "source", temp / "private"
        shutil.copytree(Path(__file__).parent / "fixtures/python-project", owner,
                        ignore=shutil.ignore_patterns("local", "build", "__pycache__"))
        (owner / ACCEPTANCE).parent.mkdir()
        (owner / ACCEPTANCE).write_text(OWNER_CHECK)
        git(owner, "init", "-qb", "main")
        git(owner, "add", "-A")
        git(owner, "-c", "user.name=Test", "-c", "user.email=owner@example.invalid", "commit", "-qm", "base")
        start = git(owner, "rev-parse", "HEAD")
        plan = temp / "plan.json"
        plan.write_text(json.dumps({"version": 1, "requirements": ["R1", "R2"], "parts": [part(2), part(1)]}))
        calls = []

        def invoke(role, model, prompt, cwd, schema):
            _, key, _, stage, _ = prompt.split(maxsplit=4)
            self.assertFalse((Path(cwd) / ACCEPTANCE).exists())
            self.assertNotIn("value(7) == 9", prompt)
            calls.append((key, stage))
            payload = {"task_id": key, "stage": stage, "verdict": "DELIVERED", "changes": [],
                       "report": "Synthetic report.", **response(key, stage)}
            if "previous_findings" in json.loads(schema.read_text())["required"]:
                payload["previous_findings"] = []
            process = providers.ProcessResult(["fake"], 0, 0.01, "", "")
            return providers.AgentResult(process, payload, model["model"], {}, "fake-session")

        self.enterContext(patch.object(app, "IsolatedExecution", FakeSandbox))
        self.enterContext(patch.object(app, "terminal_answer", side_effect=AssertionError("unexpected prompt")))
        self.enterContext(patch.object(providers, "executable_for", side_effect=AssertionError("real provider")))
        self.enterContext(patch.object(providers.Providers, "ready", return_value="synthetic provider"))
        self.enterContext(patch.object(providers.Providers, "invoke", side_effect=invoke))

        result = self.cli(owner, "feature", str(plan), "--prepare", str(clone), "--acceptance", ACCEPTANCE, "--json")
        pin = result["pin"]
        self.assertFalse(calls)
        git(clone, "config", "user.name", "Test")
        git(clone, "config", "user.email", "owner@example.invalid")
        self.cli(clone, "run-all", "--isolated", "--integrate", pin, "--subscription-only", "--authorize-claude")
        commits = git(clone, "rev-list", "--reverse", f"{start}..HEAD").splitlines()
        self.assertEqual(len(commits), 2)
        self.assertEqual(git(clone, "rev-parse", "HEAD^^"), start)
        check = self.cli(clone, "check", "--integrated", pin, "--json", expected=1)
        self.assertEqual(check["parts"], {"F001": commits[0], "F002": commits[1]})
        self.assertEqual(check["commit"], commits[1])
        self.assertEqual(check["answers"], {"delivered": True, "contained": True, "present": True,
                                            "locked": True, "built": True, "accepted": False})
        self.assertEqual(check["acceptance_result"], "exit code 2")
        self.assertFalse(check["complete"])
        self.assertEqual(calls, [(key, stage) for key in ("F001", "F002")
                                 for stage in ("refine", "tests", "implement", "final-review")])
        self.assertEqual(git(owner, "rev-parse", "HEAD"), start)
        self.assertEqual(git(owner, "status", "--porcelain"), "")
        self.assertFalse((owner / ".verrun/local").exists())
