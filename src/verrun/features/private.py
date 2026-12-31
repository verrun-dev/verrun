"""Private, resumable feature storage and a create-only return to the owner's repository."""
from contextlib import contextmanager
import fcntl
import json
import os
from pathlib import Path
import re
import stat

from .. import __version__, commit, together
from ..cli_commands import batch_order
from ..cli_commands.request_input import checked
from ..core import Blocked, atomic_write, load_config, require, safe_path, sha, write_json
from ..kernel import json_sha
from ..log_safety import read_regular


def _private(path):
    info = path.lstat()
    require(stat.S_ISDIR(info.st_mode) and info.st_uid == os.getuid() and stat.S_IMODE(info.st_mode) == 0o700,
            "The feature store and clone must be private directories owned by you (mode 0700)")


_KEY = re.compile("feature-[0-9a-f]{12}")


def _store(root, *, create=False):
    parent = safe_path(Path.home(), ".local/share/verrun/batches")
    require(not parent.resolve().is_relative_to(root.resolve()), "The feature store must be outside the project")
    if create:
        parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    require(parent.exists(), "No unfinished feature here. Run feature --resume from the original repository")
    _private(parent)
    project = sha(os.fsencode(root.resolve()))[:16]
    return parent, project + "-"


def destination(record, key):
    """Old orders use the internal key. A new destination is one literal Git path component."""
    if "slug" not in record:
        return key
    slug = record["slug"]
    require(isinstance(slug, str) and len(slug) <= 45 and re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*", slug)
            and not _KEY.fullmatch(slug), "Invalid saved feature branch")
    return slug


def unfinished(root):
    """Discover keys only. The runner still validates the clone, pinned order and current checkout."""
    parent, prefix = _store(root)
    published = set(commit.text(root, "for-each-ref", "--format=%(refname)", "refs/heads/verrun/",
                                local_only=True).splitlines())
    keys = []
    for record in parent.iterdir():
        if record.suffix != ".json" or not record.stem.startswith(prefix):
            continue
        key = record.stem[len(prefix):]
        if _KEY.fullmatch(key):
            try:
                branch = destination(json.loads(read_regular(record)), key)
            except (OSError, ValueError, TypeError, Blocked, RecursionError):
                branch = key
            if "refs/heads/verrun/" + branch not in published:
                keys.append(key)
    return sorted(keys)


def location(root, key, *, create=False):
    require(isinstance(key, str) and _KEY.fullmatch(key), "Use the feature ID shown at start")
    parent, prefix = _store(root, create=create)
    target = safe_path(parent, prefix + key)
    if create:
        require(not os.path.lexists(target) and not os.path.lexists(target.with_suffix(".json")),
                "The new feature ID is already in use")
    else:
        require(target.exists(), "No matching feature clone. Run feature --resume from the original repository")
        _private(target)
    return target


def settings(cfg, *, engine=None):
    """Build constraints, roles and selected personal options. Never include subscription permissions."""
    return json_sha([batch_order.setup(cfg, engine=engine or __version__), cfg["providers"], cfg["roles"],
                     {k: cfg["verrun"].get(k) for k in ("lessons", "context_budget_bytes", "context_budgets")}])


def starting_release(record, cfg):
    """Recognize the settings without rewriting the owner record or the private pin."""
    if "engine" in record:
        label = record["engine"]
        if (isinstance(label, str) and re.fullmatch(r"[0-9]{1,6}\.[0-9]{1,6}\.[0-9]{1,6}(?:b[0-9]{1,6})?", label)
                and record["settings"] == settings(cfg, engine=label)):
            return label
        return None
    return next((v for v in batch_order.LEGACY_RELEASES if record["settings"] == settings(cfg, engine=v)), None)


def _lines(path, values):
    for name, value in values.items():
        keys = (*path, name)
        if isinstance(value, dict):
            yield from _lines(keys, value)
        else:
            key = ".".join(json.dumps(k, ensure_ascii=False) for k in keys)
            yield checked(key + " = " + json.dumps(value, ensure_ascii=False))


