"""Recognise redundant questions using the same snapshot contract as refinement."""
import re

from .. import chosen
from ..contract.scope import candidates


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
