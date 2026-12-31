"""Which files of a project are production code, tests or documentation.

The rules come from [classification] in verrun.toml, so the controller itself knows no language, build
tool or directory layout. A category describes a file and grants nothing: whether a writer may change a
file is answered by the writable_* methods, and only after the workspace allowlist and the path checks in
core have accepted the path.
"""
from dataclasses import dataclass
from difflib import get_close_matches
from fnmatch import fnmatchcase
from pathlib import PurePosixPath
import re

CATEGORIES = ("production", "test", "documentation", "other")
FIELDS = ("source_extensions", "production_directories", "test_directories",
          "documentation_extensions", "documentation_files", "documentation_directories")
OPTIONAL = ("test_patterns", "production_files", "production_sources")
# A project without source files, production code or tests has nothing for the test and code writers to do.
NON_EMPTY = ("source_extensions", "production_directories", "test_directories")
EXTENSION = re.compile(r"(\.[A-Za-z0-9]+)+")
PATTERN = re.compile(r"[A-Za-z0-9._-]*\*[A-Za-z0-9._*-]*")
DRIVE = re.compile(r"[A-Za-z]:")  # C: would be a relative POSIX name, but it means another disk
ANY = "*"  # stands for exactly one directory name, such as a module folder

Directory = tuple[str, ...]


@dataclass(frozen=True)
class FileRules:
    """Validated rules. Directories are paths from the repository root, split into names."""

    source_extensions: tuple[str, ...]
    production_directories: tuple[Directory, ...]
    test_directories: tuple[Directory, ...]
    documentation_extensions: tuple[str, ...]
    documentation_files: tuple[str, ...]
    documentation_directories: tuple[Directory, ...]
    test_patterns: tuple[str, ...] = ()
    production_files: tuple[str, ...] = ()
    # Exact nested paths add no source extension to any other file, including tests.
    production_sources: tuple[str, ...] = ()

    def category(self, path: str) -> str:
        """production, test, documentation or other: what statistics and the checks for production changes go by.

        Directories decide before extensions, so a resource file under a production directory is
        production. A test directory wins over a production directory that contains it (src/tests in src), and
        a file whose name matches a test pattern is a test wherever it lies (src/cart.test.ts beside src/cart.ts).
        """
        if inside(path, self.test_directories) or self.test_name(path):
            return "test"
        if path in self.production_files or path in self.production_sources or inside(path, self.production_directories):
            return "production"
        if path.endswith(self.documentation_extensions):
            return "documentation"
        return "other"

    def is_source(self, path: str) -> bool:
        """Code a refinement may read as context, wherever it lies."""
        return path.endswith(self.source_extensions) or path in self.production_sources

    def test_name(self, path: str) -> bool:
        """Whether the file name matches one of the test patterns. Only source files can be such tests."""
        name = PurePosixPath(path).name
        return self.is_source(path) and any(fnmatchcase(name, pattern) for pattern in self.test_patterns)

    def writable_test(self, path: str) -> bool:
        return self.is_source(path) and self.category(path) == "test"

    def writable_production(self, path: str) -> bool:
        return self.is_source(path) and self.category(path) == "production"

    def writable_documentation(self, path: str) -> bool:
        """Only the named files and the documentation directories: a Markdown file elsewhere stays closed."""
        return path.endswith(self.documentation_extensions) and (
            path in self.documentation_files or inside(path, self.documentation_directories))


def inside(path: str, directories: tuple[Directory, ...]) -> bool:
    folders = PurePosixPath(path).parts[:-1]
    return any(starts_with(folders, directory) for directory in directories)


def starts_with(folders: tuple[str, ...], directory: Directory) -> bool:
    """Whole names only: src/main never matches src/mainly or src/main-backup."""
    if len(directory) > len(folders):
        return False
    return all(wanted in (ANY, actual) for wanted, actual in zip(directory, folders))


def file_rules(section: object) -> FileRules:
    """The rules of a [classification] table, or ValueError naming the setting to correct."""
    if not isinstance(section, dict):
        raise ValueError("verrun.toml has no [classification] section. Add one that names the source file "
                         "extensions and the production, test and documentation folders; Verrun's guide, "
                         "docs/guide.md, shows one for a Maven project and one for a Python project.")
    for name in sorted(set(section) - set(FIELDS) - set(OPTIONAL)):
        hint = get_close_matches(name, FIELDS + OPTIONAL, n=1)
        raise ValueError(f"Unknown setting [classification].{name}"
                         + (f": did you mean {hint[0]}?" if hint else f". Known settings: {', '.join(FIELDS)}"))
    patterns = test_patterns(section.get("test_patterns", []))
    files = strings(section, "production_files") if "production_files" in section else []
    allow_empty = {"test_directories": bool(patterns), "production_directories": bool(files)}
    values = {name: strings(section, name, optional_empty=allow_empty.get(name, False)) for name in FIELDS}
    rules = FileRules(
        source_extensions=tuple(extension("source_extensions", v) for v in values["source_extensions"]),
        production_directories=tuple(directory("production_directories", v) for v in values["production_directories"]),
        test_directories=tuple(directory("test_directories", v) for v in values["test_directories"]),
        documentation_extensions=tuple(extension("documentation_extensions", v)
                                       for v in values["documentation_extensions"]),
        documentation_files=tuple(document(v) for v in values["documentation_files"]),
        documentation_directories=tuple(directory("documentation_directories", v)
                                        for v in values["documentation_directories"]),
        test_patterns=patterns,
        production_files=tuple(files),
        production_sources=tuple(strings(section, "production_sources")) if "production_sources" in section else (),
    )
    check_consistency(rules)
    return rules


