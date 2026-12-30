"""Binary verification contracts. No JDK, provider, repository or build process is used here."""
import hashlib
import json
from pathlib import Path
import sys
import tempfile
import unittest
from zipfile import ZipFile

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from verrun.core import Blocked, engine_argv, quality_checks
from verrun.quality import required


TOKEN = "{engine_jvm_abi}"
CHECK = {"name": "BINARY-COMPAT", "needs": "BUILD", "java": 21, "when": "production",
         "argv": ["python3", "-I", "-B", TOKEN, "compat/spec.json"]}


class BinaryCheck(unittest.TestCase):
    def test_named_gate_is_pinned_and_needs_its_build(self):
        def options(**updates):
            return {"diff": ["git", "diff", "--check"], "build_directories": ["target"],
                    "red": {"argv": ["python3", "{test_file}"], "reports": "target/*.xml"},
                    "require_all_java_versions": True,
                    "checks": [{"name": "BUILD", "argv": ["mvn", "-o", "verify"], "java": 21,
                                "reports": {"main": "target/*.xml"}}, {**CHECK, **updates}]}
        self.assertTrue(Path(engine_argv([TOKEN])[0]).is_file())
        quality_checks(options())
        self.assertFalse(required(CHECK, {"production_changed": False}))
        self.assertTrue(required(CHECK, {"production_changed": True}))
        for key in ("needs", "java"):
            bad = options()
            del bad["checks"][-1][key]
            with self.assertRaises(Blocked):
                quality_checks(bad)
        with self.assertRaises(Blocked):
            quality_checks(options(argv=["echo", TOKEN, "compat/spec.json"]))

    def test_signature_contract_includes_visibility_invocation_and_descriptors(self):
        from verrun.verification.jvm_abi import signatures
        sample = """public class p.Lib {
  public p.Lib(int);
    descriptor: (I)V
  public static java.lang.String value$default(p.Lib, int, java.lang.Object);
    descriptor: (Lp/Lib;ILjava/lang/Object;)Ljava/lang/String;
  protected int read();
    descriptor: ()I
}"""
        before = signatures(sample)
        self.assertTrue(before)
        for change in (sample.replace("static ", ""), sample.replace("()I", "()J"),
                       sample.replace("(I)V", "()V"), sample.replace("public p.", "protected p."),
                       sample.replace("$default", ""), sample.replace("public class", "class")):
            with self.subTest(change=change):
                self.assertTrue(before - signatures(change))
        self.assertFalse(before - signatures(sample.replace("protected int", "public int")))

    def test_changed_artifact_and_shadowing_are_refused(self):
        from verrun.verification.jvm_abi import inputs
        root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        def jar(name, symbol, content):
            with ZipFile(root/name, "w") as file:
                file.writestr(symbol+".class", content)
            return hashlib.sha256((root/name).read_bytes()).hexdigest()
        (root/"target").mkdir()
        spec = {"baseline": {"old.jar": jar("old.jar", "Api", "v1")},
                "consumers": {"client.jar": jar("client.jar", "App", "call")},
                "runtime": {}, "candidate": ["target/lib.jar"], "probes": [{"main": "App", "expected": "ok"}]}
        jar("target/lib.jar", "Api", "v2")
        path = root/"spec.json"
        path.write_text(json.dumps(spec))
        before = inputs(root, "spec.json")
        jar("target/lib.jar", "Api", "tampered")
        self.assertNotEqual(before, inputs(root, "spec.json"))
        for name in ("old.jar", "target/shadow.jar"):
            if name.startswith("target"):
                jar(name, "Api", "v1b")
            path.write_text(json.dumps(dict(spec, candidate=[*spec["candidate"], name])))
            with self.assertRaises(ValueError):
                inputs(root, "spec.json")
        path.write_text(json.dumps(spec))
        jar("client.jar", "App", "recompiled")
        with self.assertRaises(ValueError):
            inputs(root, "spec.json")

    def test_missing_proof_never_passes_on_exit_code_alone(self):
        from verrun.workflow_steps.quality_evidence import gate_line
        record = dict(gate=CHECK["name"], command=CHECK["argv"], passed=True, exit_code=0, reports={})
        with self.assertRaises(Blocked):
            gate_line([CHECK], record, [])
