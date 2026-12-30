"""Classify a proposed write without granting access or inspecting the filesystem."""

from .. import openapi
from ..classification import build_descriptor


def implementation_kind(cfg, path):
    """The implementation writer's file kind. Callers check the snapshot and approval."""
    files = cfg["file_rules"]
    if build_descriptor(cfg.get("quality", {}), path):
        return "build" if files.category(path) != "test" else None
    if openapi.authority(cfg, path) is not None:
        return "contract" if openapi.writable(cfg, path) else None
    if files.writable_production(path):
        return "production"
    if files.writable_documentation(path):
        return "documentation"
    return None


def test_candidate(cfg, path):
    """Build inputs and contracts cannot be acquired through a test operation."""
    return (cfg["file_rules"].writable_test(path)
            and not build_descriptor(cfg.get("quality", {}), path)
            and openapi.authority(cfg, path) is None)
