"""The one case where the terminal owner reviews the verified candidate without a model."""
from .strictness import resolve


def owner_review_only(cfg, data):
    """A gate for ordinary low-risk changes. Never use it to replace a missing verdict after review."""
    detail = data.get("refinement") or {}
    return ("strictness" in cfg and detail.get("risk") == "low"
            and not any(detail.get(key) for key in ("test_updates", "delete_files", "test_moves"))
            and "adoption" not in data and "attempt" not in data
            and resolve(cfg["strictness"]).review == "none")
