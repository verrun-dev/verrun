"""Local release checks, approval comparison, offline packaging and optional activation.

Use tools/port.py from the project root. A switch always tests an export of one commit.
The caller must check CI for that commit before requesting the switch.
"""
from __future__ import annotations

import argparse
import ast
import base64
import csv
import fcntl
import hashlib
import io
import json
import os
from pathlib import Path
import re
import shlex
import subprocess
import sys
import tempfile
import time
import tomllib
import venv
import xml.etree.ElementTree as ET
import zipfile

DEFAULT_INSTALLED = Path.home() / ".local/bin/verrun"
DEFAULT_VENV_ROOT = Path.home() / ".local/share/verrun"


def neutral_env(home: Path) -> dict[str, str]:
    """Build a deterministic environment isolated from personal Git/Python configuration."""
    home.mkdir(parents=True, exist_ok=True)
    xdg = home / ".config"
    xdg.mkdir(parents=True, exist_ok=True)
    env = {
        "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
        "HOME": str(home),
        "XDG_CONFIG_HOME": str(xdg),
        "LANG": "C.UTF-8",
        "LC_ALL": "C.UTF-8",
        "PYTHONNOUSERSITE": "1",
        "PYTHONDONTWRITEBYTECODE": "1",
        "PYTHONUTF8": "1",
        "NO_COLOR": "1",
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_ATTR_NOSYSTEM": "1",
        "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_OPTIONAL_LOCKS": "0",
        "GIT_TERMINAL_PROMPT": "0",
        "TMPDIR": os.environ.get("TMPDIR", "/tmp"),
    }
    for key in ("JAVA_HOME", "MAVEN_HOME"):
        if key in os.environ:
            env[key] = os.environ[key]
    return env


def git(repo: Path, env: dict[str, str], *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", "-c", "core.fsmonitor=false", *args],
        cwd=repo,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )


def resolve_commit(repo: Path, ref: str, env: dict[str, str]) -> str:
    proc = git(repo, env, "rev-parse", "--verify", "--end-of-options", ref + "^{commit}")
    if proc.returncode:
        raise RuntimeError(f"Could not resolve git ref: {ref}")
    return proc.stdout.strip()


def extract_tree(repo: Path, ref: str, dst: Path, env: dict[str, str]) -> str:
    sha = resolve_commit(repo, ref, env)
    dst.mkdir(parents=True, exist_ok=True)
    arch = subprocess.Popen(
        ["git", "-c", "core.fsmonitor=false", "archive", sha],
        cwd=repo,
        env=env,
        stdout=subprocess.PIPE,
    )
    tar = subprocess.run(["tar", "-x", "-C", str(dst)], env=env, stdin=arch.stdout, check=False)
    if arch.stdout:
        arch.stdout.close()
    arch_rc = arch.wait()
    if arch_rc != 0 or tar.returncode != 0:
        raise RuntimeError(f"Failed to extract {ref} ({sha})")
    return sha


# Use each engine's own policy and role documents, as Rules.policy_hash does for
# a project without overrides. Neither probe reads files from a user's project.
_BASIS_PROBE = """
import hashlib, json, tomllib
from verrun import core, metrics, rules

with core.SETTINGS.open("rb") as stream:
    roles = tomllib.load(stream)["roles"]
names = set(core.POLICY_DOCUMENTS) | {role["instructions"] for role in roles.values()}
print(json.dumps({
    "engine_identity": metrics.engine_identity(),
    "guarded": rules.guarded_sources(),
    "prompts": rules.prompt_hashes(),
    "defaults": {name: hashlib.sha256((core.DOCUMENTS / name).read_bytes()).hexdigest() for name in names},
}))
"""


def read_approval_basis_from_src(src_dir: Path, env: dict[str, str]) -> dict:
    code = f"import sys\nsys.path.insert(0, {str(src_dir)!r})\n" + _BASIS_PROBE
    proc = subprocess.run(
        [sys.executable, "-I", "-B", "-c", code],
        env=env,
        capture_output=True,
        text=True,
        check=True,
    )
    return json.loads(proc.stdout)


