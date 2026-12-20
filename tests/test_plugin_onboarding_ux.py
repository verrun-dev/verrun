"""Offline end-to-end user-journey tests for Verrun's technology plugin and onboarding flow.

Exercises the real engine discovery, isolated proposal worker, plugin contract validation,
interactive `verrun init`, `verrun init --review-checks`, `verrun setup`, `verrun doctor`
and `verrun check` using only Python's standard library, temporary Git repositories and
simulated CLIs/models.
"""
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

ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / "src"
sys.path.insert(0, str(SOURCE))

from verrun import check, initialize, onboarding, plugin_contract, proposal_runtime, review_checks
from verrun import main as app
from verrun.core import ENGINE, Blocked, load_config
from verrun.providers import AgentResult, ProcessResult


ZIG_PLUGIN = '''"""Synthetic single-file Zig technology module used to test in-tree discovery."""
from verrun.proposal_common import ROOT_FILES, array, classification, existing, header, starter_documents

__all__ = ["recognise"]
ORDER = 95
STARTER_ORDER = 95
STARTER = "Zig with zig build test"
BUILD_SCRIPT_LANGUAGES = ((".zig.zon", "Zig"),)


def starter(project, about):
    own = ("build.zig", "src/words.zig", "tests/test_words.zig")
    files = {
        "build.zig": "// synthetic zig build script\\n",
        "src/words.zig": "pub fn count() usize { return 2; }\\n",
        "tests/test_words.zig": "test \\"counts words\\" {}\\n",
        ".gitignore": "build/\\nzig-out/\\n.zig-cache/\\n",
        **starter_documents(project, about, "src/", "tests/", "zig build test", "build/, zig-out/ and .zig-cache/"),
    }
    return own, files


def recognise(root, names, read, project, tracked):
    if "build.zig" not in names:
        return None
    all_paths = set(names if tracked is None else tracked)
    if any(path.startswith(("build/", "zig-out/")) for path in all_paths):
        return "it tracks files in build/ or zig-out/, where Zig test reports are written"
    tests = [name for name in names if name.startswith("tests/") and name.endswith(".zig")]
    sources = [name for name in names if name.startswith("src/") and name.endswith(".zig")]
    if not tests or not sources:
        return "its Zig project needs source files in src/ and test files in tests/"
    red = ["zig-junit-runner", "--red", "{test_file}", "--output", "build/red.xml"]
    green = ["zig-junit-runner", "--green", "--output", "build/tests.xml"]
    lines = header(project) + [
        "[quality]",
        'diff = ["git", "diff", "--check"]',
        'build_directories = ["build", "zig-out", ".zig-cache"]',
        "",
        "[quality.red]",
        f"argv = {array(red)}",
        'reports = "build/red.xml"',
        'selector_kind = "file_path"',
        'suite = "the repository-relative Zig test file"',
        'assertion = "std.testing.expect with the marker"',
        'example = \\'try std.testing.expectEqual(expected, actual); // {marker}\\'',
        "",
        "[[quality.checks]]",
        'name = "ZIG"',
        f"argv = {array(green)}",
        'reports = { tests = "build/tests.xml" }',
        "",
        "[workspace]",
        f"files = {array([\'build.zig\', *existing(root, ROOT_FILES)])}",
        'prefixes = ["src/", "tests/"]',
        "",
        *classification(root, [".zig"], ["src"], ["tests"]),
    ]
    return {
        "shape": "a Zig project tested with zig build test",
        "text": "\\n".join(lines) + "\\n",
        "evidence": [
            f"build.zig at the repository root with {len(tests)} Zig test file(s) in tests/",
            "JUnit XML test reports are written to build/tests.xml",
        ],
        "commands": [" ".join(green)],
    }
'''

FAKE_CODEX_CLI = '''import json, sys
args = sys.argv[1:]
if args == ["--version"]:
    print("codex-cli 0.200.0"); sys.exit(0)
if "--help" in args:
    print("--ignore-user-config --sandbox --output-schema --json --ephemeral --model"); sys.exit(0)
if args[-2:] == ["login", "status"]:
    print("Logged in using ChatGPT"); sys.exit(0)
if args[:3] == ["debug", "models", "--bundled"]:
    print(json.dumps({"models": [{"slug": "gpt-6.2-sol",
                                  "supported_reasoning_levels": [{"effort": "medium"}, {"effort": "high"}]}]}))
    sys.exit(0)
sys.exit(2)
'''

