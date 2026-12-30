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

    def test_an_empty_stdout_or_invalid_json_fails_even_with_zero_exit(self):
        from types import SimpleNamespace
        from unittest.mock import patch
        from verrun.quality import Quality
        root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        quality = Quality({"quality": {"build_directories": ["target"]}})
        for stdout in ("", "{}", '{"digest":"ok"}'):
            with patch.object(quality, "process", return_value=(SimpleNamespace(code=0, stdout=stdout), {})):
                with self.assertRaisesRegex(Blocked, "missing or changed binary evidence"):
                    quality.check(CHECK, root, root, (root, "21"))

    def test_review_receipt_status_and_final_approval_agree_on_the_same_artifacts(self):
        from types import SimpleNamespace
        from verrun.green_approval import checked_green
        from verrun.verification import jvm_abi
        from verrun.views import binary_checks
        from verrun.workflow_steps.quality_evidence import gate_line
        root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        folder = "green-evidence-one"
        directory = root/folder
        directory.mkdir()
        value = "a"*64
        proof = dict(schema=1, artifacts={role: [value] for role in jvm_abi.ROLES},
                     manifest=value, tools={"java": value, "javap": value}, probes=2, outputs=value,
                     surface=value, facts=4, verifier=jvm_abi.digest(Path(jvm_abi.__file__)))
        proof["digest"] = jvm_abi.fingerprint(proof)
        log = directory/"BINARY-COMPAT.stdout.log"
        log.write_text(json.dumps(proof))
        record = dict(command=CHECK["argv"], gate=CHECK["name"], passed=True, candidate=value,
                      evidence=folder, exit_code=0, binary_evidence=proof, reports={})
        flow = SimpleNamespace(cfg={"quality": {"checks": [CHECK]}}, state=SimpleNamespace(directory=root),
                               integration_coverage=lambda *a, **kw: None, migration_gate=lambda *a: None,
                               task={"production_changed": True},
                               data={"verified_candidate": value, "edits": {}, "gates": [record]})
        checked_green(flow, folder, [record], True)
        self.assertIn(proof["digest"], gate_line([CHECK], record, []))
        self.assertEqual(binary_checks(flow.data)["binary_checks"][CHECK["name"]]["proof"], proof)
        self.assertEqual(binary_checks(dict(flow.data, verified_candidate="b"*64)), {})
        self.assertEqual(binary_checks(dict(flow.data, gates=[record, dict(record, evidence="green-evidence-two",
                                                                          passed=False)])), {})
        log.write_text("{}")
        with self.assertRaises(Blocked):
            checked_green(flow, folder, [record], True)
        log.write_text(json.dumps(proof))
        proof["artifacts"]["candidate"] = ["0"*64]
        with self.assertRaises(Blocked):
            checked_green(flow, folder, [record], True)
        with self.assertRaises(Blocked):
            gate_line([CHECK], record, [])
        with self.assertRaises(Blocked):
            checked_green(flow, folder, [], True)

    def test_the_selected_tool_identity_changes_with_the_disassembler(self):
        from unittest.mock import patch
        from verrun.quality import Quality
        folder = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        (folder/"bin").mkdir()
        (folder/"bin/java").write_bytes(b"unchanged")
        (folder/"bin/javap").write_bytes(b"first")
        cfg = {"quality": {"java_versions": [21], "checks": [CHECK], "red": {"argv": ["python3"]}}}
        with patch("verrun.quality.java_runtimes", return_value={21: (folder, "21")}):
            quality = Quality(cfg)
            before = quality.local_runtime_identity(folder)
            self.assertEqual(before, quality.local_runtime_identity(folder))
            (folder/"bin/javap").write_bytes(b"second")
            self.assertNotEqual(before, quality.local_runtime_identity(folder))
            (folder/"bin/javap").unlink()
            with self.assertRaises(Blocked):
                quality.local_runtime_identity(folder)
            cfg["quality"]["checks"] = [{"name": "BUILD", "argv": ["python3"]}]
            self.assertEqual(quality.local_runtime_identity(folder)[1][21][1], "21")

    def test_later_check_cannot_change_jar_after_the_binary_check(self):
        from unittest.mock import patch
        from verrun.quality import Quality
        quality = Quality({"quality": {}})
        records = [{"passed": True, "binary_evidence": {}}, {"passed": True}]
        with patch.object(quality, "check", side_effect=records), self.assertRaises(Blocked):
            quality.after([CHECK, {"argv": ["other"]}], Path.cwd(), Path.cwd(), (Path.cwd(), "21"))