def read_approval_basis_from_installed(executable: Path, env: dict[str, str]) -> dict | None:
    """Resolve the site-packages verrun package belonging to an installed executable."""
    resolved = executable.resolve()
    py = resolved.parent / "python"
    if not py.is_file():
        return None
    proc = subprocess.run([str(py), "-I", "-B", "-c", _BASIS_PROBE],
                          env=env, capture_output=True, text=True, check=False)
    if proc.returncode != 0:
        return None
    return json.loads(proc.stdout)


def compare_approval_basis(old: dict, new: dict) -> dict:
    def diff_map(a: dict[str, str], b: dict[str, str]) -> dict[str, list[str]]:
        added = sorted(set(b) - set(a))
        removed = sorted(set(a) - set(b))
        changed = sorted(k for k in set(a) & set(b) if a[k] != b[k])
        return {"added": added, "removed": removed, "changed": changed}

    guarded_diff = diff_map(old["guarded"], new["guarded"])
    prompt_diff = diff_map(old["prompts"], new["prompts"])
    defaults_diff = diff_map(old["defaults"], new["defaults"])
    reasons = []
    for key in ("added", "removed", "changed"):
        reasons.extend(f"guarded:{key}:{name}" for name in guarded_diff[key])
        reasons.extend(f"prompt:{key}:{name}" for name in prompt_diff[key])
        reasons.extend(f"default:{key}:{name}" for name in defaults_diff[key])
    reapproval = bool(reasons)
    summary = f"åpne oppgaver må godkjennes på nytt: {'ja' if reapproval else 'nei'}"
    if reapproval and not any(guarded_diff.values()) and not any(prompt_diff.values()):
        summary += " i prosjekter som arver berørte standarddokumenter"
    return {
        "old_engine_identity": old["engine_identity"],
        "new_engine_identity": new["engine_identity"],
        "old_guarded_count": len(old["guarded"]),
        "new_guarded_count": len(new["guarded"]),
        "old_prompt_count": len(old["prompts"]),
        "new_prompt_count": len(new["prompts"]),
        "old_default_count": len(old["defaults"]),
        "new_default_count": len(new["defaults"]),
        "guarded_diff": guarded_diff,
        "prompt_diff": prompt_diff,
        "defaults_diff": defaults_diff,
        "reapproval_required": reapproval,
        "summary_no": summary,
        "reasons": reasons,
    }


def _module_imports(path: Path, cur_pkg: str) -> set[str]:
    parsed = ast.parse(path.read_text(encoding="utf-8"))
    found = set()
    for node in ast.walk(parsed):
        if isinstance(node, ast.Import):
            for alias in node.names:
                found.add(alias.name)
        elif isinstance(node, ast.ImportFrom):
            if node.level:
                parts = cur_pkg.split(".")
                base_parts = parts[:len(parts) - (node.level - 1)] if node.level > 1 else parts
                base = ".".join([*base_parts, *([node.module] if node.module else [])])
            else:
                base = node.module or ""
            if base:
                found.add(base)
            for alias in node.names:
                if alias.name != "*":
                    found.add(f"{base}.{alias.name}" if base else alias.name)
    return found


