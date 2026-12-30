"""Describe build inputs to the refiner. Only intake and the owner can grant access."""
import re

from .. import chosen, discovery
from ..classification import build_descriptor
from ..kernel.config_primitives import build_output, selected
from ..technologies._jvm_coverage import BUILD_PATHS

NAMES = tuple(sorted(BUILD_PATHS))


def candidates(cfg, manifest):
    """Bound lookup by the configured modules, independent of the source tree's size."""
    quality = cfg["quality"]
    for module in ("", *quality.get("modules", ())):
        for name in NAMES:
            path = f"{module}/{name}" if module else name
            if ((manifest.get(path) or {}).get("kind") in {"F", "X"}
                    and build_descriptor(quality, path) and selected(cfg, path)
                    and not build_output(path, quality.get("build_directories", ()))
                    and cfg["file_rules"].category(path) != "test"
                    and discovery.writable_impl_candidate(cfg, path)):
                yield path


def wording(cfg, manifest):
    quality = cfg["quality"]
    names = [name for name in NAMES if build_descriptor(quality, name)]
    if not names:
        return ""
    roots = "the project root" + (" or a configured module root" if quality.get("modules") else "")
    options = f"{', '.join(names)} relative to {roots}"
    if manifest is not None:
        paths = list(candidates(cfg, manifest))
        if not paths:
            return ""
        if len(", ".join(paths).encode()) <= 4096:
            options = ", ".join(paths)
    return (f". Existing build files in the snapshot ({options}) may also go in implementation_files. "
            "Propose required build edits with the source changes for one scope decision. "
            "The controller obtains owner approval after refinement")


def permission_question(cfg, manifest, task_id, request, content):
    """Recognize only a controller permission query. Never resolve product choices or grant access."""
    question = " ".join(" ".join(chosen.section(content)).split()).lstrip("-* ")
    match = re.fullmatch(
        r"(?:Can|May|Will) the controller (?:authorize|allow|permit) ([^?]+?) "
        r"as implementation (?:writes|files)(?: for " + re.escape(task_id) + r")?"
        r"(?: under the same scope approval)?\?", question, re.I)
    if not match:
        return False
    paths = {p.strip("`") for p in re.split(r", (?:and )?| and ", match[1])}
    if not paths <= set(candidates(cfg, manifest)):
        return False
    # Mentions alone are not edit requests. Decline the retry on explicit exclusions.
    clauses = re.split(r"\n|(?<=[.!?])\s+", request)
    edits = re.compile(r"\b(?:edit|change|update|modify|add|remove|endre|oppdater|legg til|fjern)\b", re.I)
    excluded = re.compile(r"\b(?:not|never|don't|without|unchanged|exclude|avoid|ikke|aldri|uten|urørt)\b", re.I)
    for clause in clauses:
        if excluded.search(clause) and any(path in clause for path in paths):
            return False
    # A dependency request can name the modules without spelling out their build file names.
    change = re.compile(r"\b(?:add|update|change|remove) (?:[\w.-]+ ){0,4}dependenc(?:y|ies)\b", re.I)
    dependency = any(change.search(line) and not excluded.search(line) for line in clauses)

    def named(value, text):
        return re.search(r"(?<![\w./-])" + re.escape(value) + r"(?![\w/-]|\.\w)", text)

    return all(any(edits.search(line) and named(path, line) for line in clauses)
               or (dependency and "/" in path and named(path.rsplit("/", 1)[0], request))
               for path in paths)
