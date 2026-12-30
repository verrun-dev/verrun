"""Opt-in offline integration trial. Not imported by unittest discovery.

Run from the engine root with JAVA_HOME set to a local JDK 21, mvn and kotlinc on PATH.
Pass an unused output directory. See docs/binary-compatibility.md for prerequisites.
"""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from verrun.verification import jvm_abi
from verrun.core import load_config
from verrun.quality import Quality
from verrun.workflow_steps.quality_evidence import gate_line


PLUGINS = {"clean": "3.4.1", "compiler": "3.13.0", "resources": "3.3.1", "jar": "3.4.2", "surefire": "3.5.2"}
LIB = """package sample;
public class Facade {
  public Facade(int i) {}
  public int value() { return 42; }
  public void unchanged() {}
  public static int answer() { return 42; }
}
"""
GREETER = 'package sample\nclass Greeter { fun greet(name: String = "world") = "Hi " + name }\n'
CASES = {"internal": LIB.replace("return 42;", "return 6 * 7;"),
         "addition": LIB.replace("public int value", "public long extra() { return 1; } public int value"),
         "moved": LIB.replace("return 42;", "return Core.result();"),
         "removed": LIB.replace("value()", "renamed()"),
         "descriptor": LIB.replace("int value()", "long value()"),
         "missing": LIB, "constructor": LIB.replace("Facade(int", "Facade(long"),
         "uninvoked": LIB.replace("public void unchanged() {}", ""),
         "visibility": LIB.replace("public void", "private void"),
         "instance": LIB.replace("static int answer", "int answer"),
         "defaults": LIB}
JAVA = Path(os.environ["JAVA_HOME"]).resolve()
VERIFIER = Path(jvm_abi.__file__).resolve()
KOTLINC = Path(shutil.which("kotlinc")).resolve()
KOTLIN = KOTLINC.parents[1] / "lib/kotlin-stdlib.jar"


def check(ok, message):
    if not ok:
        raise RuntimeError(message)


