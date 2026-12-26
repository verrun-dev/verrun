#!/usr/bin/env python3
"""Én port for sjekk, godkjenningsgrunnlag, pakkebygg og kontrollert motorbytte.

Standardbibliotek alene (Python 3.11+). Ingen nettverkskall, ingen modellkall.
Selve byttet av lenken gjøres bare når --switch oppgis eksplisitt.
"""
from __future__ import annotations

import argparse
import ast
import base64
import csv
import hashlib
import io
import json
import os
from pathlib import Path
import re
import shutil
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


def extract_tree(repo: Path, ref: str, dst: Path, env: dict[str, str]) -> str:
    sha = git(repo, env, "rev-parse", ref).stdout.strip()
    if not sha:
        raise RuntimeError(f"Could not resolve git ref: {ref}")
    dst.mkdir(parents=True, exist_ok=True)
    arch = subprocess.Popen(
        ["git", "-c", "core.fsmonitor=false", "archive", sha],
        cwd=repo,
        env=env,
        stdout=subprocess.PIPE,
    )
    tar = subprocess.run(["tar", "-x", "-C", str(dst)], stdin=arch.stdout, check=False)
    if arch.stdout:
        arch.stdout.close()
    arch_rc = arch.wait()
    if arch_rc != 0 or tar.returncode != 0:
        raise RuntimeError(f"Failed to extract {ref} ({sha})")
    return sha