def affected_test_files(repo: Path, changed_paths: list[str]) -> list[str]:
    """Static AST import graph mapping changed src/ or tests/ files to affected tests/test*.py."""
    src = repo / "src"
    mods: dict[str, Path] = {}
    for p in sorted((src / "verrun").rglob("*.py")):
        name = ".".join(p.relative_to(src).with_suffix("").parts)
        if name.endswith(".__init__"):
            name = name[:-9]
        mods[name] = p

    rev: dict[str, set[str]] = {m: set() for m in mods}
    for mod, path in mods.items():
        pkg = mod if path.name == "__init__.py" else mod.rpartition(".")[0]
        for imp in _module_imports(path, pkg):
            target = imp if imp in mods else imp.rpartition(".")[0]
            if target in mods and target != mod:
                rev[target].add(mod)

    dirty_mods: set[str] = set()
    direct_tests: set[str] = set()
    for rel in changed_paths:
        if rel.startswith("tests/") and rel.endswith(".py") and Path(repo / rel).is_file():
            if Path(rel).name.startswith("test"):
                direct_tests.add(rel)
        elif rel.startswith("src/verrun/") and rel.endswith(".py"):
            name = ".".join(Path(rel).relative_to("src").with_suffix("").parts)
            if name.endswith(".__init__"):
                name = name[:-9]
            if name in mods:
                dirty_mods.add(name)

    impacted_mods = set(dirty_mods)
    stack = list(dirty_mods)
    while stack:
        cur = stack.pop()
        for caller in rev.get(cur, ()):
            if caller not in impacted_mods:
                impacted_mods.add(caller)
                stack.append(caller)

    found = set(direct_tests)
    for tf in sorted((repo / "tests").glob("test*.py")):
        rel = tf.relative_to(repo).as_posix()
        if rel in found:
            continue
        for imp in _module_imports(tf, ""):
            if imp in impacted_mods or imp.rpartition(".")[0] in impacted_mods:
                found.add(rel)
                break
    return sorted(found)


def parse_junit_xml(path: Path) -> dict:
    """Only accept a complete, consistent report in unittest_junit.py's format."""
    root = ET.parse(path).getroot()
    tags = {"tests": "testcase", "failures": "failure", "errors": "error", "skipped": "skipped"}

    def counts(element):
        return {key: sum(1 for _ in element.iter(tag)) for key, tag in tags.items()}

    def consistent(element, actual):
        return all(element.get(key) == str(n) for key, n in actual.items())

    actual = counts(root)
    ok = (root.tag == "testsuites" and actual["tests"] > 0 and consistent(root, actual)
          and not any(actual[key] for key in ("failures", "errors", "skipped"))
          and all(suite.tag == "testsuite" and len(suite) and consistent(suite, counts(suite))
                  and all(case.tag == "testcase" and not len(case) for case in suite)
                  for suite in root))
    non_passing = [
        {"suite": suite.get("name"), "name": case.get("name"), "origin": case.get("origin"), "status": issue.tag}
        for suite in root.findall("testsuite")
        for case in suite.findall("testcase")
        for issue in case if issue.tag in {"failure", "error", "skipped"}
    ]
    return {**actual, "ok": ok, "non_passing_tests": non_passing}


def run_junit(repo: Path, env: dict[str, str], xml_out: Path, args: list[str]) -> dict:
    t0 = time.monotonic()
    cmd = [sys.executable, "-B", "src/verrun/unittest_junit.py", "--output", str(xml_out), *args]
    proc = subprocess.run(cmd, cwd=repo, env=env, capture_output=True, text=True, check=False)
    stats = parse_junit_xml(xml_out) if xml_out.is_file() else {"tests": 0, "failures": 0, "errors": 1, "skipped": 0, "ok": False}
    return {
        "command": cmd,
        "returncode": proc.returncode,
        "seconds": round(time.monotonic() - t0, 2),
        **stats,
        "ok": proc.returncode == 0 and stats["ok"],
        "report": str(xml_out),
    }


def _read_version(src_tree: Path) -> str:
    init_text = (src_tree / "src/verrun/__init__.py").read_text(encoding="utf-8")
    m = re.search(r'^__version__\s*=\s*"([^"]+)"', init_text, re.MULTILINE)
    if not m:
        raise RuntimeError("Could not determine __version__ from src/verrun/__init__.py")
    return m.group(1)


def _record_digest(data: bytes) -> str:
    return "sha256=" + base64.urlsafe_b64encode(hashlib.sha256(data).digest()).rstrip(b"=").decode("ascii")


