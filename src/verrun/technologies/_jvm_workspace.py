"""Maven options may change a build even when pom.xml is identical."""
from pathlib import PurePosixPath


OPTIONS = ".mvn/maven.config"


def options_warning(root, setup):
    """Check presence only. Options may include credentials or load code."""
    checks = setup.get("quality", {}).get("checks", [])
    if not any(c.get("argv") and PurePosixPath(c["argv"][0]).name in {"mvn", "mvnw"} for c in checks):
        return None
    path = root / OPTIONS
    if path.parent.is_symlink() or path.is_symlink():
        return f"Check {OPTIONS} by hand. Verrun cannot include Maven options through a symbolic link."
    workspace = setup.get("workspace", {})
    if (not path.is_file() or OPTIONS in workspace.get("files", [])
            or any(OPTIONS.startswith(prefix) for prefix in workspace.get("prefixes", []))):
        return None
    return (f"{OPTIONS} is outside the build copy. Maven options such as offline mode and properties "
            "may differ. Review the file for credentials and build instructions before adding this "
            "file alone to [workspace].files in .verrun/verrun.toml.")


def options_removal_warning(item):
    """A generated workspace must never silently remove an owner's Maven options."""
    if item["table"] != "workspace" or item["key"] not in {"files", "prefixes"}:
        return None
    entry = OPTIONS if item["key"] == "files" else ".mvn/"
    if entry in (item["accepted"] or []) and entry not in (item["today"] or []):
        return "the proposal would remove your Maven options. Keep .mvn/maven.config in the build copy"
    return None


def offline_builder(programs, cache_env):
    """Select the offline distribution and its launcher from the project's build tools."""
    if "mvn" in programs:
        if cache_env != "MAVEN_REPO_LOCAL":
            raise ValueError("Isolated Maven needs the MAVEN_REPO_LOCAL cache setting")
        return "maven", "mvn"
    return None, None
