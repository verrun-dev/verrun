"""Render the same project rules and snapshot used for the controller's write decisions."""
from .. import module_red
from ..classification import build_descriptor
from ..core import derived_owner
from ..intake import allows_multiple_test_folders
from ..kernel.config_primitives import build_output, selected
from ..log_safety import diagnostic_line
from ..policy.write_access import implementation_kind
from ..technologies._jvm_coverage import BUILD_PATHS

NAMES = tuple(sorted(BUILD_PATHS))


def candidates(cfg, manifest):
    """Bound lookup by the configured modules, independent of the source tree's size."""
    quality = cfg["quality"]
    for module in ("", *quality.get("modules", ())):
        for name in NAMES:
            path = f"{module}/{name}" if module else name
            if ((manifest.get(path) or {}).get("kind") in {"F", "X"}
                    and selected(cfg, path) and not derived_owner(cfg, path)
                    and not build_output(path, quality.get("build_directories", ()))
                    and implementation_kind(cfg, path) == "build"):
                yield path


def build_wording(cfg, manifest):
    quality = cfg["quality"]
    names = [name for name in NAMES if build_descriptor(quality, name)]
    if not names:
        return ""
    roots = "the project root" + (" or a configured module root" if quality.get("modules") else "")
    options = f"{', '.join(names)} relative to {roots}"
    if manifest is not None:
        paths = list(candidates(cfg, manifest))
        if not paths:
            return ""
        if len(", ".join(paths).encode()) <= 4096:
            options = ", ".join(paths)
    return (f". Existing build files in the snapshot ({options}) may also go in implementation_files. "
            "Propose required build edits with the source changes for one scope decision. "
            "The controller obtains owner approval after refinement")


def extra_sources(cfg, manifest):
    """Only show exact files that can still be proposed in this snapshot."""
    for path in getattr(cfg["file_rules"], "production_sources", ()):
        if manifest is not None and (manifest.get(path) or {}).get("kind") not in {"F", "X"}:
            continue
        if (selected(cfg, path) and not derived_owner(cfg, path)
                and not build_output(path, cfg["quality"].get("build_directories", ()))
                and implementation_kind(cfg, path) == "production" and diagnostic_line(path) == path):
            yield path


def wording(cfg, manifest=None):
    rules, modules = cfg["file_rules"], cfg["quality"].get("modules", [])
    listed = lambda names: " or ".join(filter(None, [", ".join(names[:-1]), names[-1]]))
    folders = lambda directories: listed(["/".join(directory) for directory in directories])
    source = listed(list(rules.source_extensions))
    documents = [*rules.documentation_files,
                 *(f"{listed(list(rules.documentation_extensions))} files under {'/'.join(directory)}"
                   for directory in rules.documentation_directories)]
    locations = [f"under {folders(rules.test_directories)}"] if rules.test_directories else []
    if rules.test_patterns:
        locations.append(f"matching {listed(rules.test_patterns)}")
    production = ([f"{source} files under {folders(rules.production_directories)}"]
                  if rules.production_directories else [])
    production.extend(getattr(rules, "production_files", ()))
    if extra := ", ".join(extra_sources(cfg, manifest)):
        production.append(f"only these additional source files ({extra})" if len(extra.encode()) <= 4096
                          else "only the additional files named in [classification].production_sources")
    editable_contracts = "authoritative_editable" in cfg.get("contracts", {}).get("openapi", {}).values()
    test_scope = f"{source} files {listed(locations)}"
    if not allows_multiple_test_folders(cfg["quality"]):
        if len(modules) > 1:
            test_scope += (f" in the listed modules ({', '.join(modules)}). GREEN may span modules. "
                           "For preserve across modules set red_suite to null and exercise each affected "
                           "service through its existing API. RED normally needs one module")
        else:
            test_scope += ", all under one top folder" + (f" ({listed(modules)})" if modules else "")
        if module_red.available(cfg["quality"]):
            test_scope += (". With a reviewed plan RED can instead select one unit test class and add "
                           "integration tests in other listed modules with a dedicated integration report. "
                           "Add a new method in each such class, put the RED marker in an assertion message "
                           "in every test file and keep each package aligned with its path")
    return {
        "test_scope": test_scope,
        "implementation_scope": listed(production)
                                + (f", or the documentation {listed(documents)}" if documents else "")
                                + (", or a named authoritative_editable OpenAPI contract"
                                   if editable_contracts else "")
                                + build_wording(cfg, manifest),
    }
