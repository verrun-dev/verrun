"""Layer 0 stdlib-only primitives for Verrun.

Modules in verrun.kernel import nothing outside verrun.kernel and the Python standard library.
"""
from .config_primitives import (BUILD_TOOLS, ENGINE, ENGINE_FILES, INTERRUPTED, build_entry, build_output,
                                check_programs, derived_owner, selected, strings)
from .errors import Blocked, VerrunError, require
from .fs import atomic_write, relative_path, safe_path, write_json
from .git import GIT_SYSTEM_OFF, git_environment, git_read
from .hashing import json_sha, now, sha

__all__ = [
    "BUILD_TOOLS",
    "Blocked",
    "ENGINE",
    "ENGINE_FILES",
    "GIT_SYSTEM_OFF",
    "INTERRUPTED",
    "VerrunError",
    "atomic_write",
    "build_entry",
    "build_output",
    "check_programs",
    "derived_owner",
    "git_environment",
    "git_read",
    "json_sha",
    "now",
    "relative_path",
    "require",
    "safe_path",
    "selected",
    "sha",
    "strings",
    "write_json",
]
