"""Pure profile helpers for isolated build execution, free of executor imports."""
import os
from pathlib import Path
import re
import stat

from ..kernel import Blocked, require


def private_terminal_count(command, engine):
    """Only the bundled Python test runner uses a private terminal per parallel slot."""
    if Path(command[0]).name != "python3" or command[1:3] != ["-B", str(engine / "unittest_junit.py")]:
        return 0
    if "--jobs" not in command:
        return 1
    try:
        jobs = int(command[command.index("--jobs") + 1])
    except (IndexError, ValueError):
        return 0  # The runner reports a malformed job count.
    return min(jobs or os.cpu_count() or 1, 16)


def maven_arguments(settings, repo=None):
    """Maven's launcher expands MAVEN_ARGS as shell words without preserving quotes."""
    for path in (settings, *([repo] if repo else [])):
        if (not Path(path).is_absolute() or ".." in Path(path).parts
                or not re.fullmatch(r"[A-Za-z0-9_./-]+", str(path))):
            raise Blocked("Maven settings and cache paths must be absolute and contain only letters, "
                          "digits, '/', '.', '_' or '-' without parent traversal; move the scratch or cache directory")
    return f"-s {settings}" + (f" -Dmaven.repo.local={repo}" if repo else "")


def isolated_profile_environment(env, cache, home, tmp):
    """Reconstruct only the profile arguments bound to this executor's private directories."""
    if env.get("MAVEN_SKIP_RC") != "true":
        return {}
    result = {}
    repo = env.get("MAVEN_REPO_LOCAL")
    if repo is not None:
        path = Path(repo)
        require(path.is_relative_to(cache) and path.resolve() == path and path.is_dir(),
                "Invalid isolated dependency cache")
        result["MAVEN_REPO_LOCAL"] = str(path)
    args = maven_arguments(home.parent / "settings.xml", repo)
    require(env.get("MAVEN_ARGS") == args, "Invalid isolated Maven arguments")
    result.update(MAVEN_ARGS=args, MAVEN_SKIP_RC="true",
                  JAVA_TOOL_OPTIONS=f"-Duser.home={home} -Djava.io.tmpdir={tmp}")
    return result


def empty_maven_settings(path):
    """Create the private settings file without following or overwriting existing files."""
    try:
        try:
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        except FileExistsError:
            fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
            with os.fdopen(fd, "rb") as stream:
                info = os.fstat(stream.fileno())
                if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_uid != os.getuid()
                        or info.st_mode & 0o077 or stream.read(32) != b"<settings/>\n"):
                    raise Blocked("Unsafe Maven settings file; use a fresh private scratch directory")
            return
        with os.fdopen(fd, "wb") as stream:
            stream.write(b"<settings/>\n")
    except OSError as error:
        raise Blocked("Cannot create safe Maven settings; use a fresh private scratch directory") from error