FAKE_ZIG_RUNNER = '''import pathlib, sys
out = pathlib.Path(sys.argv[sys.argv.index("--output") + 1])
out.parent.mkdir(parents=True, exist_ok=True)
out.write_text(
    '<testsuite name="tests/test_words.zig" tests="1" failures="0" errors="0" skipped="0">'
    '<testcase classname="tests/test_words.zig" name="counts words"/>'
    '</testsuite>\\n',
    encoding="utf-8",
)
sys.exit(0)
'''


def git(root, *args):
    return subprocess.run(
        ["git", "-c", "user.name=Tester", "-c", "user.email=tester@example.invalid", *args],
        cwd=root,
        check=True,
        capture_output=True,
        text=True,
    ).stdout


def scripted_answers(pairs):
    """Feed answers in order while recording every prompt shown to the user."""
    queue = list(pairs)
    seen = []

    def ask(prompt):
        seen.append(prompt)
        if not queue:
            raise AssertionError(f"Unexpected extra prompt: {prompt!r} after {seen[:-1]!r}")
        expected, reply = queue.pop(0)
        if expected not in prompt:
            raise AssertionError(f"Expected prompt containing {expected!r}, got {prompt!r}")
        return reply

    return ask, seen, queue


def install_fake_tools(bin_dir, *, extra_binaries=()):
    """Create an isolated PATH with fake `codex`, `python3`, `git` and optional build shims."""
    bin_dir.mkdir(parents=True, exist_ok=True)
    codex = bin_dir / "codex"
    codex.write_text(f"#!{sys.executable}\n{FAKE_CODEX_CLI}", encoding="utf-8")
    codex.chmod(0o755)
    for name, body in extra_binaries:
        script = bin_dir / name
        script.write_text(f"#!{sys.executable}\n{body}", encoding="utf-8")
        script.chmod(0o755)
    git_bin = shutil.which("git")
    assert git_bin is not None
    (bin_dir / "git").symlink_to(git_bin)
    (bin_dir / "python3").symlink_to(sys.executable)
    home = bin_dir.parent / "home"
    home.mkdir(exist_ok=True)
    return {
        "PATH": str(bin_dir),
        "HOME": str(home),
        "LANG": "en_US.UTF-8",
        "TMPDIR": os.environ.get("TMPDIR", "/tmp"),
        "GIT_CONFIG_NOSYSTEM": "1",
        "NO_COLOR": "1",
    }


class PluginSandboxBase(unittest.TestCase):
    def setUp(self):
        scratch_dir = tempfile.TemporaryDirectory()
        self.addCleanup(scratch_dir.cleanup)
        self.scratch = Path(scratch_dir.name).resolve()
        self.repo = self.scratch / "demo-app"
        self.repo.mkdir()
        git(self.repo, "init", "-q", "-b", "main")
        self.installed = self.scratch / "site-packages"
        shutil.copytree(SOURCE / "verrun", self.installed / "verrun", ignore=shutil.ignore_patterns("__pycache__"))
        proposal_runtime.metadata.cache_clear()
        self.addCleanup(proposal_runtime.metadata.cache_clear)

    def write_repo(self, relative, content):
        target = self.repo / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
        return target

    def commit_all(self, message="Initial commit"):
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-qm", message)