def build_offline_wheel(src_tree: Path, out_dir: Path) -> dict:
    """Build a deterministic pure-Python PEP 427 wheel using stdlib only (no setuptools/network)."""
    pyproject = tomllib.loads((src_tree / "pyproject.toml").read_text(encoding="utf-8"))
    proj = pyproject["project"]
    name = proj["name"]
    version = _read_version(src_tree)
    dist_name = name.replace("-", "_")
    wheel_name = f"{dist_name}-{version}-py3-none-any.whl"
    dist_info = f"{dist_name}-{version}.dist-info"
    out_dir.mkdir(parents=True, exist_ok=True)
    wheel_path = out_dir / wheel_name

    pkg_root = src_tree / "src/verrun"
    package_files: list[tuple[str, bytes]] = []
    for path in sorted(pkg_root.rglob("*")):
        if not path.is_file() or "__pycache__" in path.parts or path.suffix in {".pyc", ".pyo"}:
            continue
        rel = path.relative_to(src_tree / "src").as_posix()
        rel_pkg = path.relative_to(pkg_root).as_posix()
        if path.suffix == ".py" or rel_pkg.startswith("prompts/") or rel_pkg.startswith("defaults/"):
            package_files.append((rel, path.read_bytes()))

    readme = (src_tree / proj["readme"]).read_text(encoding="utf-8")
    metadata = "\n".join([
        "Metadata-Version: 2.4",
        f"Name: {name}",
        f"Version: {version}",
        f"Summary: {proj['description']}",
        f"Requires-Python: {proj['requires-python']}",
        f"License-Expression: {proj['license']}",
        "Description-Content-Type: text/markdown",
        "",
        readme,
    ]).encode("utf-8")
    wheel_meta = "\n".join([
        "Wheel-Version: 1.0",
        "Generator: verrun-tools-port (stdlib)",
        "Root-Is-Purelib: true",
        "Tag: py3-none-any",
        "",
    ]).encode("utf-8")
    scripts = proj.get("scripts", {})
    entry_points = ("[console_scripts]\n" + "".join(f"{k} = {v}\n" for k, v in scripts.items())).encode("utf-8")
    top_level = b"verrun\n"

    entries: list[tuple[str, bytes]] = list(package_files)
    license_path = src_tree / "LICENSE"
    if license_path.is_file():
        entries.append((f"{dist_info}/licenses/LICENSE", license_path.read_bytes()))
    entries.extend([
        (f"{dist_info}/METADATA", metadata),
        (f"{dist_info}/WHEEL", wheel_meta),
        (f"{dist_info}/entry_points.txt", entry_points),
        (f"{dist_info}/top_level.txt", top_level),
    ])

    rec_buf = io.StringIO()
    writer = csv.writer(rec_buf, lineterminator="\n")
    for arcname, data in entries:
        writer.writerow([arcname, _record_digest(data), str(len(data))])
    writer.writerow([f"{dist_info}/RECORD", "", ""])
    record_bytes = rec_buf.getvalue().encode("utf-8")

    with zipfile.ZipFile(wheel_path, "x", compression=zipfile.ZIP_DEFLATED) as zf:
        for arcname, data in entries:
            zi = zipfile.ZipInfo(arcname, date_time=(1980, 1, 1, 0, 0, 0))
            zi.external_attr = 0o644 << 16
            zf.writestr(zi, data)
        zi = zipfile.ZipInfo(f"{dist_info}/RECORD", date_time=(1980, 1, 1, 0, 0, 0))
        zi.external_attr = 0o644 << 16
        zf.writestr(zi, record_bytes)

    whl_sha = hashlib.sha256(wheel_path.read_bytes()).hexdigest()
    return {
        "wheel_path": str(wheel_path),
        "wheel_name": wheel_name,
        "wheel_bytes": wheel_path.stat().st_size,
        "wheel_sha256": whl_sha,
        "version": version,
        "packaged_files": len(package_files),
        "_expected": {rel: hashlib.sha256(data).hexdigest() for rel, data in package_files},
    }


