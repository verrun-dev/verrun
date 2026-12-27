"""Bind source inventory checks to the particular temporary copy used by a build."""
from contextlib import contextmanager

from ..check import tree_changes
from ..core import read_manifest, require_sources_outside_build_folders
from ..kernel import require


class CandidateTree:
    def __init__(self, work, names, folders):
        self.work = work
        self.names = set(names)
        self.folders = folders
        self.before = read_manifest(work, self.names)[1]
        require_sources_outside_build_folders(self.names, folders)

    def include_generated(self, paths):
        """Only newly generated paths get fresh fingerprints. Keep the original writer inventory."""
        self.before.update(read_manifest(self.work, paths)[1])
        self.names.update(paths)

    def verify(self):
        changed, written = tree_changes(self.work, self.names, self.before, self.folders)
        require(not changed, "Quality command changed candidate files")
        require(not written, "Quality command wrote files outside build outputs")


@contextmanager
def negative_copy(directory, evidence, manifest, edits, folders, make_snapshot):
    """Run only the approved test edits in a separate copy. No candidate implementation is present."""
    negative = directory / "negative"
    make_snapshot(negative, edits)
    names = set(manifest) | set(edits)
    before = read_manifest(negative, names)[1]
    output = evidence / "negative-red"
    output.mkdir()
    yield negative, output
    changed, written = tree_changes(negative, names, before, folders)
    require(not changed and not written, "Negative RED control changed source files")
