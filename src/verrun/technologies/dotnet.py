"""C# projects with one VSTest test project writing a native TRX report."""
from pathlib import PurePosixPath
from xml.etree import ElementTree as ET

from verrun.proposal_common import ROOT_FILES, array, classification, existing, header

__all__ = ["recognise"]
ORDER = 90
BUILD_SCRIPT_LANGUAGES = ((".csproj", "XML"),)
MSBUILD_FILES = {"Directory.Packages.props", "Directory.Build.props", "Directory.Build.targets"}
SHARED_FILES = {"global.json", *MSBUILD_FILES}


def _read_project(text):
    if not text or "<!DOCTYPE" in text:
        return None
    try:
        root = ET.fromstring(text)
    except (ET.ParseError, ValueError, LookupError):
        return None
    if root.tag != "Project" or not root.get("Sdk"):
        return None
    return root


def _is_test(path, descriptor):
    """Return None if deciding would depend on evaluating MSBuild conditions."""
    declared = set()
    sdk = False
    for group in descriptor:
        for node in group.iter():
            tag = node.tag.lower()
            flag = tag == "istestproject"
            reference = (tag == "packagereference"
                         and node.get("Include", "").strip().lower() == "microsoft.net.test.sdk")
            if not (flag or reference):
                continue
            expected = "PropertyGroup" if flag else "ItemGroup"
            if (group.tag != expected or node not in group
                    or "Condition" in group.attrib or "Condition" in node.attrib):
                return None
            if reference:
                sdk = True
            else:
                declared.add((node.text or "").strip().lower())
    if declared:
        if declared == {"true"}:
            return True
        if declared == {"false"} and not sdk:
            return False
        return None
    return sdk or PurePosixPath(path).stem.lower().endswith(("tests", "test"))


def recognise(root, names, read, project, tracked):
    paths = set(names if tracked is None else tracked)
    projects = sorted(p for p in paths if p.endswith(".csproj"))
    solutions = sorted(p for p in paths if p.endswith((".sln", ".slnx")) and "/" not in p)
    if not projects and not solutions:
        return None
    if not projects or any("/" not in p for p in projects):
        return "the .NET build needs separate SDK-style C# project folders"
    if any(p.startswith("reports/") or {"bin", "obj"} & set(p.split("/")[:-1]) for p in paths):
        return "the .NET build tracks files in reports/, bin/ or obj/ where checks would write"
    if "global.json" in paths and "Microsoft.Testing.Platform" in (read("global.json") or ""):
        return "the proposed TRX logger requires VSTest"
    tests, production = [], []
    for path in projects:
        descriptor = _read_project(read(path))
        if descriptor is None:
            return f"{path} needs a readable SDK-style C# project"
        is_test = _is_test(path, descriptor)
        if is_test is None:
            return f"{path} has ambiguous test project settings. Configure its checks explicitly"
        if is_test:
            if descriptor.find(".//TargetFrameworks") is not None:
                return "multiple target frameworks could overwrite the same test report"
            tests.append(path)
        else:
            production.append(path.rsplit("/", 1)[0])
    if len(tests) != 1 or not production:
        return "the .NET build needs one test project and separate production projects"
    test = tests[0]
    test_dir = test.rsplit("/", 1)[0]
    folders = sorted([*production, test_dir])
    roots = {PurePosixPath(folder) for folder in folders}
    if len(roots) != len(folders) or any(roots.intersection(path.parents) for path in roots):
        return "its C# project directories overlap"
    sources = [p for p in paths if p.endswith(".cs")]
    owners = [f + "/" for f in folders]
    if any(not roots.intersection(PurePosixPath(p).parents) for p in sources):
        return "it has C# files outside the detected projects"
    classes = [PurePosixPath(p).stem for p in sources if p.startswith(test_dir + "/")]
    if not classes or len(classes) == len(sources) or len(set(classes)) != len(classes):
        return "the C# projects need source files and uniquely named test class files"
    files = [*existing(root, ROOT_FILES), *solutions, *sorted(paths & SHARED_FILES)]
    ancestors = {parent for folder in roots for parent in folder.parents if parent.parts}
    ancestor_inputs = {(parent / name).as_posix() for parent in ancestors for name in MSBUILD_FILES}
    files.extend(path for path in sorted(ancestor_inputs & paths & set(names)) if read(path) is not None)
    command = ["dotnet", "test", test, "--nologo", "--disable-build-servers", "--results-directory", "reports"]
    green = [*command, "--logger", "trx;LogFileName=tests.trx"]
    red = [*command, "--logger", "trx;LogFileName=red.trx", "--filter", "FullyQualifiedName~{suite}"]
    lines = header(project) + [
        "[quality]", 'diff = ["git", "diff", "--check"]',
        'build_directories = ["bin", "obj"]', 'build_paths = ["reports/"]',
        'cache_env = { NUGET_PACKAGES = "nuget", DOTNET_CLI_HOME = "dotnet" }', "",
        "[quality.red]", f"argv = {array(red)}", 'reports = "reports/red.trx"', 'report_format = "trx"',
        'suite = "the fully qualified test class name, with the class matching the file stem"',
        'assertion = "a failing assertion with the marker in the assertion message"',
        'example = \'Assert.True(actual == expected, "{marker} unexpected total")\'', "",
        "[[quality.checks]]", 'name = "DOTNET"', f"argv = {array(green)}",
        'reports = { tests = "reports/tests.trx" }', 'report_format = "trx"', "",
        "[workspace]", f"files = {array(files)}", f"prefixes = {array(owners)}", "",
        *classification(root, [".cs"], production, [test_dir]),
    ]
    return {"shape": "a .NET C# project tested with VSTest", "text": "\n".join(lines) + "\n",
            "evidence": [f"{test} is the test project for {len(production)} source projects",
                         "The built-in TRX logger writes reports/ at the repository root."],
            "commands": [" ".join(green)]}
