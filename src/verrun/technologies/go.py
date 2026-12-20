"""Propose native test events for one Go module, including its subpackages."""
import json
import re

from verrun.proposal_common import ROOT_FILES, array, classification, existing, header, starter_documents

__all__ = ["recognise"]
ORDER = 70
STARTER_ORDER = 70
STARTER = "Go with go test"
MODULE = re.compile(r"^module[ \t]+([^\s]+)[ \t]*(?://.*)?$", re.M)


def starter(project, about):
    name = re.sub(r"[^a-z0-9-]+", "-", project.lower()).strip("-") or "example"
    files = {
        "go.mod": f"module example.com/{name}\n\ngo 1.22\n",
        "words/count.go": '''package words

import "strings"

func Count(text string) int {
\treturn len(strings.Fields(text))
}
''',
        "words/count_test.go": '''package words

import "testing"

func TestCount(t *testing.T) {
\tif Count("one  two") != 2 {
\t\tt.Error("expected two words")
\t}
}
''',
    }
    return tuple(files), {
        **files, ".gitignore": "/build/\n",
        **starter_documents(project, about, "words/", "words/*_test.go", "go test ./...", "build/"),
    }


def recognise(root, names, read, project, tracked):
    if "go.mod" not in names:
        return None
    all_paths = set(names if tracked is None else tracked)
    if "go.work" in all_paths or any(p.endswith("/go.mod") for p in all_paths):
        return "its Go workspace contains more than a single root module"
    if any(p.startswith("build/") for p in all_paths):
        return "it tracks files under build/, where Go test evidence would be written"
    if any(p.startswith("vendor/") for p in all_paths):
        return "its vendored Go dependencies need explicit workspace rules"
    declarations = MODULE.findall(read("go.mod") or "")
    if (len(declarations) != 1 or len(declarations[0]) > 512
            or not all(re.fullmatch(r"[A-Za-z0-9_~-][A-Za-z0-9_.~-]*", p) for p in declarations[0].split("/"))):
        return "its go.mod needs one unquoted module path"
    code = sorted(p for p in all_paths if p.endswith(".go"))
    if not set(code) <= set(names):
        return "it has Go sources outside the readable project inventory"
    tests = [p for p in code if p.endswith("_test.go")]
    if not tests or len(tests) == len(code):
        return "its Go module needs production sources and *_test.go files"
    top = sorted({p.split("/", 1)[0] for p in code if "/" in p})
    flat = [p for p in code if "/" not in p]
    production = [p for p in flat if not p.endswith("_test.go")]
    inputs = ["go.mod", *sorted(all_paths & {"go.sum"}), *flat, *existing(root, ROOT_FILES)]
    # The runner selects packages. The RED proof must still name the approved
    # file in the failing test's own diagnostic and match its package in GREEN.
    argv = ["go", "test", "-json", "-count=1", "-mod=readonly", "./..."]
    lines = header(project) + [
        "[quality]", 'diff = ["git", "diff", "--check"]',
        'build_paths = ["build/"]',
        'cache_env = { GOCACHE = "go-build", GOMODCACHE = "go-mod" }', "",
        "[quality.red]", f"argv = {array(argv)}", 'reports = "build/red.json"',
        'report_stdout = "build/red.json"', 'report_format = "go_json"',
        f"source_prefix = {json.dumps(declarations[0])}", 'selector_kind = "file_path"',
        'suite = "the repository-relative path of the selected *_test.go file"',
        'assertion = "t.Error or t.Fatal in the selected test with the marker in the diagnostic"',
        'example = \'t.Error("{marker} expected two words")\'', "",
        "[[quality.checks]]", 'name = "GO"', f"argv = {array(argv)}",
        'reports = { tests = "build/tests.json" }',
        'report_stdout = "build/tests.json"', 'report_format = "go_json"', "",
        "[workspace]", f"files = {array(inputs)}", f"prefixes = {array([folder + '/' for folder in top])}", "",
        *classification(root, [".go"], top, []), 'test_patterns = ["*_test.go"]',
        *([f"production_files = {array(production)}"] if production else []),
    ]
    return {"shape": "a Go module tested with go test", "text": "\n".join(lines) + "\n",
            "evidence": [f"go.mod declares {declarations[0]} with {len(tests)} Go test files",
                         "Both runs capture all packages. RED checks the failing source location."],
            "commands": [" ".join(argv)]}
