"""Coordinate project builds whose dependency tools share writable state."""
from contextlib import contextmanager, nullcontext
import fcntl
import os
from pathlib import Path
import time

from .kernel import Blocked, require


@contextmanager
def _exclusive_lock(cache, cancel, timeout):
    """NuGet uses temp-based locks. Separate scratch directories do not coordinate restores.

    Lock the consumer directory itself so different processes, tasks and baseline
    builds agree on one writer. Independent project caches can still run together.
    """
    try:
        Path(cache).mkdir(parents=True, exist_ok=True)
        fd = os.open(cache, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    except OSError as error:
        raise Blocked("Cannot open the .NET dependency cache directory") from error
    try:
        deadline = time.monotonic() + timeout
        while True:
            if cancel is not None and cancel.is_set():
                raise Blocked("Cancelled while waiting for the .NET dependency cache")
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise Blocked("Timed out waiting for another build using the .NET dependency cache") from None
                time.sleep(min(remaining, 0.1))
            except OSError as error:
                raise Blocked("Cannot lock the .NET dependency cache directory") from error
        yield
    finally:
        os.close(fd)


@contextmanager
def cache_environment(cache, cfg, execution, cancel):
    """Expose only the selected dependency directories for the duration of a build."""
    variables = cfg["quality"].get("cache_env")
    if not cache or not variables:
        yield {}
        return
    base = Path(cache)
    if execution.isolated:
        require(base == getattr(execution, "cache", None) and base.resolve() == base and base.is_dir(),
                "Isolated checks require a private dependency cache")
    from .technologies._build_cache import EXCLUSIVE_CACHES
    keys = variables.keys() if isinstance(variables, dict) else (variables,)
    exclusive = EXCLUSIVE_CACHES.intersection(keys)
    with _exclusive_lock(base, cancel, cfg["verrun"]["timeout_seconds"]) if exclusive else nullcontext():
        if isinstance(variables, dict):
            result = {}
            for key, folder in variables.items():
                place = base / folder
                require(not place.is_symlink(), "Dependency cache cannot be a link")
                place.mkdir(parents=True, exist_ok=True)
                result[key] = str(place)
            yield result
        else:
            yield {variables: str(base)}