def write(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def command(folder, *args, ok=True):
    output = subprocess.run(args, stdin=subprocess.DEVNULL, cwd=folder, capture_output=True, text=True, timeout=120)
    if ok and output.returncode:
        raise RuntimeError(f"{args[0]} failed\n{output.stdout[-1800:]}\n{output.stderr[-500:]}")
    return output


def build(home, root, libraries, version):
    modules = "".join(f"<module>{name}</module>" for name in libraries)
    plugins = "".join(f"<plugin><artifactId>maven-{name}-plugin</artifactId><version>{v}</version></plugin>"
                      for name, v in PLUGINS.items())
    parent = f"<groupId>sample</groupId><artifactId>demo</artifactId><version>{version}</version>"
    xml = '<project xmlns="http://maven.apache.org/POM/4.0.0"><modelVersion>4.0.0</modelVersion>'
    write(root/"pom.xml", xml + parent + f"""<packaging>pom</packaging><modules>{modules}</modules>
        <properties><maven.compiler.release>21</maven.compiler.release></properties>
        <build><plugins>{plugins}</plugins></build></project>""")
    for name, body in libraries.items():
        module = root/name
        dependency = "" if name != "moved" else (
            f"<dependencies><dependency><groupId>sample</groupId><artifactId>core</artifactId>"
            f"<version>{version}</version></dependency></dependencies>")
        write(module/"pom.xml", xml + f"<parent>{parent}</parent><artifactId>{name}</artifactId>"
              + dependency + "</project>")
        if name == "core":
            write(module/"src/main/java/sample/Core.java", body)
            continue
        write(module/"src/main/java/sample/Facade.java", body)
        if name != "missing":
            write(module/"src/main/java/sample/Token.java", "package sample; public class Token {}")
        # Compile the small Kotlin API once per distinct definition, package it with each Java variant.
        kotlin = home / ("no-default" if name == "defaults" else "standard")
        if not kotlin.exists():
            text = GREETER.replace(' = "world"', '') if name == "defaults" else GREETER
            write(kotlin/"Greeter.kt", text)
            command(kotlin, KOTLINC, "Greeter.kt", "-d", "classes")
        shutil.copytree(kotlin/"classes", module/"target/classes")
    check(not (home/"repo").is_symlink(), "unsafe repository")
    args = ["mvn", "-o", "-B", "-ntp", "-Dmaven.test.skip=true", f"-Dmaven.repo.local={home}/repo",
            f"-Dmaven.repo.local.tail={Path.home()}/.m2/repository", "package"]
    log = command(root, *args)
    write(home/f"maven-{version}.log", log.stdout)
    return {name: root/name/f"target/{name}-{version}.jar" for name in libraries}


def consumers(home, baseline):
    folder = home/"frozen"
    folder.mkdir()
    write(folder/"JavaClient.java", """import sample.Facade;
public class JavaClient {
  public static void main(String[] args) {
    new sample.Token();
    System.out.println(new Facade(1).value() + Facade.answer());
  }
}""")
    write(folder/"KotlinClient.kt", 'fun main() { println(sample.Greeter().greet()) }\n')
    command(folder, JAVA/"bin/javac", "-proc:none", "-cp", baseline, "-d", "classes", "JavaClient.java")
    command(folder, KOTLINC, "KotlinClient.kt", "-cp", baseline, "-d", "classes")
    command(folder, JAVA/"bin/jar", "cf", "clients.jar", "-C", "classes", ".")
    shutil.copyfile(KOTLIN, folder/"stdlib.jar")
    return folder/"clients.jar"


def trial(home):
    home.mkdir(mode=0o700, parents=True, exist_ok=False)
    start = time.monotonic()
    package = build(home, home/"baseline", {"lib": LIB}, "1.0")["lib"]
    old = shutil.copyfile(package, home/"pinned-library-1.0.jar")
    clients = consumers(home, old)
    def frozen(file):
        return {str(file.relative_to(home)): jvm_abi.digest(file)}
    original = frozen(clients)
    variants = {"core": "package sample; public class Core { public static int result() {return 42;} }", **CASES}
    jars = build(home, home/"new", variants, "2.0")
    print(f"Built v1, frozen clients and v2 in {time.monotonic()-start:.3f}s", flush=True)
    results = {}

    def case(name, paths, expected):
        spec = {"baseline": frozen(old), "consumers": original, "runtime": frozen(home/"frozen/stdlib.jar"),
                "candidate": [str(j.relative_to(home)) for j in paths],
                "probes": [{"main": "JavaClient", "expected": "84"},
                           {"main": "KotlinClientKt", "expected": "Hi world"}]}
        write(home/(name+".json"), json.dumps(spec, indent=2))
        then = time.monotonic()
        done = command(home, sys.executable, "-I", "-B", VERIFIER, name+".json", ok=False)
        elapsed = round(time.monotonic()-then, 3)
        write(home/(name+".out"), done.stdout or done.stderr)
        if expected == "pass":
            check(done.returncode == 0 and jvm_abi.valid(json.loads(done.stdout)), name + done.stderr)
        else:
            check(done.returncode != 0 and expected in done.stderr, name + ": " + done.stderr)
        results[name] = {"seconds": elapsed, "exit": done.returncode, "result": done.stderr.strip() or "PASS"}
        print(name, results[name], flush=True)

    for name in ("internal", "addition"):
        case(name, [jars[name]], "pass")
    case("moved", [jars["moved"], jars["core"]], "pass")
    for name in ("removed", "descriptor", "constructor", "defaults"):
        case(name, [jars[name]], "NoSuchMethodError")
    case("missing", [jars["missing"]], "NoClassDefFoundError")
    case("transitive", [jars["moved"]], "NoClassDefFoundError")
    for name in ("uninvoked", "visibility"):
        case(name, [jars[name]], "Removed or changed ABI")
    case("instance", [jars["instance"]], "IncompatibleClassChangeError")
    case("shadow", [old, jars["removed"]], "Repeated or invalid jar")
    case("shadow-copy", [shutil.copyfile(old, home/"copy.jar"), jars["removed"]], "Old library")
    verify = [sys.executable, "-I", "-B", VERIFIER, "moved.json", "--verify", "moved.out"]
    command(home, *verify)
    before = jars["moved"].read_bytes()
    try:
        jars["moved"].write_bytes(jars["addition"].read_bytes())
        stale = command(home, *verify, ok=False)
        check(stale.returncode and "no longer matches" in stale.stderr, "stale proof accepted")
        results["changed"] = {"exit": stale.returncode, "result": stale.stderr.strip()}
    finally:
        jars["moved"].write_bytes(before)
    check(frozen(clients) == original, "the consumers changed")
    write(home/"results.json", json.dumps(results, indent=2))
    real_gate(home)


def real_gate(home):
    cfg = load_config(ROOT/"tests/fixtures/maven-project/.verrun/verrun.toml")
    checks = cfg["quality"]["checks"]
    gate = {"name": "BINARY-COMPAT", "java": 21, "when": "production", "needs": checks[0]["name"],
            "argv": ["python3", "-I", "-B", jvm_abi.TOKEN, "moved.json"]}
    checks[1:] = [gate]
    root = home/"evidence"
    root.mkdir(exist_ok=True)
    measurement = Quality(cfg).check(gate, home, root, (JAVA, "21"))
    check(measurement["passed"], str(measurement))
    check(jvm_abi.recorded(root, gate["name"], measurement["binary_evidence"]), "missing evidence")
    print(gate_line(checks, measurement, []), flush=True)
    write(root/"gate.json", json.dumps(measurement, indent=2))


if __name__ == "__main__":
    trial(Path(sys.argv[1]).resolve())