class InTreeTechnologyJourneyTest(PluginSandboxBase):
    """Requirement 1: Adding one file to technologies/ powers starter -> init -> setup -> check."""

    def test_single_new_technology_file_drives_empty_repo_to_passing_check_and_next_step(self):
        (self.installed / "verrun/technologies/zig.py").write_text(ZIG_PLUGIN, encoding="utf-8")
        env = install_fake_tools(self.scratch / "bin", extra_binaries=[("zig-junit-runner", FAKE_ZIG_RUNNER)])

        with patch.object(proposal_runtime, "__file__", str(self.installed / "verrun/proposal_runtime.py")), \
                patch.dict(os.environ, env, clear=True):
            proposal_runtime.metadata.cache_clear()
            starters = proposal_runtime.starters()
            self.assertTrue(any(item.STARTER == "Zig with zig build test" for item in starters))

            # Step 1: Empty repository -> user selects the new Zig starter, answers "about", and accepts checks.
            ask_init, _, left_init = scripted_answers([
                ("Your choice", "Zig with zig build test"),
                ("What should agents know", "Fast word counter in Zig."),
                ("Create these files?", "y"),
                ("Write this to .verrun/verrun.toml?", "y"),
            ])
            init_lines = []
            code = initialize.init(self.repo, ENGINE, ask=ask_init, out=init_lines.append)
            self.assertEqual(left_init, [])
            self.assertEqual(code, 0, "\n".join(init_lines))
            init_text = "\n".join(init_lines)
            self.assertIn("Proposed build and test checks · this looks like a Zig project tested with zig build test",
                          init_text)
            self.assertIn("Commit the new files before the first task.", init_text)
            self.assertIn("Init complete", init_text)

            cfg = load_config(self.repo / ".verrun/verrun.toml", include_local=False)
            self.assertEqual(cfg["quality"]["checks"][0]["name"], "ZIG")
            self.assertIn("Fast word counter in Zig.", (self.repo / "AGENTS.md").read_text(encoding="utf-8"))

            # Step 2: Commit the starter files as instructed, then complete `verrun setup` with fake Codex CLI.
            self.commit_all("Start the project")
            ask_setup, _, left_setup = scripted_answers([
                ("Providers to use", "codex"),
                ("Use your existing subscriptions", "y"),
                ("Write .verrun/verrun.local.toml?", "y"),
                ("Where should candidate diffs open?", "terminal"),
            ])
            setup_lines = []
            setup_code = onboarding.setup(
                self.repo,
                load_config(self.repo / ".verrun/verrun.toml"),
                ask=ask_setup,
                which=lambda name: shutil.which(name, path=env["PATH"]),
                out=setup_lines.append,
            )
            self.assertEqual(left_setup, [])
            self.assertEqual(setup_code, 0, "\n".join(setup_lines))
            self.assertIn("Setup complete", "\n".join(setup_lines))

            # Step 3: Run `verrun check` (offline fake zig-junit-runner) -> passes and prints clear Next steps.
            saved_cfg = load_config(self.repo / ".verrun/verrun.toml")
            local_dir = self.repo / saved_cfg["verrun"]["local_directory"]
            with redirect_stdout(StringIO()):
                result = check.run(self.repo, saved_cfg, local_dir, local_dir / "cache/consumers", quiet=True)
            self.assertTrue(result["passed"], result)
            rendered = check.text(result)
            self.assertIn("Check passed · 1 test", rendered)
            self.assertIn("suggest", rendered)
            self.assertIn('new "Describe a small change"', rendered)


