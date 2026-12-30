"""Optional offline check for ordinary, non-modular class paths. Run with python3 -I -B.

No controller imports. A project pins old libraries, consumers and runtime dependencies by hash.
Only the built candidate jars vary between checks. Nothing is resolved or compiled here.
"""
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import zipfile


TOKEN = "{engine_jvm_abi}"
HEX = re.compile("[a-f0-9]{64}")
CLASS = re.compile(r"[a-zA-Z_$][\w$]*(?:\.[a-zA-Z_$][\w$]*)*")
ROLES = ("baseline", "consumers", "runtime", "candidate")


def require(ok, message):
    if not ok:
        raise ValueError(message)


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def fingerprint(data):
    return hashlib.sha256(json.dumps(data, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def distinct(pairs):
    result = dict(pairs)
    require(len(result) == len(pairs), "Duplicate key")
    return result


def regular(root, name):
    require(isinstance(name, str) and re.fullmatch(r"[a-zA-Z0-9_./+-]+", name) and
            not name.startswith("/") and not {"", ".", ".."}.intersection(name.split("/")), "Unsafe input name")
    path = root / name
    require(path.resolve() == path and path.is_file() and path.stat().st_nlink == 1, "Missing or linked input")
    return path


def classes(path):
    with zipfile.ZipFile(path) as jar:
        symbols = set()
        for entry in jar.namelist():
            if entry.upper() == "META-INF/MANIFEST.MF":
                require(jar.getinfo(entry).file_size < 1048576, "Oversized manifest")
                manifest = jar.read(entry).lower().replace(b"\r", b"")
                require(b"class-path:" not in manifest, "Manifest may extend classpath")
            if entry.lower() == "meta-inf/index.list":
                raise ValueError("Indexed classpath unsupported")
            if not entry.endswith(".class") or entry.rsplit("/", 1)[-1] == "module-info.class":
                continue
            require(not entry.startswith("META-INF/versions/"), "Multi-release jars unsupported")
            name = entry[:-6].replace("/", ".")
            if name.rsplit(".", 1)[-1] == "package-info":
                continue
            require(CLASS.fullmatch(name) and name not in symbols, "Invalid or duplicate class")
            symbols.add(name)
        require(symbols, "Empty archive")
        return symbols


def inputs(root, manifest):
    file = regular(root, manifest)
    require(file.stat().st_size <= 65536, "Oversized input")
    raw = file.read_bytes()
    spec = json.loads(raw, object_pairs_hook=distinct)
    require(isinstance(spec, dict) and set(spec) == {*ROLES, "probes"}, "Unexpected manifest")
    groups, hashes, paths = {}, {}, set()
    for role in ROLES:
        names = spec[role]
        require(isinstance(names, list if role == "candidate" else dict) and (names or role == "runtime"),
                "Missing or invalid artifact group")
        symbols, hashes[role] = set(), []
        for name in names:
            path = regular(root, name)
            require(name.endswith(".jar") and name not in paths, "Repeated or invalid jar")
            paths.add(name)
            value = digest(path)
            if role != "candidate":
                require(value == names[name], "Frozen artifact changed")
            elif len(names) > 1:
                require(value not in hashes["baseline"], "Old library may shadow a candidate")
            entries = classes(path)
            require(not symbols.intersection(entries), "Class shadowed inside artifact group")
            symbols.update(entries)
            hashes[role].append(value)
        groups[role] = symbols
    common = groups["consumers"] | groups["runtime"]
    require(not groups["consumers"].intersection(groups["runtime"]) and
            not common.intersection(groups["baseline"] | groups["candidate"]), "Classpath masks a library class")
    probes = spec["probes"]
    require(isinstance(probes, list) and 1 <= len(probes) <= 32, "Missing or excessive probes")
    for item in probes:
        require(isinstance(item, dict) and set(item) == {"main", "expected"} and isinstance(item["main"], str)
                and item["main"] in groups["consumers"] and isinstance(item["expected"], str)
                and item["expected"].strip(), "Invalid consumer or expected output")
    return spec, hashes, hashlib.sha256(raw).hexdigest()


def signatures(text):
    """Keep linkage and access flags, not source spelling, generic bounds or parameter names."""
    facts, owner, member = set(), None, None
    for line in text.splitlines():
        line = re.sub(r"<[^<>]*>", "", line.strip())
        header = re.match(r"(.*?)\b(class|interface|enum|record) ([\w.$]+)", line)
        if header and line.endswith("{"):
            flags, kind, name = header.groups()
            owner = name if "public" in flags.split() else None
            if owner:
                facts.add((owner, kind))
                for flag in ("final", "abstract"):
                    if flag not in flags.split():
                        facts.add((owner, "not " + flag))
            member = None
        elif line == "}":
            owner = member = None
        elif owner and line.startswith(("public ", "protected ")):
            # A constructor has the binary class name where a method has its simple name.
            member = line.split("(", 1)[0].rstrip(";").split()
        elif owner and member and line.startswith("descriptor:"):
            identity = (owner, member[-1], "static" in member, line.split()[-1])
            facts.add(identity)
            if "public" in member:
                facts.add((*identity, "public"))
            for flag in ("final", "abstract"):
                if flag not in member:
                    facts.add((*identity, "not " + flag))
            member = None
    return facts


def toolchain(home=None):
    home = Path(home or os.environ["JAVA_HOME"]).resolve()
    return {tool: home / "bin" / tool for tool in ("java", "javap")}


def tools_hash(tools):
    return {name: digest(path) for name, path in tools.items()}


def run(command):
    env = {k: v for k, v in os.environ.items() if k in ("HOME", "PATH", "TMPDIR", "JAVA_HOME")}
    result = subprocess.run(command, capture_output=True, text=True, encoding="utf-8", errors="replace",
                            stdin=subprocess.DEVNULL, env=env, timeout=45)
    if result.returncode:
        # Never copy arbitrary consumer output into the controller's logs.
        error = re.search(r"\b(?:java\.lang\.)?(\w+(?:Error|Exception))\b", result.stderr)
        raise ValueError(error[1] if error else "Tool or consumer exited unsuccessfully")
    return result.stdout


def inspect_api(tool, files):
    found = set()
    for jar in files:
        names = sorted(classes(Path(jar)))
        for offset in range(0, len(names), 80):
            output = run([tool, "-protected", "-s", "-classpath", jar, *names[offset:offset + 80]])
            found.update(signatures(output))
    return found


def check(root, manifest):
    spec, hashes, source = first = inputs(root, manifest)
    tools = toolchain()
    versions = tools_hash(tools)
    outputs = []
    for role in ("baseline", "candidate"):
        classpath = os.pathsep.join([*spec["consumers"], *spec[role], *spec["runtime"]])
        for probe in spec["probes"]:
            output = run([tools["java"], "-cp", classpath, probe["main"]])
            require(output in (probe["expected"], probe["expected"] + "\n"), "Unexpected consumer output")
            outputs.append(output)
    previous = inspect_api(tools["javap"], spec["baseline"])
    current = inspect_api(tools["javap"], spec["candidate"])
    require(previous, "No exported API in baseline")
    require(not previous - current, f"Removed or changed ABI facts: {len(previous - current)}")
    require(first == inputs(root, manifest) and tools_hash(tools) == versions, "Inputs changed during verification")
    proof = dict(schema=1, artifacts=hashes, manifest=source, tools=versions, probes=len(spec["probes"]),
                 outputs=fingerprint(outputs), surface=fingerprint(sorted(previous)), facts=len(previous),
                 verifier=digest(Path(__file__)))
    return dict(proof, digest=fingerprint(proof))


def valid(proof):
    if not isinstance(proof, dict):
        return False
    data = dict(proof)
    checksum = data.pop("digest", None)
    if set(data) != {"schema", "artifacts", "manifest", "tools", "probes", "outputs", "surface", "facts", "verifier"}:
        return False
    hashes, tools = data["artifacts"], data["tools"]
    return (checksum == fingerprint(data) and data["schema"] == 1 and data["verifier"] == digest(Path(__file__))
            and all(type(data[k]) is int and data[k] > 0 for k in ("probes", "facts"))
            and isinstance(hashes, dict) and set(hashes) == set(ROLES)
            and isinstance(tools, dict) and set(tools) == {"java", "javap"}
            and all(isinstance(hashes[k], list) and (hashes[k] or k == "runtime") for k in ROLES)
            and all(isinstance(s, str) and HEX.fullmatch(s) for s in [
                data["manifest"], data["outputs"], data["surface"], *tools.values(),
                *(value for group in hashes.values() for value in group)]))


def recorded(directory, gate, proof):
    log = directory / (gate + ".stdout.log")
    try:
        return (not log.is_symlink() and log.is_file() and log.stat().st_size <= 65536 and
                json.loads(log.read_bytes(), object_pairs_hook=distinct) == proof)
    except (OSError, ValueError, RecursionError):
        return False


def confirmed_output(root, manifest, stdout, runtime, *, is_output):
    """Return the proof only after re-reading the exact artifacts left by the build."""
    try:
        proof = json.loads(stdout, object_pairs_hook=distinct)
        if runtime and matches(root, manifest, proof, runtime[0]):
            spec = json.loads((root / manifest).read_bytes(), object_pairs_hook=distinct)
            if (all(is_output(path) for path in spec["candidate"])
                    and not any(is_output(path) for path in [manifest, *spec["baseline"],
                                                            *spec["consumers"], *spec["runtime"]])):
                return proof
    except (OSError, KeyError, ValueError, TypeError, RecursionError, zipfile.BadZipFile):
        pass
    return None


def matches(root, manifest, proof, home=None):
    """Recheck an archived proof against the actual artifacts still available to the caller."""
    if not valid(proof):
        return False
    _, hashes, source = inputs(root, manifest)
    return (source == proof["manifest"] and hashes == proof["artifacts"]
            and tools_hash(toolchain(home)) == proof["tools"])


if __name__ == "__main__":
    try:
        if len(sys.argv) == 2:
            print(json.dumps(check(Path.cwd(), sys.argv[1]), sort_keys=True))
        elif len(sys.argv) == 4 and sys.argv[2] == "--verify":
            receipt = json.loads(Path(sys.argv[3]).read_bytes(), object_pairs_hook=distinct)
            require(matches(Path.cwd(), sys.argv[1], receipt), "Evidence no longer matches")
            print("Artifact fingerprints match")
        else:
            raise ValueError("Expected a manifest and optionally --verify PROOF")
    except (OSError, KeyError, ValueError, TypeError, zipfile.BadZipFile, subprocess.TimeoutExpired) as error:
        print(str(error) if type(error) is ValueError else type(error).__name__, file=sys.stderr)
        sys.exit(1)
