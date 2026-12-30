"""A proposed verrun.toml for a repository init reads: its checks, workspace and classification.

Nothing here runs a command. Init shows all matching proposals to the owner before accepting any one of them.
"""
from pathlib import Path
import re

from .technologies import discover


def recognisers():
    return discover()[0]


def propose(root, names, read, tracked=None):
    """names: the files Git tracks or would track that init may read. read: name -> text or None, never a secret.
    tracked: all the files Git tracks or would track, also those whose content is never read, or None.
    Returns a proposal, or the reason there is none as a sentence that completes "No proposal: ..."."""
    return _proposals(root, names, read, tracked, first=True)


def propose_all(root, names, read, tracked=None):
    """All matching proposals in discovery order, or the same explanation as propose if none matches."""
    return _proposals(root, names, read, tracked, first=False)


def _proposals(root, names, read, tracked, *, first, external=()):
    project = re.sub(r"[^A-Za-z0-9._-]+", "-", Path(root).name).strip("-") or "project"
    reasons = []
    matches = []
    for recognise in (*recognisers(), *external):
        found = recognise(Path(root), names, read, project, tracked)
        if isinstance(found, dict):
            if first:
                return found
            matches.append(found)
        elif isinstance(found, str) and found.strip() and found.isprintable():
            reasons.append(found)
        elif found is not None:
            raise ValueError("Expected a proposal, a reason or None")
    if matches:
        return matches
    if reasons:
        return "; ".join(reasons)
    # Discovery validates every installed technology before its first import.
    from .technologies.python import missing_tests_hint
    return missing_tests_hint(names) or "no installed technology recognises this project's build and tests"