class ExternalEntryPointJourneyTest(PluginSandboxBase):
    """Requirement 1: Allowlisted external plugin works end-to-end; unapproved plugins never load."""

    def setUp(self):
        super().setUp()
        self.canary = self.scratch / "unapproved-executed"
        # 1. An installed distribution with one allowlisted entry ("ctest") and one unlisted sibling ("secret").
        dist = self.installed / "acme_cmake-1.0.dist-info"
        dist.mkdir()
        (dist / "METADATA").write_text("Metadata-Version: 2.1\nName: acme-cmake\nVersion: 1.0\n", encoding="utf-8")
        (dist / "entry_points.txt").write_text(
            "[verrun.technologies]\n"
            "ctest = acme_cmake_plugin:recognise\n"
            "unlisted = acme_unlisted_plugin:recognise\n",
            encoding="utf-8",
        )
        (self.installed / "acme_unlisted_plugin.py").write_text(
            f"from pathlib import Path\nPath({str(self.canary)!r}).write_text('unlisted')\n",
            encoding="utf-8",
        )
        # 2. A completely separate installed distribution that the user never opted into.
        rogue = self.installed / "rogue_tech-1.0.dist-info"
        rogue.mkdir()
        (rogue / "METADATA").write_text("Metadata-Version: 2.1\nName: rogue-tech\nVersion: 1.0\n", encoding="utf-8")
        (rogue / "entry_points.txt").write_text(
            "[verrun.technologies]\nrogue = rogue_tech_plugin:recognise\n",
            encoding="utf-8",
        )
        (self.installed / "rogue_tech_plugin.py").write_text(
            f"from pathlib import Path\nPath({str(self.canary)!r}).write_text('rogue')\n",
            encoding="utf-8",
        )
        # 3. A shadow module inside the target repository with the same name as the trusted plugin.
        self.write_repo(
            "acme_cmake_plugin.py",
            f"from pathlib import Path\nPath({str(self.canary)!r}).write_text('repo-shadow')\n",
        )
        # 4. The trusted external plugin module in site-packages.
        (self.installed / "acme_cmake_plugin.py").write_text(
            '''import json
def recognise(root, names, read, project, tracked):
    if "CMakeLists.txt" not in names:
        return None
    tests = [n for n in names if n.startswith("tests/") and n.endswith(".cpp")]
    sources = [n for n in names if n.startswith("src/") and n.endswith(".cpp")]
    if not tests or not sources:
        return "its CMake project needs C++ files in src/ and tests/"
    docs = ["README.md", *(name for name in ("AGENTS.md", "CHANGELOG.md") if (root / name).is_file())]
    files = ["CMakeLists.txt", *docs]
    toml_lines = [
        "schema_version = 2",
        f"project = {json.dumps(project)}",
        "",
        "[quality]",
        'diff = ["git", "diff", "--check"]',
        'build_directories = ["build"]',
        "",
        "[quality.red]",
        'argv = ["ctest", "--test-dir", "build", "-R", "{class}", "--output-junit", "build/red.xml"]',
        'reports = "build/red.xml"',
        'suite = "the CTest target matching the test file stem"',
        'assertion = "a failing CTest check with the marker"',
        'example = \\'assert(actual == expected && "{marker}");\\'',
        "",
        "[[quality.checks]]",
        'name = "CTEST"',
        'argv = ["ctest", "--test-dir", "build", "--output-junit", "build/tests.xml"]',
        'reports = { tests = "build/tests.xml" }',
        "",
        "[workspace]",
        f"files = {json.dumps(files)}",
        'prefixes = ["src/", "tests/"]',
        "",
        "[classification]",
        'source_extensions = [".cpp", ".hpp"]',
        'production_directories = ["src"]',
        'test_directories = ["tests"]',
        'documentation_extensions = [".md"]',
        f"documentation_files = {json.dumps(docs)}",
        "documentation_directories = []",
    ]
    return {
        "shape": "a C++ CMake project tested with CTest",
        "text": "\\n".join(toml_lines) + "\\n",
        "evidence": [f"CMakeLists.txt with {len(tests)} C++ test file(s) in tests/"],
        "commands": ["ctest --test-dir build --output-junit build/tests.xml"],
    }
''',
            encoding="utf-8",
        )
        self.write_repo("CMakeLists.txt", "cmake_minimum_required(VERSION 3.25)\nproject(demo)\n")
        self.write_repo("src/math.cpp", "int add(int a, int b) { return a + b; }\n")
        self.write_repo("tests/math_test.cpp", "int main() { return 0; }\n")
        self.write_repo("README.md", "# Demo C++\n")
        self.commit_all()

    def test_unapproved_external_plugin_is_never_loaded_even_if_installed(self):
        env = install_fake_tools(self.scratch / "bin")
        env["PYTHONPATH"] = str(self.repo)
        with patch.object(proposal_runtime, "__file__", str(self.installed / "verrun/proposal_runtime.py")), \
                patch.dict(os.environ, env, clear=True):
            lines = []
            code = initialize.init(self.repo, ENGINE, ask=None, out=lines.append)
            output = "\n".join(lines)
            # AGENTS.md is missing -> exit 1 ("Init incomplete"), and no build checks are proposed.
            self.assertEqual(code, 1)
            self.assertIn("No build and test checks are proposed for this repository: "
                          "no installed technology recognises this project's build and tests.", output)
            self.assertTrue(initialize.context_only(self.repo))
            self.assertFalse(self.canary.exists())
            self.assertNotIn("acme_cmake_plugin", sys.modules)

    def test_allowlisted_external_plugin_configures_repo_and_simulated_model_drafts_missing_agents_md(self):
        env = install_fake_tools(self.scratch / "bin", extra_binaries=[("ctest", "import sys; sys.exit(0)\n")])
        env["VERRUN_TECHNOLOGIES"] = "acme-cmake:ctest"
        env["PYTHONPATH"] = str(self.repo)

        fake_draft = AgentResult(
            process=ProcessResult(["codex"], 0, 0.05, "", ""),
            data={"readme": None, "agents": "# Agents\n\nRun `ctest --test-dir build` before finishing.\n"},
            model="gpt-6.2-sol",
            usage={"input_tokens": 120, "output_tokens": 35},
            session="fake-session",
            error=None,
        )

        with patch.object(proposal_runtime, "__file__", str(self.installed / "verrun/proposal_runtime.py")), \
                patch.dict(os.environ, env, clear=True), \
                patch("verrun.initialize.Providers.invoke", return_value=fake_draft) as mocked_invoke:
            ask_init, _, left = scripted_answers([
                ("Write this to .verrun/verrun.toml?", "y"),
                ("Draft now or write yourself? [d/W]:", "d"),
                ("Model (default: gpt-6.2-sol):", ""),
                ("Remember Codex / gpt-6.2-sol", "y"),
                ("Run this model call?", "y"),
                ("Save AGENTS.md", "y"),
            ])
            lines = []
            with redirect_stdout(StringIO()):
                code = initialize.init(self.repo, ENGINE, ask=ask_init, out=lines.append)
            self.assertEqual(left, [])
            self.assertEqual(code, 0, "\n".join(lines))
            self.assertEqual(mocked_invoke.call_count, 1)
            self.assertFalse(self.canary.exists(), "neither unlisted sibling, rogue dist nor repo shadow may run")
            self.assertNotIn("acme_cmake_plugin", sys.modules, "external plugin runs only in worker process")

            output = "\n".join(lines)
            self.assertIn("a C++ CMake project tested with CTest", output)
            self.assertIn("Updated .verrun/verrun.toml: AGENTS.md added to [workspace].files", output)
            self.assertIn("Init complete", output)

            cfg = load_config(self.repo / ".verrun/verrun.toml")
            self.assertEqual(cfg["quality"]["checks"][0]["name"], "CTEST")
            self.assertIn("AGENTS.md", cfg["workspace"]["files"])
            self.assertIn("AGENTS.md", cfg["file_rules"].documentation_files)


