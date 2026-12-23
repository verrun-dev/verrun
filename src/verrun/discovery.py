"""Bounded discovery for refinement: which existing files a request is most likely about.

Discovery offers evidence only. Nothing it returns grants read or write access: the refiner justifies the
scope, and validate_refinement and a person decide it.

A file is a candidate when its name holds a request word or when it is linked to a file whose name does
(source_links: what such a file imports or names, and what imports or names it). Candidates are ordered by
the request words in the folders above them (a module the request names), then by the request words in the
name, then by the links. The work after the first search is bounded by constants, whatever the size of the
project.
"""
import math
import os
import posixpath
import re
import shutil
import subprocess
import time

from . import openapi, source_links
from .core import Blocked, enumerate_source, git_read, safe_path
from .layer_examples import SETUP_HEADING, setup_notes, shown as _shown, vertical_examples
from .providers import redact

TERMS = 28      # request words that are compared with the names of files and folders
SEARCHED = 14   # the first of them, which are searched for in the text of the files
CORE = 12       # files matching by name whose links are followed
LINKED = 10     # linked files named beyond the eight places
EXCERPT = 600   # characters of one file that are shown as an excerpt
LINKED_HEADING = "Linked files to inspect (unapproved; imports are stated in the source, names are a name match only)"
TESTS_HEADING = "Other matching tests to inspect (unapproved)"
WORD = re.compile(r"[^\W\d_][\w-]{2,}")
TASK_ID = re.compile(r"[FR]\d{3,}")
IGNORED = {"the", "for", "and", "with", "feature", "support", "request", "http"}