def carry_choices(target, cfg, shared):
    """Recreate only validated overrides needed by the tasks. Never copy an account file."""
    _private(target)
    if settings(cfg) == settings(shared):
        return shared
    changes = {}
    for section in ("roles", "pipelines", "providers"):
        for name, values in cfg[section].items():
            prior = shared[section].get(name, {})
            delta = {k: v for k, v in values.items() if prior.get(k) != v}
            if delta:
                changes.setdefault(section, {})[name] = delta
    personal = ("lessons", "context_budget_bytes", "context_budgets", "preferred_pipeline")
    for section, names in (("quality", ("jdk_homes",)), ("verrun", personal)):
        changes[section] = {name: cfg[section][name] for name in names
                            if cfg[section].get(name) != shared[section].get(name)}
    file = safe_path(target, ".verrun/verrun.local.toml")
    require(commit.git(target, "--no-literal-pathspecs", "check-ignore", "-q", ".verrun/verrun.local.toml",
                       check=False, local_only=True).returncode == 0, "The project must ignore verrun.local.toml")
    gates = read_regular(file) if file.exists() else b""
    atomic_write(file, ("\n".join(_lines((), changes)) + "\n").encode() + gates)
    active = load_config(target / ".verrun/verrun.toml")
    require(settings(active) == settings(cfg), "Unable to carry the selected providers and checks")
    return active


@contextmanager
def delivery_lock(target):
    """Serialize observations and return across separate invocations, including the final project check."""
    fd = os.open(target.with_suffix(".json"), os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as handle:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise Blocked("This feature is already running. Check its status before resuming.") from exc
        yield


def save(root, target, start, pin, cfg, *, slug=None, title=None):
    # The authoritative pin stays outside the checkout that holds the parts and runs the checks.
    record = {"origin": sha(os.fsencode(root.resolve())), "start": start, "pin": pin,
              "engine": __version__, "settings": settings(cfg)}
    if slug:
        record.update(slug=slug, title=title)
    write_json(target.with_suffix(".json"), record)
    return record


def restore(root, target, cfg):
    try:
        record = json.loads(read_regular(target.with_suffix(".json")))
        require(record["origin"] == sha(os.fsencode(root.resolve())) and starting_release(record, cfg)
                and re.fullmatch("[0-9a-f]{40}|[0-9a-f]{64}", record["start"])
                and re.fullmatch("[0-9a-f]{64}", record["pin"]),
                "Restore the original repository, providers and build settings before continuing. Check config workflow too.")
    except (ValueError, OSError, TypeError, KeyError, RecursionError) as exc:
        raise Blocked("Cannot read the saved feature and its pin") from exc
    return record


def check_source(root, record):
    require(commit.text(root, "rev-parse", "--verify", "HEAD", local_only=True) == record["start"]
            and not commit.text(root, "status", "--porcelain", "--untracked-files=no", local_only=True)
            and starting_release(record, load_config(root / ".verrun/verrun.toml")),
            "The source or its settings changed. Restore the starting checkout before resuming this feature")


def publish(root, target, record, key, tip):
    """Fetch just the verified commit. Create the named branch atomically only if HEAD still has its old tip."""
    require(location(root, key) == target and re.fullmatch("[0-9a-f]{40}|[0-9a-f]{64}", tip),
            "Invalid feature clone or result commit")
    check_source(root, record)
    require(together.ancestor(target, record["start"], tip), "The verified feature is not based on this checkout")
    ref = "refs/heads/verrun/" + destination(record, key)
    require(commit.git(root, "symbolic-ref", "-q", ref, check=False, local_only=True).returncode == 1,
            "Cannot create a result over an existing symbolic reference")
    refs = commit.git(root, "worktree", "list", "--porcelain", "-z", local_only=True).stdout.split(b"\0")
    require(("branch " + ref).encode() not in refs, "The destination is already checked out")
    commit.git(root, "-c", "protocol.allow=never", "-c", "protocol.file.allow=always",
               "-c", "core.hooksPath=/dev/null", "fetch", "--no-tags", "--no-write-fetch-head",
               "--no-recurse-submodules", "--no-auto-maintenance", str(target), tip)
    check_source(root, record)
    transaction = f"verify HEAD {record['start']}\noption no-deref\ncreate {ref} {tip}\n"
    saved = commit.git(root, "-c", "core.hooksPath=/dev/null", "update-ref", "--stdin", data=transaction.encode(),
                       check=False, local_only=True)
    require(saved.returncode == 0, "Cannot create the result branch. Check HEAD and any existing branch with this name")
