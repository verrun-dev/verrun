"""Bounded discovery for refinement: which existing files a request is most likely about.

Discovery offers evidence only. Nothing it returns grants read or write access: the refiner justifies the
scope, and validate_refinement and a person decide it.
"""
import math
import os
from pathlib import Path
import re
import shutil
import subprocess
import time

from . import openapi
from .core import Blocked, enumerate_source, git_read, safe_path
from .layer_examples import vertical_examples
from .providers import redact


def _ranked_tests(root, cfg, code, matches, terms):
    """Test files that hold request words in their text, the rarer words counting more."""
    if not any(cfg["file_rules"].category(path) == "test" for path in matches):
        return []
    held = {}
    for path in matches:
        try:
            listed = root / path
            if listed.is_symlink() or not listed.is_file():
                continue
            text = safe_path(root, path).read_text(errors="replace")
        except (Blocked, OSError):
            continue
        held[path] = {term for term in terms if re.search(r"\b" + re.escape(term) + r"\b", text, re.I)}
    frequency = {term: sum(term in words for words in held.values()) for term in terms}
    scored = []
    for path, words in held.items():
        if cfg["file_rules"].category(path) != "test":
            continue
        score = math.fsum(math.log(1 + len(code) / frequency[term]) for term in terms if term in words)
        if score > 0:
            scored.append((-score, path))
    return [path for _, path in sorted(scored)]


def _search_batches(code):
    """Leave room for the environment and the pattern, even with long UTF-8 paths."""
    batch, size = [], 0
    for path in code:
        cost = len(os.fsencode(path)) + 1
        if batch and (size + cost > 64 * 1024 or len(batch) >= 1024):
            yield batch
            batch, size = [], 0
        batch.append(path)
        size += cost
    if batch:
        yield batch


def _search(root, code, pattern):
    deadline = time.monotonic() + 15
    hits = set()
    for batch in _search_batches(code):
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return None
        try:
            result = subprocess.run(["rg", "-il", "-m", "3", "-e", pattern, "--", *batch], cwd=root,
                                    capture_output=True, text=True, timeout=remaining)
        except (OSError, subprocess.TimeoutExpired):
            return None
        if result.returncode not in (0, 1):
            return None
        hits.update(set(batch).intersection(result.stdout.splitlines()))
    return hits


def discovery(root, cfg, task, spec):
    names, _ = enumerate_source(root, cfg)
    contracts = openapi.roots(cfg, names)
    hidden = set(contracts) | openapi.inputs(root, cfg, set(names), contracts)
    code = []
    for path in names:
        if path not in hidden and cfg["file_rules"].is_source(path):
            try:
                safe_path(root, path)
                code.append(path)
            except (Blocked, OSError):
                continue
    terms = list(dict.fromkeys(word.lower() for word in re.findall(r"[A-Za-z][\w-]{2,}", spec)
                              if word.lower() not in {"the", "for", "and", "with", "feature", "support", "request", "http"}))
    terms = terms[:14]
    hits = None
    if terms and code and shutil.which("rg"):
        pattern = "|".join(r"\b" + re.escape(word) + r"\b" for word in terms)
        hits = _search(root, code, pattern)
    matches = hits or set()
    ranked = sorted(code, key=lambda p: (
        -sum(word in Path(p).stem.lower() for word in terms), p not in matches, p))
    candidates = hits if hits is not None else [p for p in code if cfg["file_rules"].category(p) == "test"]
    ranked_tests = _ranked_tests(root, cfg, code, candidates, terms) if terms else []
    paths = ranked[:8]
    if matches or ranked_tests:
        chosen = ranked_tests[:4]
        fill = [p for p in ranked if cfg["file_rules"].category(p) != "test"][:8 - len(chosen)]
        paths = chosen + fill
    excerpts = []
    tracked = {os.fsdecode(p) for p in git_read(root, "ls-files", "-z", "--cached").split(b"\0") if p}
    vertical = vertical_examples(root, cfg, names, spec, tracked)
    if vertical:
        excerpts.append("Vertical examples (untrusted, unapproved)\n" + "\n".join(vertical))
    # Keep the eight excerpt slots. Offer more paths to inspect without granting write access.
    extra = [p for p in ranked_tests[:16] if p not in paths and p.isprintable()
             and len(p.encode()) <= 128 and redact(p) == p]
    if extra:
        excerpts.append("Other matching tests to inspect (unapproved)\n" + "\n".join(extra))
    for path in ["AGENTS.md", "README.md", "CHANGELOG.md", ".verrun/BACKLOG.md", *paths]:
        source = safe_path(root, path)
        if not source.is_file():
            continue
        lines = source.read_text(errors="replace").splitlines()
        if path == ".verrun/BACKLOG.md":
            lines = [line for line in lines if line.startswith("## R")]
        hits = [i for i, line in enumerate(lines)
                if any(re.search(r"\b" + re.escape(term) + r"\b", line, re.I) for term in terms)]
        if hits:
            ranges = sorted({j for i in hits[:3] for j in range(max(0, i-1), min(len(lines), i+2))})
            snippet = "\n".join(f"{j+1}: {lines[j][:240]}" for j in ranges)
            excerpts.append(f"{path}\n{snippet}")
    status = git_read(root, "status", "--short", "--", *paths, "README.md", "CHANGELOG.md").decode().strip()
    history = git_read(root, "log", "-4", "--format=%h %s", "--", *paths).decode().strip() if paths else ""
    delta = git_read(root, "diff", "--no-ext-diff", "--no-textconv", "--unified=1", "HEAD",
                     "--", *paths).decode(errors="replace").splitlines() if paths else []
    delta_excerpt = "\n".join(line[:200] for line in delta[:18])
    contract_paths = contracts[:8]
    for path in contract_paths:
        try:
            excerpts.append(openapi.summary(root, cfg, path))
        except (Blocked, OSError):
            excerpts.append(f"OpenAPI outline unavailable for {path}")
    return paths + contract_paths, redact("\n\n".join([f"Relevant status:\n{status}", f"Recent relevant commits:\n{history}",
                                      f"Working-tree excerpt:\n{delta_excerpt}", *excerpts]))