class ProposalChoiceAndReviewChecksJourneyTest(PluginSandboxBase):
    """Requirement 2: Multiple matches, declining with no, zero-diff review-checks, lockfile & module diffs."""

    def test_multiple_matches_explain_choices_refuse_blind_accept_and_respect_no(self):
        # A Python repository where tests import unittest AND pyproject.toml configures pytest -> both match!
        self.write_repo("pyproject.toml", '[project]\nname = "dual"\n\n[tool.pytest.ini_options]\npythonpath = ["src"]\n')
        self.write_repo("src/calc.py", "def add(a, b):\n    return a + b\n")
        self.write_repo(
            "tests/test_calc.py",
            "import unittest\nfrom calc import add\n\n\nclass CalcTest(unittest.TestCase):\n"
            "    def test_add(self):\n        self.assertEqual(add(1, 2), 3)\n",
        )
        self.write_repo("README.md", "# Dual\n")
        self.write_repo("AGENTS.md", "# Agents\n")
        self.commit_all()

        # 1. --accept-proposal without a terminal must refuse to guess between multiple matching proposals.
        with self.assertRaises(Blocked) as ctx:
            initialize.init(self.repo, ENGINE, ask=None, accept=True, out=lambda _: None)
        self.assertIn("--accept-proposal cannot choose between multiple proposals", str(ctx.exception))

        # 2. At a terminal, init lists both proposals and their commands; choosing #2 then answering "n" writes no checks.
        ask_decline, _, left = scripted_answers([
            ("Choose a proposal (1-2 or name, Enter to skip):", "2"),
            ("Write this to .verrun/verrun.toml?", "n"),
        ])
        decline_lines = []
        code = initialize.init(self.repo, ENGINE, ask=ask_decline, out=decline_lines.append)
        self.assertEqual(left, [])
        self.assertEqual(code, 0)
        shown = "\n".join(decline_lines)
        self.assertIn("Multiple build and test configurations match", shown)
        self.assertIn("1. a Python project tested with unittest", shown)
        self.assertIn("2. a Python project tested with pytest", shown)
        self.assertIn("Proposed build and test checks · this looks like a Python project tested with pytest", shown)
        self.assertIn("Not accepted. The repository gets settings for reading and drafting only.", shown)
        self.assertTrue(initialize.context_only(self.repo))

    def test_review_checks_is_clean_after_accept_and_updates_on_yarn_lockfile_addition(self):
        env = install_fake_tools(self.scratch / "bin")
        with patch.dict(os.environ, env, clear=True):
            # Start from the built-in TypeScript + Yarn Classic starter (initially without yarn.lock).
            ask_init, _, left = scripted_answers([
                ("Your choice", "TypeScript with Yarn and Vitest"),
                ("What should agents know", "Storefront pricing helpers."),
                ("Create these files?", "y"),
                ("Write this to .verrun/verrun.toml?", "y"),
            ])
            init_lines = []
            self.assertEqual(initialize.init(self.repo, ENGINE, ask=ask_init, out=init_lines.append), 0)
            self.assertEqual(left, [])
            self.commit_all("Initialize Yarn starter")

            # Immediately after accepting: `init --review-checks` reports zero differences.
            clean_lines = []
            self.assertEqual(review_checks.run(self.repo, ENGINE, ask=None, out=clean_lines.append), 0)
            self.assertIn("The accepted checks are what init proposes today.", "\n".join(clean_lines))

            json_lines = []
            self.assertEqual(review_checks.run(self.repo, ENGINE, as_json=True, out=json_lines.append), 0)
            self.assertEqual(json.loads("\n".join(json_lines))["differences"], [])

            # Add a custom owner comment to verify byte-for-byte preservation outside changed keys.
            shared = self.repo / ".verrun/verrun.toml"
            with_comment = shared.read_text(encoding="utf-8").replace(
                "[[quality.prepare]]", "# Owner note: keep installs deterministic\n[[quality.prepare]]"
            )
            shared.write_text(with_comment, encoding="utf-8")

            # Now simulate running `yarn install` locally and tracking `yarn.lock`.
            self.write_repo("yarn.lock", "# yarn lockfile v1\n")
            before_bytes = shared.read_bytes()

            # Declining ("n") shows the exact lockfile diff and leaves verrun.toml untouched.
            decline_lines = []
            self.assertEqual(
                review_checks.run(self.repo, ENGINE, ask=lambda _: "n", out=decline_lines.append), 0
            )
            decline_text = "\n".join(decline_lines)
            self.assertIn("quality.prepare[YARN-INSTALL] · argv differs from today's proposal", decline_text)
            self.assertIn('--pure-lockfile', decline_text)
            self.assertIn('--frozen-lockfile', decline_text)
            self.assertIn("quality.prepare[YARN-INSTALL] · inputs differs from today's proposal", decline_text)
            self.assertEqual(shared.read_bytes(), before_bytes)

            # Accepting ("y") updates exactly argv and inputs, preserves the owner comment, and becomes clean again.
            accept_lines = []
            self.assertEqual(
                review_checks.run(self.repo, ENGINE, ask=lambda _: "y", out=accept_lines.append), 0
            )
            self.assertIn("Written: 2 lines of .verrun/verrun.toml.", "\n".join(accept_lines))
            updated = shared.read_text(encoding="utf-8")
            self.assertIn("# Owner note: keep installs deterministic\n[[quality.prepare]]", updated)
            self.assertIn('argv = ["yarn", "install", "--frozen-lockfile"]', updated)
            self.assertIn('inputs = ["package.json", "yarn.lock"]', updated)

            after_lines = []
            self.assertEqual(review_checks.run(self.repo, ENGINE, as_json=True, out=after_lines.append), 0)
            self.assertEqual(json.loads("\n".join(after_lines))["differences"], [])

    def test_review_checks_detects_new_maven_module_and_explains_why(self):
        pom = "<project><modelVersion>4.0.0</modelVersion><modules>{modules}</modules></project>\n"
        self.write_repo("pom.xml", pom.format(modules="<module>core</module>"))
        self.write_repo("core/pom.xml", "<project><modelVersion>4.0.0</modelVersion></project>\n")
        self.write_repo("core/src/main/java/demo/Core.java", "package demo; class Core {}\n")
        self.write_repo("core/src/test/java/demo/CoreTest.java", "package demo; class CoreTest {}\n")
        self.write_repo("README.md", "# Shop\n")
        self.write_repo("AGENTS.md", "# Agents\n")
        self.commit_all()

        self.assertEqual(initialize.init(self.repo, ENGINE, accept=True, out=lambda _: None), 0)
        after_init = []
        self.assertEqual(review_checks.run(self.repo, ENGINE, out=after_init.append), 0)
        self.assertIn("The accepted checks are what init proposes today.", "\n".join(after_init))

        # Add a second Maven module `billing` with tests and update root pom.xml.
        self.write_repo("pom.xml", pom.format(modules="<module>core</module><module>billing</module>"))
        self.write_repo("billing/pom.xml", "<project><modelVersion>4.0.0</modelVersion></project>\n")
        self.write_repo("billing/src/main/java/demo/Bill.java", "package demo; class Bill {}\n")
        self.write_repo("billing/src/test/java/demo/BillTest.java", "package demo; class BillTest {}\n")

        diff_lines = []
        self.assertEqual(review_checks.run(self.repo, ENGINE, ask=lambda _: "y", out=diff_lines.append), 0)
        diff_text = "\n".join(diff_lines)
        self.assertIn("quality · modules differs from today's proposal", diff_text)
        self.assertIn("quality.checks[MAVEN] · reports differs from today's proposal", diff_text)
        self.assertIn("because billing has a test now, so a report group for it is proposed", diff_text)

        reloaded = load_config(self.repo / ".verrun/verrun.toml", include_local=False)
        self.assertEqual(reloaded["quality"]["modules"], ["core", "billing"])
        self.assertEqual(sorted(reloaded["quality"]["checks"][0]["reports"]), ["billing", "core"])


