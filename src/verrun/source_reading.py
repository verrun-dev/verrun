"""Shared bounds and filters for project discovery and technology proposals."""
import re

from .core import Blocked, VerrunError, safe_path
from .providers import redact


# What discovery never reads: Git's own data, personal Verrun settings and state, secrets, build output, caches.
# Hidden directories are already excluded by readable(), apart from its explicit exceptions.
SKIPPED_FOLDERS = {"node_modules", "__pycache__", "venv", "target", "build", "dist", "out", "coverage", "htmlcov"}
SECRET = re.compile(r"(^\.env|credential|secret|password|token|\.(pem|key|p12|pfx|keystore|jks|der|crt)$"
                    r"|^id_(rsa|dsa|ecdsa|ed25519)|^\.(netrc|npmrc|pypirc)$)", re.I)
BINARY = re.compile(r"\.(png|jpe?g|gif|ico|pdf|zip|gz|tgz|bz2|xz|7z|jar|war|class|pyc|pyo|so|dylib|dll|exe|bin|"
                    r"woff2?|ttf|otf|mp[34]|mov|sqlite|db|lock)$", re.I)
LIMITS = {"names": 5000, "file": 8192, "document": 16384, "total": 49152,
          "build": 6, "ci": 4, "tests": 4, "sources": 6}
READ_LIMIT = 65536  # bytes of one file that are read for its references


def readable(name):
    # Only this project test configuration is readable inside the hidden folder.
    if name == ".config/nextest.toml":
        return True
    parts = name.split("/")
    # Verrun's own files are not what the project is about, and init writes some of them itself.
    return not (any(part in SKIPPED_FOLDERS for part in parts[:-1]) or any(SECRET.search(part) for part in parts)
                or name.startswith(".verrun/") or BINARY.search(name)
                or any(part.startswith(".") and part not in {".github", ".gitlab-ci.yml", ".circleci"}
                       for part in parts))


def text_of(root, name, limit):
    """At most `limit` bytes of a UTF-8 file, or None for anything else: a symlink, binary data, a secret."""
    try:
        path = safe_path(root, name)
    except VerrunError:
        return None
    if path.is_symlink() or not path.is_file():
        return None
    with path.open("rb") as source:
        data = source.read(limit + 1)
    if b"\0" in data:
        return None
    try:
        text = data[:limit].decode("utf-8")
    except UnicodeDecodeError:
        text = data[:limit].decode("utf-8", errors="ignore")
    if redact(text) != text:
        return None  # something that looks like a credential: never shown, never sent
    return text + ("\n[... cut at %d bytes]" % limit if len(data) > limit else "")


def source_text(root, path):
    """At most READ_LIMIT bytes of a regular file as text, or None."""
    try:
        listed = root / path
        if listed.is_symlink() or not listed.is_file():
            return None
        with safe_path(root, path).open("rb") as source:
            return source.read(READ_LIMIT).decode(errors="replace")
    except (Blocked, OSError):
        return None