def verify_wheel_record(wheel_path: Path) -> dict:
    """Validate every digest and byte size listed in a wheel's .dist-info/RECORD."""
    checked = 0
    errors = []
    with zipfile.ZipFile(wheel_path, "r") as zf:
        record_names = [n for n in zf.namelist() if n.endswith(".dist-info/RECORD")]
        if len(record_names) != 1:
            return {"ok": False, "checked": 0, "errors": [f"expected 1 RECORD, found {record_names}"]}
        record_name = record_names[0]
        names = zf.namelist()
        if len(set(names)) != len(names):
            errors.append("duplicate wheel entries")
        rows = list(csv.reader(io.StringIO(zf.read(record_name).decode("utf-8"))))
        if sorted(row[0] for row in rows if row) != sorted(names):
            errors.append("RECORD entries do not match wheel files")
        for row in rows:
            if not row:
                continue
            arcname, digest, size = (row + ["", "", ""])[:3]
            if arcname == record_name:
                continue
            try:
                data = zf.read(arcname)
            except KeyError:
                errors.append(f"missing:{arcname}")
                continue
            if _record_digest(data) != digest:
                errors.append(f"digest_mismatch:{arcname}")
            if str(len(data)) != size:
                errors.append(f"size_mismatch:{arcname}")
            checked += 1
    return {"ok": not errors, "checked": checked, "errors": errors}


def install_and_verify_venv(wheel_info: dict, venv_dir: Path, env: dict[str, str]) -> dict:
    """Install into a new directory only. Never remove an existing installation, even on failure."""
    wheel = Path(wheel_info["wheel_path"]).resolve()
    record_check = verify_wheel_record(wheel)
    if not record_check["ok"] or hashlib.sha256(wheel.read_bytes()).hexdigest() != wheel_info["wheel_sha256"]:
        raise RuntimeError(f"Wheel verification failed: {record_check['errors']}")
    venv_dir = venv_dir.absolute()
    venv_dir.mkdir(mode=0o700, parents=True, exist_ok=False)
    venv.EnvBuilder(with_pip=True, symlinks=True).create(venv_dir)
    py = venv_dir / "bin/python"
    subprocess.run(
        [str(py), "-I", "-m", "pip", "--isolated", "--disable-pip-version-check", "install",
         "--no-index", "--no-deps", "--quiet", str(wheel)],
        env=env, capture_output=True, text=True, check=True,
    )
    site_packages = Path(subprocess.check_output(
        [str(py), "-I", "-B", "-c", "import sysconfig; print(sysconfig.get_paths()['purelib'])"],
        env=env, text=True,
    ).strip())
    bin_verrun = venv_dir / "bin/verrun"
    expected = wheel_info["_expected"]
    actual = {
        path.relative_to(site_packages).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest()
        for path in (site_packages / "verrun").rglob("*")
        if path.is_file() and "__pycache__" not in path.parts
    }
    mismatches = sorted(p for p in expected.keys() | actual.keys() if expected.get(p) != actual.get(p))
    ver_out = subprocess.check_output([str(bin_verrun), "--version"], env=env, text=True).strip()
    basis = read_approval_basis_from_installed(bin_verrun, env)
    return {
        "venv_dir": str(venv_dir),
        "executable": str(bin_verrun),
        "installer_mode": "pip",
        "record_check": record_check,
        "files_checked": len(expected),
        "mismatches": mismatches,
        "version_output": ver_out,
        "engine_identity": basis["engine_identity"] if basis else None,
        "ok": bool(expected) and not mismatches and basis is not None and ver_out == f"verrun {wheel_info['version']}",
    }


