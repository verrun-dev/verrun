"""One approved module in a clean private feature clone. Never runs a build."""
from pathlib import Path
import re
import subprocess
import tempfile

from .. import commit, feature_plan
from ..core import Blocked, load_config, require, safe_path, selected
from ..log_safety import read_regular
from ..technologies import _module_scaffold
from ..technologies._feature_requests import SYSTEMS

SETTINGS = ".verrun/verrun.toml"


def _edits(root, scaffold):
    require(feature_plan.valid_scaffold(scaffold) and scaffold["system"] in SYSTEMS,
            "Use a supported build system and one simple lowercase module name")
    module = scaffold["module"]
    require(not root.is_symlink() and all(p.name.casefold() != module for p in root.iterdir()),
            "Module path already exists or is unsafe")
    try:
        tree = commit.tree(root, "HEAD", local_only=True)
        require(all(p.split("/")[0].casefold() != module for p in tree), "Module already exists in HEAD")

        def read(name):
            path = safe_path(root, name)
            require(tree.get(name, (None,))[0] == "100644" and path.stat().st_size <= 512_000,
                    "Scaffolding needs regular tracked build descriptors and settings")
            raw = read_regular(path)
            require(commit.text(root, "hash-object", "--no-filters", "--stdin", data=raw, local_only=True)
                    == tree[name][1], "Commit the build descriptors and settings first")
            return raw.decode()

        changed = _module_scaffold.changes(root, set(tree), read, scaffold, SETTINGS)
        with tempfile.TemporaryDirectory() as folder:
            settings = Path(folder) / "verrun.toml"
            settings.write_bytes(changed[SETTINGS].encode())
            cfg = load_config(settings, include_local=False)
        require(all(selected(cfg, name) for name in changed if name != SETTINGS)
                and any(cfg["file_rules"].writable_test(name) for name in changed),
                "The module is outside the workspace or test rules")
        return changed, cfg
    except _module_scaffold.Unsupported as error:
        raise Blocked(str(error)) from error
    except (OSError, ValueError, KeyError, TypeError, AttributeError, RecursionError, subprocess.SubprocessError) as error:
        raise Blocked(_module_scaffold.INVALID) from error


def preview(root, scaffold):
    """Return the prospective paths and resulting writer rules, without creating the module."""
    edits, cfg = _edits(root, scaffold)
    return tuple(edits), cfg


def validate(root, scaffold):
    """Preview every affected path for the owner without writing to the project."""
    return preview(root, scaffold)[0]


def prepare(clone, scaffold):
    """Apply the explicitly approved module in a clean, isolated clone. Return the new HEAD."""
    require(not clone.is_symlink() and (clone / ".git").is_dir() and not (clone / ".git").is_symlink(),
            "Scaffolding needs an isolated feature clone")

    def git(*args, **kwargs):
        return commit.text(clone, "-c", "core.hooksPath=/dev/null",
                           *args, local_only=True, **kwargs)

    require(re.fullmatch(r"verrun/batch/[0-9a-f]{32}", git("rev-parse", "--abbrev-ref", "HEAD"))
            and Path(git("rev-parse", "--show-toplevel")).resolve() == clone.resolve()
            and not git("remote") and not git("status", "--porcelain", "--untracked-files=all"),
            "Scaffolding needs a clean local feature clone")
    base = git("rev-parse", "HEAD")
    edits, _ = _edits(clone, scaffold)
    attrs = git("check-attr", "-z", "filter", "working-tree-encoding", "ident", "--", *edits)
    require(all(value in {"unspecified", "unset"} for value in attrs.split("\0")[2::3]),
            "The scaffold paths use Git content transformations")
    with tempfile.TemporaryDirectory() as folder:
        index = Path(folder) / "index"
        git("read-tree", base, index=index)
        for name, content in edits.items():
            blob = git("hash-object", "-w", "--no-filters", "--stdin", data=content.encode())
            git("update-index", "--add", "--cacheinfo", f"100644,{blob},{name}", index=index)
        tree = git("write-tree", index=index)
    subject = f"Add {scaffold['system'].capitalize()} module {scaffold['module']}"
    message = "\n".join([subject, "", *commit.credit(clone), ""])
    made = commit.commit_tree(clone, tree, base, message, retry="retry feature preparation", scaffold=True)
    require(commit.holds(clone, made, base, edits), "Unexpected scaffold commit contents")
    git("read-tree", "-m", "-u", base, made)
    try:
        git("update-ref", "HEAD", made, base)
    except BaseException:
        if git("rev-parse", "HEAD") == base:
            git("read-tree", "-m", "-u", made, base)
        raise
    return made