def words(text):
    """The words of a name, lower case: order-app, OrderLine and order_line all hold order."""
    text = re.sub(r"([A-Z]+)([A-Z][a-z])", r"\1 \2", re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", text))
    return [word.lower() for word in re.findall(r"[^\W_]+", text)]


def request_terms(spec, limit=None):
    """The words of the request in order of first use. A compound name also gives its parts, so that
    order-app and OrderService both find order. A task ID is no word of the request."""
    terms = []
    for word in WORD.findall(spec):
        if TASK_ID.fullmatch(word):
            continue
        parts = words(word)
        for term in (word.lower(), *(parts if len(parts) > 1 else ())):
            if len(term) >= 3 and term not in IGNORED and term not in terms:
                terms.append(term)
    return terms[:limit or TERMS]


def _plain(word):
    """A word without its plural ending."""
    if word.endswith("ies") and len(word) > 4:
        return word[:-3] + "y"
    return word[:-1] if word.endswith("s") and not word.endswith("ss") and len(word) > 3 else word


def _same(term, word):
    """Whether a request word and a word of a name are the same word: equal but for the plural, or one a
    short ending longer than the other, as refund and refunded. A compound such as order-app is no word."""
    term, word = _plain(term), _plain(word)
    if term == word:
        return True
    short, long = sorted((term, word), key=len)
    return len(short) >= 4 and long.isalnum() and long.startswith(short) and len(long) - len(short) <= 4


class NameScores:
    """How many request words each file has in its name and in the folders above it.

    The words of all names are few compared with the files, so each word and each folder is judged once.
    """

    def __init__(self, terms):
        self.terms = terms
        self._word, self._name, self._folder = {}, {}, {}

    def _matching(self, word):
        if word not in self._word:
            self._word[word] = frozenset(term for term in self.terms if _same(term, word))
        return self._word[word]

    def _held(self, text):
        """The request words one name holds: as one of its words, as the whole name, or, for a word of five
        letters or more, inside a name written without separators, as status in livestatus."""
        if text not in self._name:
            parts = words(text)
            held = set().union(*map(self._matching, parts)) if parts else set()
            lower = text.lower()
            whole = {lower, "".join(parts)}
            self._name[text] = frozenset(held | {term for term in self.terms
                                                 if term in whole or (len(term) >= 5 and term in lower)})
        return self._name[text]

    def name(self, path):
        return len(self._held(source_links.stem(path)))

    def folders(self, path):
        folder = posixpath.dirname(path)
        if folder not in self._folder:
            held = set()
            for part in folder.split("/"):
                held |= self._held(part)
            self._folder[folder] = len(held)
        return self._folder[folder]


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
    frequency = {term: sum(term in found for found in held.values()) for term in terms}
    scored = []
    for path, found in held.items():
        if cfg["file_rules"].category(path) != "test":
            continue
        score = math.fsum(math.log(1 + len(code) / frequency[term]) for term in terms if term in found)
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


def _search(root, code, pattern, *, ignore_case=True):
    deadline = time.monotonic() + 15
    hits = set()
    for batch in _search_batches(code):
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return None
        try:
            result = subprocess.run(["rg", "-il" if ignore_case else "-l", "-m", "3", "-e", pattern, "--", *batch],
                                    cwd=root, capture_output=True, text=True, timeout=remaining)
        except (OSError, subprocess.TimeoutExpired):
            return None
        if result.returncode not in (0, 1):
            return None
        hits.update(set(batch).intersection(result.stdout.splitlines()))
    return hits


def _text(root, path):
    """At most source_links.READ_LIMIT bytes of a regular file as text, or None."""
    try:
        listed = root / path
        if listed.is_symlink() or not listed.is_file():
            return None
        with safe_path(root, path).open("rb") as source:
            return source.read(source_links.READ_LIMIT).decode(errors="replace")
    except (Blocked, OSError):
        return None


def _links(root, cfg, code, core, rank, searching):
    """The links around the files that matched by name: ({(source, target): kind}, [files of the second step])."""
    if not core:
        return {}, []
    index = source_links.stem_index(code)

    def named(names):
        if not searching:
            return None
        return _search(root, code, r"\b(?:" + "|".join(map(re.escape, names)) + r")\b", ignore_case=False)

    return source_links.neighbourhood(core, index, lambda path: _text(root, path), named, rank,
                                      lambda path: cfg["file_rules"].category(path) != "test")


def _excerpt(lines, terms):
    """Up to three lines that hold most request words, each with the line before and after it, within EXCERPT
    characters for one file. The line with most request words is always shown."""
    held = {}
    for number, line in enumerate(lines):
        count = sum(bool(re.search(r"\b" + re.escape(term) + r"\b", line, re.I)) for term in terms)
        if count:
            held[number] = count
    shown, size = set(), 0
    for number in sorted(held, key=lambda number: (-held[number], number))[:3]:
        around = [j for j in range(max(0, number - 1), min(len(lines), number + 2)) if j not in shown]
        cost = sum(len(lines[j][:240]) + 6 for j in around)
        if shown and size + cost > EXCERPT:
            continue
        shown.update(around)
        size += cost
    return "\n".join(f"{j + 1}: {lines[j][:240]}" for j in sorted(shown))


def listed_paths(evidence):
    """The paths discovery names in its lists of leads, in the order of the text. For callers that choose
    what else belongs to a request, such as repository lessons: the lists are leads, never permissions."""
    found = []
    for block in evidence.split("\n\n"):
        lines = block.strip("\n").splitlines()  # the block after an empty excerpt begins with a line break
        if not lines:
            continue
        if lines[0] in (LINKED_HEADING, TESTS_HEADING):
            found += [line.split(" · ", 1)[0] for line in lines[1:]]
        elif lines[0].startswith("Vertical examples"):
            found += [line.split(": ", 1)[1].split(" · ", 1)[0] for line in lines[1:]
                      if ": " in line and not line.startswith("No eligible")]
    return list(dict.fromkeys(found))


def discovery(root, cfg, task, spec):
    names, _ = enumerate_source(root, cfg)
    contracts = openapi.roots(cfg, names)
    hidden = set(contracts) | openapi.inputs(root, cfg, set(names), contracts)
    code = []
    for path in names:
        # A name that cannot stand on a line takes no part: a line break in a file name would write a line of
        # its own into the evidence, as a heading of an excerpt or in the reason of a linked file.
        if path not in hidden and cfg["file_rules"].is_source(path) and _shown(path):
            try:
                safe_path(root, path)
                code.append(path)
            except (Blocked, OSError):
                continue

    def is_test(path):
        return cfg["file_rules"].category(path) == "test"

    terms = request_terms(spec)
    # Comparing names is exact and costs nothing, so every word of the request takes part. A search in the text
    # finds more with every word, and the ranking of the tests it feeds got no better with more words on the
    # tasks of this repository: it keeps to the first words, as before.
    searched = terms[:SEARCHED]
    searching = bool(code and shutil.which("rg"))
    hits = None
    if searched and searching:
        pattern = "|".join(r"\b" + re.escape(word) + r"\b" for word in searched)
        hits = _search(root, code, pattern)
    matches = hits or set()
    candidates = hits if hits is not None else [p for p in code if is_test(p)]
    worded = _ranked_tests(root, cfg, code, candidates, searched) if searched else []
    place = {path: number for number, path in enumerate(worded)}
    scores = NameScores(terms)

    def by_name(path):
        # A folder the request names, such as a module, comes before a second request word in the file name:
        # two modules can hold classes of the same name, and the request says which one it means.
        return -scores.folders(path), -scores.name(path), place.get(path, len(worded)), path not in matches, path

    named = [p for p in code if scores.name(p) and not is_test(p)]
    # Links are followed from the files in the folder the request names, when it names one.
    focus = max((scores.folders(p) for p in named), default=0)
    core = sorted((p for p in named if scores.folders(p) == focus), key=by_name)[:CORE]
    edges, first = _links(root, cfg, code, core, by_name, searching)
    weight = source_links.weights(edges, core, first)
    # Files tied to the request by a name or a link come first. Among the rest only the search tells them apart.
    ranked = sorted(code, key=lambda p: (not (scores.name(p) or weight.get(p)), -scores.folders(p), -scores.name(p),
                                         -weight.get(p, 0), p not in matches, p))
    # A test that names a followed file is tied to the request by the source; one that only holds request
    # words is not. Two places go to linked tests, and the tests ranked by their words keep the rest.
    linked_tests = sorted((p for p in weight if is_test(p)),
                          key=lambda p: (-weight[p], place.get(p, len(worded)), p))
    ranked_tests = list(dict.fromkeys([*linked_tests[:2], *worded]))
    paths = ranked[:8]
    if matches or ranked_tests:
        chosen = ranked_tests[:4]
        fill = [p for p in ranked if not is_test(p)][:8 - len(chosen)]
        paths = chosen + fill
    excerpts = []
    tracked = {os.fsdecode(p) for p in git_read(root, "ls-files", "-z", "--cached").split(b"\0") if p}
    # The request may name the feature in another language than the code. The files it led to name it too.
    led = " ".join(source_links.stem(p) for p in paths if scores.name(p) or weight.get(p))
    vertical = vertical_examples(root, cfg, names, f"{spec}\n{led}", tracked)
    if vertical:
        excerpts.append("Vertical examples (untrusted, unapproved)\n" + "\n".join(vertical))
    if notes := setup_notes(cfg, spec, names):
        excerpts.append(SETUP_HEADING + "\n" + "\n".join(notes))
    followed = [*core, *first]
    leads = [p for p in sorted(weight, key=lambda p: (-weight[p], by_name(p))) if p not in paths and _shown(p)]
    # Half of the lines are kept for tests: a test that names the files a task changes is the one it can break.
    kept = [p for p in leads if is_test(p)][:LINKED // 2]
    linked = [p for p in leads if p in kept or not is_test(p)][:LINKED]
    linked += [p for p in leads if p not in linked][:LINKED - len(linked)]
    if linked:
        excerpts.append(LINKED_HEADING + "\n" + "\n".join(
            f"{p} · {source_links.reasons(p, edges, followed)}" for p in linked))
    # Keep the eight excerpt slots. Offer more paths to inspect without granting write access.
    extra = [p for p in worded[:16] if p not in paths and p not in linked and _shown(p)]
    if extra:
        excerpts.append(TESTS_HEADING + "\n" + "\n".join(extra))
    for path in ["AGENTS.md", "README.md", "CHANGELOG.md", ".verrun/BACKLOG.md", *paths]:
        source = safe_path(root, path)
        if not source.is_file():
            continue
        lines = source.read_text(errors="replace").splitlines()
        if path == ".verrun/BACKLOG.md":
            lines = [line for line in lines if line.startswith("## R")]
        if snippet := _excerpt(lines, searched):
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
