"""The owner's check and its private inputs, compared with immutable Git objects."""
from dataclasses import dataclass
import os
from pathlib import PurePosixPath
import stat

from . import commit
from .kernel.fs import environment_path


def anchor(path):
    """Even nested scripts in acceptance/ lock the entire directory. A root script stands alone."""
    parts = PurePosixPath(path).parts
    if len(parts) > 1 and parts[0] == "acceptance":
        return parts[0]
    return path.rpartition("/")[0] or path


def ordinary(name, mode):
    return (mode in ("100644", "100755") and not environment_path(name) and "\\" not in name
            and all(p.casefold() not in ("", ".", "..", ".git", ".verrun") for p in name.split("/")))


@dataclass(frozen=True)
class Snapshot:
    anchor: str
    identity: tuple
    entries: dict
    blobs: dict

    def matches(self, root):
        """Check the disk, including ignored names, without following links or opening unexpected files."""
        children = {}
        for name in self.entries:
            parent = name
            while parent != self.anchor:
                if not parent:
                    return False
                parent, _, child = parent.rpartition("/")
                children.setdefault(parent, set()).add(child)
        try:
            directory = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
            try:
                for part in self.anchor.split("/")[:-1]:
                    child = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=directory)
                    os.close(directory)
                    directory = child
                return self._matches(directory, self.anchor, children)
            finally:
                os.close(directory)
        except (OSError, RecursionError):
            return False

    def _matches(self, parent, name, children):
        flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
        if name in children:
            flags |= os.O_DIRECTORY
        descriptor = os.open(name.rpartition("/")[2], flags, dir_fd=parent)
        try:
            if name in children:
                return (set(os.listdir(descriptor)) == children[name]
                        and all(self._matches(descriptor, name + "/" + child, children) for child in children[name]))
            mode, blob = self.entries[name]
            info = os.fstat(descriptor)
            data = self.blobs[blob]
            if (not stat.S_ISREG(info.st_mode) or info.st_size != len(data)
                    or bool(info.st_mode & stat.S_IXUSR) != (mode == "100755")):
                return False
            with os.fdopen(descriptor, "rb", closefd=False) as file:
                return file.read(len(data) + 1) == data
        finally:
            os.close(descriptor)


def snapshot(root, name, identity, entries):
    blobs = commit.contents(root, [blob for _, blob in entries.values()], local_only=True)
    return Snapshot(name, identity, entries, blobs)
