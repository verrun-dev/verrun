"""Human labels and lookup for feature receipts. Git destinations are pinned separately."""
from contextlib import nullcontext
import re
import unicodedata

from .. import commit, intake
from ..core import Blocked, require
from ..log_safety import diagnostic_line
from . import private, receipts


def checked(value):
    text = " ".join(value.split())
    require(value.isprintable() and 0 < len(text) <= 140 and text == diagnostic_line(value)
            and not re.fullmatch(r"(F\d+|feature-[a-f0-9]{12})", text, re.I)
            and not text.startswith("-") and intake.title_key(text),
            "Use a descriptive name of 1–140 characters without a task ID, control characters or credentials")
    return text


def title(args, default):
    if explicit := getattr(args, "feature_name", None):
        return checked(explicit)
    source = getattr(args, "description", "") or ""
    first = next((line.lstrip("# ").strip() for line in source.splitlines() if line.strip("# ")), default)
    return diagnostic_line(diagnostic_line(first)[:140])


def slug(title):
    text = title.casefold().translate(str.maketrans({"æ": "ae", "ø": "o", "å": "a"}))
    ascii_text = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode()
    words = re.findall("[a-z0-9]+", ascii_text)
    while len("-".join(words)) > 45 and len(words) > 1:
        words.pop()
    result = "-".join(words)[:45]
    return result if result and not re.fullmatch(r"feature-[0-9a-f]{12}|f[0-9]+", result) else "change"


def choose(root, key, label):
    """Never switch to a different branch after the owner has seen this one."""
    base = slug(label)
    refs = commit.text(root, "for-each-ref", "--format=%(refname:strip=3)", "refs/heads/verrun/",
                       local_only=True).splitlines()
    used = {ref.casefold().partition("/")[0] for ref in refs}
    used.update(item.get("slug", item["id"]) for item in receipts.records(root / ".verrun/local"))
    if base not in used:
        return base
    for size in (6, 9, 12):
        candidate = base[:44-size].rstrip("-") + "-" + key[8:8+size]
        if candidate not in used:
            return candidate
    raise Blocked("The proposed branch names are in use. Choose another feature name with --name.")


def _normal(text):
    return unicodedata.normalize("NFC", " ".join(text.split())).casefold()


def resolve(local, value, tasks=()):
    if receipts.KEY.fullmatch(value) or re.fullmatch(r"F[0-9]+", value):
        return value
    query = _normal(value)
    matches = []
    for item in receipts.records(local):
        branch = item.get("slug", item["id"])
        if query in (_normal(item["title"]), branch, "verrun/" + branch):
            matches.append(item["id"])
    matches += [t["id"] for t in tasks if _normal(t["title"]) == query]
    require(len(matches) <= 1, "More than one matching name. Choose an ID: " + ", ".join(matches))
    return matches[0] if matches else value


def resume_title(local, key, record):
    """Prefer the current display name, but keep the private order authoritative."""
    try:
        item = receipts.read(local, key)
        if item["pin"] == record["pin"] and item["start"] == record["start"]:
            return item["title"]
    except receipts.ERRORS:
        pass  # An older order can be resumed by ID without any local receipt.
    return record.get("title")


def rename(root, local, key, value):
    """Rename a local presentation label, never an approved order or existing Git branch."""
    label = checked(value)
    require(receipts.KEY.fullmatch(key), "Use the full feature ID from verrun list")
    try:
        previous = receipts.read(local, key)
        lock = (nullcontext() if previous["stage"] == "COMPLETED" else
                private.delivery_lock(private.location(root, key)))
        with lock, intake.intake_lock(local):
            current = receipts.read(local, key)
            receipts.save(local, dict(current, title=label))
    except Blocked:
        raise
    except receipts.ERRORS as exc:
        raise Blocked("No readable receipt. Run verrun list in the original checkout.") from exc
    print(f"{label} · {key} · local name updated. Git branch unchanged.")
    return 0