def test_patterns(value: object) -> tuple[str, ...]:
    """File name patterns such as *.test.ts: one * or more, no folder, no other wildcard."""
    if not isinstance(value, list) or not all(isinstance(item, str) and item for item in value):
        raise ValueError("[classification].test_patterns must be a list of non-empty strings")
    if len(set(value)) != len(value):
        raise ValueError("[classification].test_patterns lists an entry twice")
    for item in value:
        if not PATTERN.fullmatch(item) or item.strip("*.") == "":
            raise ValueError(f"[classification].test_patterns: {item!r} is not a file name pattern such as \"*.test.ts\"")
    return tuple(value)


def strings(section: dict, name: str, optional_empty: bool = False) -> list[str]:
    if name not in section:
        raise ValueError(f"[classification].{name} is missing")
    value = section[name]
    if not isinstance(value, list) or not all(isinstance(item, str) and item for item in value):
        raise ValueError(f"[classification].{name} must be a list of non-empty strings")
    if name in NON_EMPTY and not value and not optional_empty:
        raise ValueError(f"[classification].{name} must name at least one entry")
    if len(set(value)) != len(value):
        raise ValueError(f"[classification].{name} lists an entry twice")
    return value


def extension(name: str, value: str) -> str:
    if not EXTENSION.fullmatch(value):
        raise ValueError(f"[classification].{name}: {value!r} is not a file extension such as \".py\"")
    return value


def directory(name: str, value: str) -> Directory:
    parts = relative_parts(name, value)
    if any(part != ANY and set(part) & set("*?[]") for part in parts):
        raise ValueError(f"[classification].{name}: {value!r} may use * only as a whole directory name")
    return parts


def document(value: str) -> str:
    relative_parts("documentation_files", value)
    if ANY in value:
        raise ValueError(f"[classification].documentation_files: {value!r} must name one file")
    return value


def relative_parts(name: str, value: str) -> tuple[str, ...]:
    """A plain path from the repository root that names at least one real folder or file.

    "." has no names at all and would match every file, so it is refused like .., a trailing /, a blank name,
    a control character or a drive letter.
    """
    path = PurePosixPath(value)
    parts = path.parts
    if ("\\" in value or path.is_absolute() or str(path) != value or not parts
            or any(part in {".", ".."} or not part.strip() for part in parts)
            or any(ord(character) < 32 or ord(character) == 127 for character in value)
            or DRIVE.match(parts[0])):
        raise ValueError(f"[classification].{name}: {value!r} must be a relative path inside the repository, "
                         "naming real folders: no ., .., blank names, control characters, drive letters or trailing /")
    return parts


def check_consistency(rules: FileRules) -> None:
    """Refuse rules whose meaning would depend on an order nobody wrote down."""
    shared = set(rules.source_extensions) & set(rules.documentation_extensions)
    if shared:
        raise ValueError(f"[classification]: {sorted(shared)[0]} is both a source and a documentation extension")
    for source in rules.source_extensions:
        for documentation in rules.documentation_extensions:
            # A name is matched by its ending, so Example.test.ts would be both .ts code and .test.ts documentation.
            if source.endswith(documentation) or documentation.endswith(source):
                raise ValueError(f'[classification] Ambiguous classification: source extension "{source}" overlaps '
                                 f'documentation extension "{documentation}". Change source_extensions or '
                                 "documentation_extensions so that no file name can end with both")
    for name in rules.production_files:
        if (len(relative_parts("production_files", name)) != 1 or set(name) & set("*?[]")
                or name.startswith(".env") or not rules.writable_production(name)):
            raise ValueError(f"[classification].production_files: {name!r} must name one root source file outside tests")
    for name in rules.production_sources:
        parts = relative_parts("production_sources", name)
        if (len(parts) < 2 or not all(re.fullmatch(r"[\w-][\w.-]*", part) for part in parts)
                or not PurePosixPath(name).suffix or name.endswith(rules.documentation_extensions)
                or re.search(r"(?:^|[./])(?:tests?|specs?|generated|__tests__|__generated__)(?:[./]|$)", name, re.I)
                or rules.category(name) == "test"):
            raise ValueError(f"[classification].production_sources: {name!r} must name a single nested source "
                             "outside tests, documentation and generated files")
    for production in rules.production_directories:
        if production in rules.test_directories:
            raise ValueError(f"[classification]: {'/'.join(production)} is both a production and a test directory")
        for test in rules.test_directories:
            # Tests win where both apply, so a production directory inside a test directory would never count.
            if starts_with(production, test):
                raise ValueError(f"[classification]: production directory {'/'.join(production)} lies inside "
                                 f"test directory {'/'.join(test)} and would never apply")
    for name in rules.documentation_files:
        if not name.endswith(rules.documentation_extensions):
            raise ValueError(f"[classification].documentation_files: {name} has no documentation extension")


def build_descriptor(quality, path):
    """A named build input at the project root or exactly one configured module root."""
    if not quality.get("modules") and quality.get("red", {}).get("selector_kind") != "jvm_class":
        return False
    from .technologies._jvm_coverage import BUILD_PATHS
    from .kernel.config_primitives import module_for
    module = module_for(quality, path) if quality.get("modules") else ""
    relative = path.removeprefix(module + "/") if module else path
    # Descriptor names are only writable directly at that root. The catalogue has its own exact subpath.
    return relative in BUILD_PATHS