def read_approval_basis_from_src(src_dir: Path, env: dict[str, str]) -> dict:
    code = (
        "import json, sys\n"
        f"sys.path.insert(0, {str(src_dir)!r})\n"
        "from verrun import metrics, rules\n"
        "print(json.dumps({\n"
        "  'engine_identity': metrics.engine_identity(),\n"
        "  'guarded': rules.guarded_sources(),\n"
        "  'prompts': rules.prompt_hashes(),\n"
        "}))\n"
    )
    proc = subprocess.run(
        [sys.executable, "-B", "-c", code],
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
    code = (
        "import json\n"
        "from verrun import metrics, rules\n"
        "print(json.dumps({\n"
        "  'engine_identity': metrics.engine_identity(),\n"
        "  'guarded': rules.guarded_sources(),\n"
        "  'prompts': rules.prompt_hashes(),\n"
        "}))\n"
    )
    proc = subprocess.run([str(py), "-B", "-c", code], env=env, capture_output=True, text=True, check=False)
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
    reasons = []
    for key in ("added", "removed", "changed"):
        reasons.extend(f"guarded:{key}:{name}" for name in guarded_diff[key])
        reasons.extend(f"prompt:{key}:{name}" for name in prompt_diff[key])
    reapproval = bool(reasons)
    return {
        "old_engine_identity": old["engine_identity"],
        "new_engine_identity": new["engine_identity"],
        "old_guarded_count": len(old["guarded"]),
        "new_guarded_count": len(new["guarded"]),
        "old_prompt_count": len(old["prompts"]),
        "new_prompt_count": len(new["prompts"]),
        "guarded_diff": guarded_diff,
        "prompt_diff": prompt_diff,
        "reapproval_required": reapproval,
        "summary_no": f"åpne oppgaver må godkjennes på nytt: {'ja' if reapproval else 'nei'}",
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
    root = ET.parse(path).getroot()
    tests = failures = errors = skipped = 0
    for suite in root.iter("testsuite"):
        tests += int(suite.attrib.get("tests", 0))
        failures += int(suite.attrib.get("failures", 0))
        errors += int(suite.attrib.get("errors", 0))
        skipped += int(suite.attrib.get("skipped", 0))
    ok = tests > 0 and failures == 0 and errors == 0 and skipped == 0
    return {"tests": tests, "failures": failures, "errors": errors, "skipped": skipped, "ok": ok}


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
        "Content-Type: text/markdown",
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

    with zipfile.ZipFile(wheel_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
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
        rows = list(csv.reader(io.StringIO(zf.read(record_name).decode("utf-8"))))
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
            if digest and _record_digest(data) != digest:
                errors.append(f"digest_mismatch:{arcname}")
            if size and str(len(data)) != size:
                errors.append(f"size_mismatch:{arcname}")
            checked += 1
    return {"ok": not errors, "checked": checked, "errors": errors}


def install_and_verify_venv(wheel_info: dict, venv_dir: Path, env: dict[str, str]) -> dict:
    """Create a clean venv, validate RECORD, install offline via pip when available, and check every file."""
    record_check = verify_wheel_record(Path(wheel_info["wheel_path"]))
    if venv_dir.exists():
        shutil.rmtree(venv_dir)
    installer_mode = "pip"
    try:
        venv.EnvBuilder(with_pip=True, symlinks=True).create(venv_dir)
        py = venv_dir / "bin/python"
        pip_proc = subprocess.run(
            [str(py), "-m", "pip", "install", "--no-index", "--no-deps", "--force-reinstall", "--quiet",
             wheel_info["wheel_path"]],
            env=env, capture_output=True, text=True, check=False,
        )
        if pip_proc.returncode != 0:
            raise RuntimeError(pip_proc.stderr.strip() or pip_proc.stdout.strip())
    except Exception:
        installer_mode = "zipfile_fallback"
        if venv_dir.exists():
            shutil.rmtree(venv_dir)
        venv.EnvBuilder(with_pip=False, symlinks=True).create(venv_dir)
        py = venv_dir / "bin/python"
        site_packages = Path(
            subprocess.check_output(
                [str(py), "-c", "import sysconfig; print(sysconfig.get_paths()['purelib'])"],
                env=env,
                text=True,
            ).strip()
        )
        with zipfile.ZipFile(wheel_info["wheel_path"], "r") as zf:
            zf.extractall(site_packages)
        bin_verrun = venv_dir / "bin/verrun"
        bin_verrun.write_text(
            f"#!{py}\nimport sys\nfrom verrun.main import run\nif __name__ == '__main__':\n    sys.exit(run())\n",
            encoding="utf-8",
        )
        bin_verrun.chmod(0o755)

    site_packages = Path(
        subprocess.check_output(
            [str(py), "-c", "import sysconfig; print(sysconfig.get_paths()['purelib'])"],
            env=env,
            text=True,
        ).strip()
    )
    bin_verrun = venv_dir / "bin/verrun"

    mismatches = []
    expected = wheel_info["_expected"]
    for rel, exp_sha in sorted(expected.items()):
        target = site_packages / rel
        if not target.is_file():
            mismatches.append({"file": rel, "error": "missing"})
        else:
            actual_sha = hashlib.sha256(target.read_bytes()).hexdigest()
            if actual_sha != exp_sha:
                mismatches.append({"file": rel, "error": "sha_mismatch"})

    ver_out = subprocess.check_output([str(bin_verrun), "--version"], env=env, text=True).strip()
    ident_out = subprocess.check_output(
        [str(py), "-B", "-c", "from verrun.metrics import engine_identity; print(engine_identity())"],
        env=env,
        text=True,
    ).strip()
    return {
        "venv_dir": str(venv_dir),
        "executable": str(bin_verrun),
        "installer_mode": installer_mode,
        "record_check": record_check,
        "files_checked": len(expected),
        "mismatches": mismatches,
        "version_output": ver_out,
        "engine_identity": ident_out,
        "ok": record_check["ok"] and len(mismatches) == 0,
    }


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

    repo = args.repo.resolve()
    result: dict = {
        "tool": "tools/port.py",
        "repo": str(repo),
        "base": args.base,
        "target_ref": args.target_ref,
        "compare_ref": args.compare_ref,
        "ok": True,
    }

    with tempfile.TemporaryDirectory(prefix="verrun-port-") as tmp:
        tmp_path = Path(tmp).resolve()
        env = neutral_env(tmp_path / "home")
        result["neutral_env"] = {
            "HOME": env["HOME"],
            "XDG_CONFIG_HOME": env["XDG_CONFIG_HOME"],
            "GIT_CONFIG_NOSYSTEM": env["GIT_CONFIG_NOSYSTEM"],
            "GIT_ATTR_NOSYSTEM": env["GIT_ATTR_NOSYSTEM"],
            "GIT_CONFIG_GLOBAL": env["GIT_CONFIG_GLOBAL"],
        }

        if args.target_ref:
            target_tree = tmp_path / "target"
            target_sha = extract_tree(repo, args.target_ref, target_tree, env)
            result["target_sha"] = target_sha
            diff_check = git(repo, env, "diff", "--check", args.base, target_sha)
            changed_proc = git(repo, env, "diff", "--name-only", args.base, target_sha)
            dirty = []
        else:
            target_tree = repo
            target_sha = git(repo, env, "rev-parse", "HEAD").stdout.strip()
            result["target_sha"] = target_sha
            diff_check = git(repo, env, "diff", "--check")
            changed_proc = git(repo, env, "diff", "--name-only", args.base)
            status_proc = git(repo, env, "status", "--porcelain")
            dirty = [ln for ln in status_proc.stdout.splitlines() if ln.strip()]

        result["git_diff_check"] = {
            "ok": diff_check.returncode == 0,
            "output": (diff_check.stdout + diff_check.stderr).strip(),
        }
        result["dirty_entries"] = dirty
        if not result["git_diff_check"]["ok"]:
            result["ok"] = False

        changed_files = [ln.strip() for ln in changed_proc.stdout.splitlines() if ln.strip()]
        affected = affected_test_files(target_tree, changed_files)
        result["changed_files"] = changed_files
        result["affected_tests"] = affected

        if not args.skip_tests:
            build_dir = target_tree / "build"
            if affected:
                aff_res = run_junit(target_tree, env, build_dir / "port-affected.xml", affected)
                result["affected_suite"] = aff_res
                if not aff_res["ok"]:
                    result["ok"] = False
            else:
                result["affected_suite"] = {"skipped_reason": "no_affected_test_files", "ok": True}

            if not args.skip_full_suite and result["affected_suite"]["ok"]:
                full_res = run_junit(target_tree, env, build_dir / "tests.xml", ["--jobs", "0", "--discover", "tests"])
                result["full_suite"] = full_res
                if not full_res["ok"]:
                    result["ok"] = False

        # Approval basis comparison
        new_basis = read_approval_basis_from_src(target_tree / "src", env)
        if args.compare_ref:
            cmp_tree = tmp_path / "compare"
            cmp_sha = extract_tree(repo, args.compare_ref, cmp_tree, env)
            old_basis = read_approval_basis_from_src(cmp_tree / "src", env)
            result["compare_sha"] = cmp_sha
        elif args.installed.exists():
            old_basis = read_approval_basis_from_installed(args.installed, env)
            result["installed_target"] = str(args.installed.resolve())
        else:
            old_basis = None

        if old_basis is not None:
            result["approval_basis"] = compare_approval_basis(old_basis, new_basis)
        else:
            result["approval_basis"] = {"error": "comparison_engine_unavailable", "reapproval_required": None}

        # Package & verify
        if not args.skip_package:
            wheel_dir = args.wheel_dir or (tmp_path / "wheelhouse")
            wheel_info = build_offline_wheel(target_tree, wheel_dir)
            venv_dir = args.venv_dir or (tmp_path / f"venv-{target_sha[:12]}")
            verify_info = install_and_verify_venv(wheel_info, venv_dir, env)
            wheel_public = {k: v for k, v in wheel_info.items() if k != "_expected"}
            result["package"] = {**wheel_public, "venv": verify_info}
            if not verify_info["ok"]:
                result["ok"] = False

            prev_target = str(args.installed.resolve()) if args.installed.exists() else None
            rollback_cmd = f"ln -sfn {prev_target} {args.installed}" if prev_target else None
            result["switch"] = {
                "requested": args.switch,
                "performed": False,
                "previous_target": prev_target,
                "rollback_command": rollback_cmd,
            }
            if args.switch:
                if not result["ok"]:
                    result["switch"]["refused_reason"] = "checks_or_package_failed"
                elif args.venv_dir is None:
                    result["switch"]["refused_reason"] = "refusing_to_link_temporary_venv_pass_--venv-dir"
                    result["ok"] = False
                else:
                    tmp_link = args.installed.with_name(args.installed.name + ".next")
                    tmp_link.unlink(missing_ok=True)
                    tmp_link.symlink_to(Path(verify_info["executable"]))
                    os.replace(tmp_link, args.installed)
                    result["switch"]["performed"] = True
                    result["switch"]["new_target"] = str(Path(verify_info["executable"]))

    payload = json.dumps(result, indent=2, ensure_ascii=False) + "\n"
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(payload, encoding="utf-8")
    sys.stdout.write(payload)
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
