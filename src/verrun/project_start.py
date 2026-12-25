"""What init can say about a starter before anything is written. Reads the given texts and writes only to its own
temporary folder."""
from pathlib import Path
import re

from .plugin_contract import temporary_directory
from .proposal_runtime import run_proposals

# Type names the generated Java or Kotlin code uses itself, or that the language has in every file.
TAKEN = {"Application", "Autowired", "Boolean", "Byte", "Character", "Class", "Component", "Configuration",
         "Controller", "CreateRequest", "Double", "DuplicateKeyException", "Enum", "Error", "Exception",
         "ExceptionHandler", "Float", "GetMapping", "HttpStatus", "IllegalArgumentException", "Int", "Integer",
         "Iterable", "JdbcClient", "JvmStatic", "List", "Long", "Math", "Module", "Number", "Object", "Optional",
         "Override", "Package", "PathVariable", "PostMapping", "PriceLookup", "ProblemDetail", "Process", "Record",
         "Reference", "ReferenceTakenException", "Repository", "RequestBody", "RequestMapping", "ResponseEntity",
         "RestController", "Runtime", "RuntimeException", "Service", "Short", "String", "System", "Test", "Thread",
         "Throwable", "URI", "UUID", "Void"}


def subject_name(answer):
    """One or two words as a type name, or None: delivery note becomes DeliveryNote."""
    words = answer.split()
    if not 1 <= len(words) <= 2 or not all(re.fullmatch(r"[A-Za-z]+", word) for word in words):
        return None
    name = "".join(word[0].upper() + word[1:] for word in words)
    return name if 2 <= len(name) <= 31 and name not in TAKEN else None


def named_in_documents(texts, labels):
    """(starter, document, names) for the starter that fits a document best, or two that fit it equally. Only a hint."""
    found = []
    for label in labels:
        names = [word for word in label.split() if word[0].isupper() and len(word) > 2]
        for document, text in texts.items():
            matched = [name for name in names if re.search(rf"\b{re.escape(name)}\b", text)]
            if matched:
                found.append((len(matched), label, document, " ".join(matched)))
    best = max((entry[0] for entry in found), default=0)
    top = [entry for entry in found if entry[0] == best]
    fitting = list(dict.fromkeys(entry[1] for entry in top))
    reasons = {frozenset(entry[2:] for entry in top if entry[1] == label) for label in fitting}
    return (" or ".join(fitting), *top[0][2:]) if len(reasons) == 1 and len(fitting) <= 2 else None


def plan(project, files, kept, build_files):
    """The files, checks and dependencies of a starter. The checks are those init would propose for these files."""
    with temporary_directory("verrun-starter-") as folder:
        root = Path(folder).resolve() / project
        for name, text in files.items():
            path = root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8")
        found = run_proposals(root, sorted(files), sorted(files))
    commands = [line for item in found for line in item["commands"]] if isinstance(found, list) else []
    build = [name for name in files if name in build_files]
    new = [name for name in files if name not in kept]
    return [f"  Files         {len(new)} new" + (f", {len(kept)} kept" if kept else ""),
            *(f"                {name}" for name in new),
            *(f"  {'Checks' if number == 0 else '':<12}  {line}" for number, line in enumerate(commands)),
            "  Dependencies  " + (f"named in {', '.join(build)}. The first check may download them, init does not"
                                  if build else "none")]
