"""Gradle must identify the changed source and a single production compile task."""
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from verrun.build_profiles import build_profile

ROOT = Path("/tmp/shop")
JAVA = "services/orders/src/main/java/shop/Order.java"
KOTLIN = "services/orders/src/main/kotlin/shop/Rate.kt"
JAVAC = f"""{ROOT / JAVA}:1: error: cannot find symbol
public class Order {{ int f() {{ return missing; }} }}
                                       ^
  symbol: variable missing
  location: class Order
1 error"""
KOTLINC = f"e: file://{ROOT / KOTLIN}:1:47 Unresolved reference 'missing'."
WORK = "org.jetbrains.kotlin.compilerRunner.btapi.BuildToolsApiCompilationWork"


def failure(language, diagnostics, detail):
    task = f":services:orders:compile{language}"
    return [f"> Task {task} FAILED\n1 actionable task: 1 executed\n", f"""{diagnostics}

FAILURE: Build failed with an exception.

* What went wrong:
Execution failed for task '{task}' (registered by plugin 'some.plugin').
{detail}

* Try:
> Run with --stacktrace option to get the stack trace.

BUILD FAILED in 5s
"""]


J = failure("Java", JAVAC, "> Compilation failed; see the compiler output below.\n" + JAVAC)
K = failure("Kotlin", KOTLINC, f"> A failure occurred while executing {WORK}\n   > Compilation error. See log for more details")


class GradleCompileTest(unittest.TestCase):
    profile = build_profile(["./gradlew", "check"])

    def test_production_file_and_location(self):
        for streams, source in ((J, JAVA), (K, KOTLIN)):
            with self.subTest(source=source):
                self.assertTrue(self.profile.production_compile_failure(streams, ROOT, [source]))
                self.assertIn(source, self.profile.summary(streams, 1)[0])
                self.assertFalse(self.profile.production_compile_failure(streams, ROOT, []))
                self.assertFalse(self.profile.production_compile_failure(streams, ROOT / "elsewhere", [source]))

    def test_wrong_module_test_task_and_wrong_source(self):
        for streams, source in ((J, JAVA), (K, KOTLIN)):
            for old, new in ((":orders:", ":billing:"), (":compile", ":compileTest"),
                             ("/main/", "/test/"), ("shop/", "unrelated/")):
                changed = [line.replace(old, new) for line in streams]
                with self.subTest(source=source, change=new):
                    self.assertFalse(self.profile.production_compile_failure(changed, ROOT, [source]))

    def test_incomplete_or_mixed_build_is_not_a_correction(self):
        for out, err in (K, J):
            extra = "e: file:///tmp/other/Bad.kt:1:1 Unresolved reference 'other'.\n"
            for streams in ([out, err.split("* Try:")[0]], [out, err + "worker lost"],
                            [out, extra + err], [out + extra, err], [out, err + err],
                            [out, "worker lost\n" + err], [out + "> Task :test FAILED\n", err],
                            [out, err.replace(":orders:", ":billing:")], ["", err],
                            [out, err.replace("Run with", "Could not resolve")]):
                with self.subTest(streams=streams):
                    self.assertFalse(self.profile.production_compile_failure(streams, ROOT, [JAVA, KOTLIN]))

    def test_do_not_trust_abbreviated_java_diagnostics(self):
        out, err = J
        for text in (err.replace("1 error", "2 errors"), err.replace(JAVAC, "", 1),
                     err.replace("cannot find symbol", "internal error", 1)):
            self.assertFalse(self.profile.production_compile_failure([out, text], ROOT, [JAVA]))