def switch_installation(installed: Path, previous: Path, executable: Path) -> None:
    """Serialize with other local installers. Refuse to overwrite a concurrent release or a regular file."""
    lock_dir = DEFAULT_VENV_ROOT if installed == DEFAULT_INSTALLED else installed.parent
    with (lock_dir / ".release.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if not installed.is_symlink() or installed.resolve(strict=True) != previous:
            raise RuntimeError("Installed link changed during verification")
        if not executable.is_file() or not os.access(executable, os.X_OK):
            raise RuntimeError("New executable is unavailable")
        with tempfile.TemporaryDirectory(prefix=".verrun-", dir=installed.parent) as staging:
            link = Path(staging) / "verrun"
            link.symlink_to(executable.resolve(strict=True))
            os.replace(link, installed)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Verify, compare approval basis, package and optionally switch Verrun.")
    parser.add_argument("--repo", type=Path, default=Path.cwd(), help="Target repository root")
    parser.add_argument("--base", default="origin/main", help="Base ref for diff and affected test discovery")
    parser.add_argument("--target-ref", default=None, help="Optional git ref to check instead of working tree")
    parser.add_argument("--compare-ref", default=None, help="Optional git ref to compare approval basis against")
    parser.add_argument("--installed", type=Path, default=DEFAULT_INSTALLED, help="Installed verrun symlink/executable")
    parser.add_argument("--venv-dir", type=Path, default=None, help="Destination venv for built wheel")
    parser.add_argument("--wheel-dir", type=Path, default=None, help="Directory for wheel output")
    parser.add_argument("--skip-tests", action="store_true", help="Skip affected and full test suite")
    parser.add_argument("--skip-full-suite", action="store_true", help="Run affected tests only, skip full suite")
    parser.add_argument("--skip-package", action="store_true", help="Skip wheel build and venv verification")
    parser.add_argument("--switch", action="store_true", help="Explicitly switch the --installed symlink to the new venv")
    parser.add_argument("--output", type=Path, default=None, help="Write JSON result to this file as well as stdout")
    args = parser.parse_args(argv)

    result = {
        "tool": "tools/port.py",
        "repo": str(args.repo.resolve()),
        "base": args.base,
        "target_ref": args.target_ref,
        "compare_ref": args.compare_ref,
        "switch": {"requested": args.switch, "performed": False},
        "ok": False,
    }
    try:
        with tempfile.TemporaryDirectory(prefix="verrun-port-") as tmp:
            run_checks(args, result, Path(tmp).resolve())
        result["ok"] = True
    except (OSError, RuntimeError, subprocess.CalledProcessError, ValueError,
            SyntaxError, ET.ParseError, zipfile.BadZipFile) as error:
        result["error"] = str(error)
        if isinstance(error, subprocess.CalledProcessError) and error.stderr:
            result["stderr"] = error.stderr.strip()

    payload = json.dumps(result, indent=2, ensure_ascii=False) + "\n"
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(payload, encoding="utf-8")
    sys.stdout.write(payload)
    return 0 if result["ok"] else 1


def run_checks(args: argparse.Namespace, result: dict, tmp_path: Path) -> None:
    repo = args.repo.resolve()
    installed = args.installed.absolute()
    previous = installed.resolve() if installed.exists() else None
    if args.switch:
        if args.skip_tests or args.skip_full_suite or args.skip_package:
            raise RuntimeError("--switch requires the full suite and wheel verification")
        if args.compare_ref or args.venv_dir is None:
            raise RuntimeError("--switch requires --venv-dir and comparison with the installed engine")
        if not previous or not installed.is_symlink() or not previous.is_file():
            raise RuntimeError("--switch requires an existing installed symlink")
    if args.venv_dir and os.path.lexists(args.venv_dir):
        raise FileExistsError(f"Refusing to replace existing directory: {args.venv_dir}")

    env = neutral_env(tmp_path / "home")
    result["neutral_env"] = {key: env[key] for key in
                             ("HOME", "XDG_CONFIG_HOME", "GIT_CONFIG_NOSYSTEM", "GIT_ATTR_NOSYSTEM",
                              "GIT_CONFIG_GLOBAL")}
    base_sha = resolve_commit(repo, args.base, env)
    result["dirty_entries"] = []
    if not args.target_ref:
        status = git(repo, env, "status", "--porcelain", "--untracked-files=all")
        status.check_returncode()
        result["dirty_entries"] = status.stdout.splitlines()
        if args.switch and result["dirty_entries"]:
            raise RuntimeError("Refusing to switch from a dirty checkout. Commit first or name --target-ref.")

    # An activation must test and package the same commit, even if a user edits the checkout meanwhile.
    if args.target_ref or args.switch:
        target_tree = tmp_path / "target"
        target_sha = extract_tree(repo, args.target_ref or "HEAD", target_tree, env)
        diff_refs = [base_sha, target_sha]
    else:
        target_tree = repo
        target_sha = resolve_commit(repo, "HEAD", env)
        diff_refs = [base_sha]
    result["target_sha"] = target_sha
    diff = git(repo, env, "diff", "--check", *diff_refs, "--")
    result["git_diff_check"] = {"ok": diff.returncode == 0, "output": (diff.stdout + diff.stderr).strip()}
    diff.check_returncode()
    changes = git(repo, env, "diff", "--name-only", "-z", *diff_refs, "--")
    changes.check_returncode()
    changed = [name for name in changes.stdout.split("\0") if name]
    changed.extend(line[3:] for line in result["dirty_entries"] if line.startswith("?? "))
    result["changed_files"] = changed
    affected = affected_test_files(target_tree, changed)
    result["affected_tests"] = affected

    if not args.skip_tests:
        build_dir = repo / "build"
        if target_tree != repo:
            # Keep reports outside the temporary Git export and separate repeat runs of one commit.
            build_dir.mkdir(parents=True, exist_ok=True)
            build_dir = Path(tempfile.mkdtemp(prefix=f"port-{target_sha[:12]}-", dir=build_dir))
        if affected:
            result["affected_suite"] = run_junit(target_tree, env, build_dir / "port-affected.xml", affected)
            if not result["affected_suite"]["ok"]:
                raise RuntimeError("Affected tests failed")
        else:
            result["affected_suite"] = {"skipped_reason": "no_affected_test_files", "ok": True}
        if not args.skip_full_suite:
            result["full_suite"] = run_junit(target_tree, env, build_dir / "tests.xml",
                                             ["--jobs", "0", "--discover", "tests"])
            if not result["full_suite"]["ok"]:
                raise RuntimeError("Full suite failed")

    new_basis = read_approval_basis_from_src(target_tree / "src", env)
    if args.compare_ref:
        cmp_tree = tmp_path / "compare"
        result["compare_sha"] = extract_tree(repo, args.compare_ref, cmp_tree, env)
        old_basis = read_approval_basis_from_src(cmp_tree / "src", env)
    else:
        result["installed_target"] = str(previous) if previous else None
        old_basis = read_approval_basis_from_installed(previous, env) if previous else None
    if old_basis is None:
        result["approval_basis"] = {"error": "comparison_engine_unavailable", "reapproval_required": None}
        if args.switch:
            raise RuntimeError("Cannot compare against installed engine")
    else:
        result["approval_basis"] = compare_approval_basis(old_basis, new_basis)

    if args.skip_package:
        return
    wheel = build_offline_wheel(target_tree, args.wheel_dir or tmp_path / "wheelhouse")
    venv_dir = args.venv_dir or tmp_path / f"venv-{target_sha[:12]}"
    verified = install_and_verify_venv(wheel, venv_dir, env)
    result["package"] = {**{k: v for k, v in wheel.items() if k != "_expected"}, "venv": verified}
    if not verified["ok"] or verified["engine_identity"] != new_basis["engine_identity"]:
        raise RuntimeError("Installed package differs from the tested engine")
    if previous:
        result["switch"].update(previous_target=str(previous), rollback_command=shlex.join(
            ["ln", "-sfn", str(previous), str(installed)]))
    if args.switch:
        switch_installation(installed, previous, Path(verified["executable"]))
        result["switch"].update(performed=True, new_target=verified["executable"])


if __name__ == "__main__":
    raise SystemExit(main())