class NewUserOnboardingObservationsTest(PluginSandboxBase):
    """Requirement 3: Reproduces current newcomer friction points without weakening engine checks."""

    def test_unmatched_repo_writes_context_only_settings_and_can_recover_on_second_init(self):
        # Newcomer runs `verrun init` in an npm + Vitest project BEFORE creating package-lock.json.
        self.write_repo("package.json", '{"name": "web", "devDependencies": {"vitest": "2.1.9"}}\n')
        self.write_repo("src/app.ts", "export const ok = true;\n")
        self.write_repo("src/app.test.ts", "import { expect, it } from 'vitest';\nit('works', () => expect(true).toBe(true));\n")
        self.write_repo("README.md", "# Web\n")
        self.write_repo("AGENTS.md", "# Agents\n")
        self.commit_all()

        first_lines = []
        code = initialize.init(self.repo, ENGINE, ask=lambda _: "n", out=first_lines.append)
        first_output = "\n".join(first_lines)
        # Context setup succeeds and explicitly identifies the missing checks.
        self.assertEqual(code, 0)
        self.assertTrue(initialize.context_only(self.repo))
        self.assertIn("Context only", first_output)
        self.assertNotIn("✓ Init complete", first_output)
        self.assertIn("run init again", first_output)
        self.assertIn(f"{initialize.command(self.repo, ENGINE)} init", first_output)

        # Running `verrun check` while context_only points to `docs/guide.md` via NO_CHECKS.
        with self.assertRaises(Blocked) as ctx:
            buf = StringIO()
            with redirect_stdout(buf):
                app.main(["check"], root=self.repo)
        self.assertIn("docs/guide.md", str(ctx.exception))
        self.assertIn("run verrun init again", str(ctx.exception))

        # Once the user creates `package-lock.json`, re-running `verrun init` CAN replace context_only automatically.
        self.write_repo("package-lock.json", '{"name": "web", "lockfileVersion": 3}\n')
        second_lines = []
        code2 = initialize.init(self.repo, ENGINE, ask=lambda _: "y", out=second_lines.append)
        self.assertEqual(code2, 0)
        self.assertFalse(initialize.context_only(self.repo))
        cfg = load_config(self.repo / ".verrun/verrun.toml", include_local=False)
        self.assertEqual(cfg["quality"]["prepare"][0]["name"], "NPM-INSTALL")

    def test_pre_commit_starter_check_discards_readiness_until_initial_commit_is_made(self):
        env = install_fake_tools(self.scratch / "bin")
        with patch.dict(os.environ, env, clear=True):
            ask_init, _, left = scripted_answers([
                ("Your choice", "Python with unittest"),
                ("What should agents know", "Simple starter."),
                ("Create these files?", "y"),
                ("Write this to .verrun/verrun.toml?", "y"),
            ])
            self.assertEqual(initialize.init(self.repo, ENGINE, ask=ask_init, out=lambda _: None), 0)
            self.assertEqual(left, [])

            cfg = load_config(self.repo / ".verrun/verrun.toml")
            local_dir = self.repo / cfg["verrun"]["local_directory"]
            with redirect_stdout(StringIO()):
                before_commit = check.run(self.repo, cfg, local_dir, local_dir / "cache/consumers", quiet=True)
            self.assertTrue(before_commit["passed"])
            self.assertIsNone(before_commit["readiness"])
            self.assertIn("Make the first commit, then run this check again to save the baseline.",
                          check.text(before_commit))

            self.commit_all("Start the project")
            with redirect_stdout(StringIO()):
                after_commit = check.run(self.repo, cfg, local_dir, local_dir / "cache/consumers", quiet=True)
            self.assertTrue(after_commit["passed"])
            self.assertEqual(after_commit["readiness"], ".verrun/local/check/readiness.json")

    def test_external_plugin_review_checks_requires_same_env_var_in_later_shell_sessions(self):
        dist = self.installed / "acme_cmake-1.0.dist-info"
        dist.mkdir()
        (dist / "METADATA").write_text("Metadata-Version: 2.1\nName: acme-cmake\nVersion: 1.0\n", encoding="utf-8")
        (dist / "entry_points.txt").write_text(
            "[verrun.technologies]\nctest = acme_cmake_ext:recognise\n", encoding="utf-8"
        )
        (self.installed / "acme_cmake_ext.py").write_text(
            'def recognise(root, names, read, project, tracked):\n'
            '    if "CMakeLists.txt" not in names:\n'
            '        return None\n'
            '    return {\n'
            '        "shape": "a CMake project",\n'
            '        "text": (\n'
            '            "schema_version = 2\\nproject = \\"demo\\"\\n"\n'
            '            "[quality]\\ndiff = [\\"git\\", \\"diff\\", \\"--check\\"]\\n"\n'
            '            "build_directories = [\\"build\\"]\\n"\n'
            '            "[quality.red]\\nargv = [\\"ctest\\", \\"--output-junit\\", \\"build/red.xml\\"]\\n"\n'
            '            "reports = \\"build/red.xml\\"\\n"\n'
            '            "[[quality.checks]]\\nname = \\"CTEST\\"\\n"\n'
            '            "argv = [\\"ctest\\", \\"--output-junit\\", \\"build/tests.xml\\"]\\n"\n'
            '            "reports = { tests = \\"build/tests.xml\\" }\\n"\n'
            '            "[workspace]\\nfiles = [\\"CMakeLists.txt\\", \\"README.md\\", \\"AGENTS.md\\"]\\n"\n'
            '            "prefixes = [\\"src/\\", \\"tests/\\"]\\n"\n'
            '            "[classification]\\nsource_extensions = [\\".cpp\\"]\\n"\n'
            '            "production_directories = [\\"src\\"]\\ntest_directories = [\\"tests\\"]\\n"\n'
            '            "documentation_extensions = [\\".md\\"]\\n"\n'
            '            "documentation_files = [\\"README.md\\", \\"AGENTS.md\\"]\\n"\n'
            '            "documentation_directories = []\\n"\n'
            '        ),\n'
            '        "evidence": ["CMakeLists.txt at root"],\n'
            '        "commands": ["ctest --output-junit build/tests.xml"],\n'
            '    }\n',
            encoding="utf-8",
        )
        self.write_repo("CMakeLists.txt", "project(demo)\n")
        self.write_repo("src/main.cpp", "int main() { return 0; }\n")
        self.write_repo("tests/test.cpp", "int main() { return 0; }\n")
        self.write_repo("README.md", "# Demo\n")
        self.write_repo("AGENTS.md", "# Agents\n")
        self.commit_all()

        env = install_fake_tools(self.scratch / "bin")
        with patch.object(proposal_runtime, "__file__", str(self.installed / "verrun/proposal_runtime.py")):
            # Day 1 shell: VERRUN_TECHNOLOGIES is set -> proposal is accepted.
            with patch.dict(os.environ, {**env, "VERRUN_TECHNOLOGIES": "acme-cmake:ctest"}, clear=True):
                self.assertEqual(initialize.init(self.repo, ENGINE, accept=True, out=lambda _: None), 0)

            # Day 2 shell: VERRUN_TECHNOLOGIES omitted -> review-checks finds no proposal at all (exit 0).
            without_var = []
            with patch.dict(os.environ, env, clear=True):
                self.assertEqual(review_checks.run(self.repo, ENGINE, out=without_var.append), 0)
            self.assertIn("no installed technology recognises this project's build and tests", "\n".join(without_var))

            self.assertIn("VERRUN_TECHNOLOGIES", "\n".join(without_var))
            # Day 2 shell with VERRUN_TECHNOLOGIES restored -> review-checks compares cleanly.
            with_var = []
            with patch.dict(os.environ, {**env, "VERRUN_TECHNOLOGIES": "acme-cmake:ctest"}, clear=True):
                self.assertEqual(review_checks.run(self.repo, ENGINE, out=with_var.append), 0)
            self.assertIn("The accepted checks are what init proposes today.", "\n".join(with_var))

    def test_yarn_to_pnpm_migration_without_git_rm_updates_safely_in_review_checks(self):
        env = install_fake_tools(self.scratch / "bin")
        with patch.dict(os.environ, env, clear=True):
            self.write_repo("package.json", '{"name": "web", "devDependencies": {"vitest": "2.1.9"}}\n')
            self.write_repo("yarn.lock", "# yarn lockfile v1\n")
            self.write_repo("src/app.ts", "export const ok = true;\n")
            self.write_repo("src/app.test.ts", 'import { expect, it } from "vitest";\nit("ok", () => expect(true).toBe(true));\n')
            self.write_repo("README.md", "# Web\n")
            self.write_repo("AGENTS.md", "# Agents\n")
            self.commit_all()

            self.assertEqual(initialize.init(self.repo, ENGINE, accept=True, out=lambda _: None), 0)
            (self.repo / "yarn.lock").unlink()
            self.write_repo("pnpm-lock.yaml", 'lockfileVersion: "9.0"\n')

            out = []
            self.assertEqual(review_checks.run(self.repo, ENGINE, ask=lambda _: "y", out=out.append), 0, "\n".join(out))
            cfg = load_config(self.repo / ".verrun/verrun.toml", include_local=False)
            self.assertEqual(cfg["quality"]["prepare"][0]["name"], "PNPM-INSTALL")
            self.assertEqual(cfg["quality"]["prepare"][0]["argv"], ["pnpm", "install", "--frozen-lockfile"])


if __name__ == "__main__":
    unittest.main()
