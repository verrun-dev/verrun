"""Which files a JVM source takes its names from. Reads packages, imports and top-level declarations, never types."""
from functools import lru_cache
from os.path import commonpath
from pathlib import PurePosixPath
import re
from typing import NamedTuple

from verrun.technologies._jvm_methods import NON_CODE
from verrun.technologies._jvm_test_rules import PACKAGE, tidy

SOURCES = (".java", ".kt")
IMPORT = re.compile(r"\bimport[ \t]+(?:static[ \t]+)?((?:\w+\.)*(?:\w+|\*))(?:[ \t]+as[ \t]+(\w+))?")
INNERMOST = re.compile(r"[({\[][^(){}\[\]]*[)}\]]")
JAVA_TYPE = re.compile(r"(?<![\w.])(?:class|interface|enum|record)[ \t]+(\w+)")
KOTLIN_TYPE = re.compile(r"(?<![\w.:])(?:class|interface|object|typealias)[ \t]+(\w+)")
# A Kotlin function or property: infix, the keyword, the receiver of an extension and the name.
MEMBER = re.compile(r"(\binfix[ \t]+(?:\w+[ \t]+)*)?\b(fun|val|var)[ \t]+(?:<[^\n]*?>[ \t]*)?((?:[\w<>?,* ]+\.)*)(\w+)")
PRIVATE = re.compile(r"\bprivate\s+(?:\w+\s+)*?(?:class|interface|object|typealias|fun|val|var)\b")
# Code in Kotlin text: ${shown(total)} and $total.
TEMPLATE = re.compile(r'\$\{([^{}"]*)|\$(\w+)')
JVM_NAME = re.compile(r'@file:JvmName\("(\w+)"\)')


class Offer(NamedTuple):
    """How other files write a top-level name."""
    full: str  # what follows the name after its package
    plain: str  # the name alone
    is_type: bool  # Kotlin functions can share a name, and a parameter can hide a value. A type is declared once.


class Source(NamedTuple):
    package: str
    code: str  # without comments, text, the package line and the names that Kotlin members get where they are declared
    words: frozenset
    offers: dict  # {name: Offer}
    types: frozenset  # declared anywhere in the file
    members: frozenset  # Kotlin functions and properties declared anywhere in the file
    imported: frozenset  # the plain names that explicit imports decide
    wildcards: frozenset


@lru_cache(maxsize=None)
def parse(path, text):
    """Kept until the caller clears it: each moved test looks through every test file of its modules, and a smaller
    cache than that would read them all again each time."""
    kotlin, text = path.endswith(".kt"), tidy(text)

    def masked(templates):
        def mask(match):
            if match[0].startswith("`"):
                return re.sub(r"\W", "_", match[0])
            inside = TEMPLATE.findall(match[0]) if templates and match[0].startswith('"') else []
            return f" {' '.join(map(''.join, inside))} "
        return NON_CODE.sub(mask, text)

    declaring = masked(templates=False)
    package = PACKAGE.search(declaring)
    declaring, code = (PACKAGE.sub(" ", part, count=1) for part in (declaring, masked(templates=kotlin)))
    outside = PRIVATE.sub(" ", declaring) if kotlin else declaring
    while (shorter := INNERMOST.sub(" ", outside)) != outside:
        outside = shorter
    declared, members = KOTLIN_TYPE if kotlin else JAVA_TYPE, MEMBER.findall(outside) if kotlin else []
    offers = {name: Offer(r"\b", rf"(?<![\w.]){name}\b", True) for name in declared.findall(outside)}
    for infix, keyword, receiver, name in members:
        use = (r"\b" if receiver else r"(?<![\w.])") + name + (
            rf"\s*[({{<]|::{name}\b" if keyword == "fun" and not infix else r"\b")
        known = offers.get(name, Offer(r"(?![\w.])", use, False))
        offers[name] = known._replace(plain=f"{known.plain}|{use}")
    if members:
        # Java reaches them through a class for the file.
        stem, named = PurePosixPath(path).stem, JVM_NAME.search(text)
        facade = named[1] if named else stem[:1].upper() + stem[1:] + "Kt"
        offers.setdefault(facade, Offer(r"\b", rf"(?<![\w.]){facade}\b", True))
    if kotlin:
        code = MEMBER.sub(lambda match: match[0][:-len(match[4])], code)
    imports = IMPORT.findall(declaring)
    return Source(package[1] if package else "", code, frozenset(re.findall(r"\w+", code)), offers,
                  frozenset(declared.findall(declaring)),
                  frozenset(member[3] for member in MEMBER.findall(declaring)) if kotlin else frozenset(),
                  frozenset(alias or name.rpartition(".")[2] for name, alias in imports if not name.endswith("*")),
                  frozenset(name[:-2] for name, _ in imports if name.endswith(".*")))


def used(path, files, module):
    """The other files that declare the names a source uses: {name as the source writes it: files}.

    files: the text of each file it can see. module: gives the module of a file. An import or a use with the package
    is found under the full name. For a plain name the compiler's order decides: the source's own package, then a
    wildcard import. A declaration in the source's own module goes before one in another, and of several source sets
    with the same type, the nearest counts."""
    source, found = parse(path, files[path]), {}
    for other, text in files.items():
        target = parse(other, text)
        for name in target.offers.keys() & source.words:
            offer = target.offers[name]
            near = len(commonpath((path, other))) if offer.is_type else 0
            hit = (target.package != source.package, module(other) != module(path)), near, other
            if target.package and re.search(rf"(?<![\w.]){re.escape(target.package)}\.{name}{offer.full}", source.code):
                found.setdefault(f"{target.package}.{name}", []).append(hit)
            if (target.package in {source.package, *source.wildcards} and (offer.is_type or path.endswith(".kt"))
                    and name not in source.types | source.imported and re.search(offer.plain, source.code)):
                found.setdefault(name, []).append(hit)
    result = {}
    for name, hits in sorted(found.items()):
        first = min(rank for rank, _, _ in hits)
        nearest = max(near for rank, near, _ in hits if rank == first)
        result[name] = sorted(other for rank, near, other in hits
                              if rank == first and near in (0, nearest) and other != path)
    return result
