"""A proposed verrun.toml for a repository init reads: its checks, workspace and classification.

Nothing here runs a command. A proposal is text with the evidence for each part, shown to the owner, and it
becomes the project's settings only when the owner says yes at a terminal. Three shapes are recognised: a Maven
project, a Gradle project of Java or Kotlin on the JVM that has the Gradle wrapper, and a Python project tested
with unittest. Anything else gets no proposal, and init keeps the settings that only let Verrun read the
repository.
"""
from pathlib import Path
import re

from . import proposal_gradle, proposal_maven, proposal_python

# One function per technology, listed by hand and tried in this order: the first dict wins. Nothing is scanned or
# imported by name. Gradle last: a repository that got a Maven or Python proposal before Gradle was read still
# gets it. How to add one: docs/TECHNOLOGIES.md.
TECHNOLOGIES = (proposal_maven.recognise, proposal_python.recognise, proposal_gradle.recognise)


def propose(root, names, read, tracked=None):
    """names: the files Git tracks or would track that init may read. read: name -> text or None, never a secret.
    tracked: all the files Git tracks or would track, also those whose content is never read, or None.
    Returns a proposal, or the reason there is none as a sentence that completes "No proposal: ..."."""
    project = re.sub(r"[^A-Za-z0-9._-]+", "-", Path(root).name).strip("-") or "project"
    reasons = []
    for recognise in TECHNOLOGIES:
        found = recognise(Path(root), names, read, project, tracked)
        if isinstance(found, dict):
            return found
        if found:
            reasons.append(found)
    return "; ".join(reasons) or ("it is neither a Maven project, a Gradle project with the wrapper, nor a Python "
                                  "project tested with unittest")
