"""JVM workspace inputs and requirements for isolated builds."""
from dataclasses import dataclass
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


@dataclass(frozen=True)
class OfflineBuild:
    directory: str | None = None
    launcher: str | None = None
    home_variable: str | None = None
    # Each source is a separate directory directly under the operator's tool root.
    copies: tuple[tuple[str, str], ...] = ()

    # Only a direct launcher with an approved project cache can opt into local discovery.
    home_variables: tuple[str, ...] = ()

    def offline_command(self, argv):
        """Add client options only to a recognized Gradle launcher, before the first task."""
        if not self.copies or not (prefix := gradle_prefix(argv)):
            return None
        flags = [arg for arg in ("--offline", "--no-daemon") if arg not in argv[prefix:]]
        return [*argv[:prefix], *flags, *argv[prefix:]]


def offline_builder(programs, options):
    """Keep wrapper selection intact. Never silently replace a project launcher."""
    cache_env = options.get("cache_env")
    launchers = list(gradle_launchers(options))
    if launchers:
        if "mvn" in programs or cache_env not in (None, "GRADLE_USER_HOME"):
            raise ValueError("Isolated Gradle needs a dedicated GRADLE_USER_HOME")
        copies = (("gradle-modules", "caches/modules-2"),)
        if any(argv[0] != "gradle" for argv in launchers):
            copies += (("gradle-dists", "wrapper/dists"),)
        installed = "gradle" in programs
        return OfflineBuild("gradle" if installed else None, "gradle" if installed else None,
                            "GRADLE_USER_HOME", copies)
    if "mvn" in programs:
        if cache_env != "MAVEN_REPO_LOCAL":
            raise ValueError("Isolated Maven needs the MAVEN_REPO_LOCAL cache setting")
        return OfflineBuild("maven", "mvn", home_variables=("MAVEN_HOME", "M2_HOME"))
    return OfflineBuild()


def gradle_prefix(argv):
    """Number of arguments starting the program, including the wrapper for a shell command."""
    if not argv:
        return 0
    if argv[0] == "gradle" or PurePosixPath(argv[0]).name == "gradlew":
        return 1
    if (PurePosixPath(argv[0]).name in {"sh", "bash"} and len(argv) > 1
            and PurePosixPath(argv[1]).name == "gradlew"):
        return 2
    return 0


def gradle_launchers(options):
    for entry in [*options.get("checks", ()), options.get("red") or {},
                  *options.get("prepare", ()), *options.get("derived", ())]:
        if gradle_prefix(entry.get("argv")):
            yield entry["argv"]


def isolation_problem(options, platform):
    launchers = list(gradle_launchers(options))
    if not launchers:
        return None
    if platform == "darwin":
        return ("Gradle needs local sockets for build coordination, even offline. "
                "The macOS sandbox blocks them. Run this task in an interactive terminal "
                "or use an isolated Linux environment with a private network namespace.")
    if not options.get("java_versions"):
        return "Isolated Gradle needs an explicit Java version. Set java for the checks or run interactively."
    for argv in launchers:
        launcher = PurePosixPath(argv[gradle_prefix(argv) - 1])
        if (argv[0] == "gradlew" or launcher.is_absolute() or ".." in launcher.parts):
            return "Use a project-relative wrapper such as ./gradlew for isolated Gradle."
        if any(arg.startswith(("-g", "--gradle-user-home", "-Dgradle.user.home"))
               or arg == "gradle.user.home" or arg.startswith("gradle.user.home=")
               for arg in argv[gradle_prefix(argv):]):
            return "Isolated Gradle manages its own private GRADLE_USER_HOME. Remove the override."
    if any("--daemon" in argv for argv in launchers):
        return "Isolated Gradle cannot run a persistent daemon. Choose --no-daemon."
    return None
