"""Language-agnostic routing of multi-part features before starting a model call."""
from itertools import combinations
import re

from ..feature_plan import OWNER_FILES
from ..technologies._feature_requests import module_change

_FENCE = re.compile(r"^[ \t]*(`{3,}|~{3,})[^\n]*\n.*?(?:^[ \t]*\1[ \t]*$|(?=\Z))", re.M | re.S)
_INDENTED = re.compile(r"(?:\A|\n[ \t]*\n)(?:(?: {4}|\t)(?![ \t]*(?:[-*+]|\d{1,2}[.)])[ \t]).*(?:\n|$))+")
_INLINE = re.compile(r"(?<!`)(`++)[^\n]*?(?<!`)\1(?!`)")

_FILE = re.compile(r"(?<![\w.-])(?:[\w.-]+/)+[\w.-]+\.[a-zA-Z0-9]{1,12}(?![\w.-])")
_COUNT = re.compile(
    r"\b(\d{1,6})[ -]*(?:(?:new|nye|source|test)[ -]+)?(?:files?|(?:kilde|test)?filer(?:s)?)\b", re.I)

_LABEL = r"(?:milestone|milepæl|phase|fase|stage|etappe|steg|trinn)"
_TARGET_LABEL = (
    r"(?:milestones?|milepæl(?:en|er|ene)?|phases?|fase(?:n|r|ne)?|"
    r"stages?|etappe(?:n|r|ne)?|steg(?:et|ene)?|trinn(?:et|ene)?)"
)
_DEP_VERB = (
    r"(?:depends?\s+on|depending\s+on|dependent\s+on|dependencies|dependency(?:\s+on)?|"
    r"builds?\s+(?:up)?on|building\s+on|built\s+on|based\s+on|requires?(?:\s+that)?|requiring|"
    r"after|following|once|when|from|uses?|using|needs?|needing|"
    r"avheng(?:er|e|ig)\s+av|avhengighet(?:er)?(?:\s+(?:av|til))?|"
    r"bygg(?:er|e|et)\s+på|bygd\s+på|basert\s+på|baserer\s+seg\s+på|"
    r"krev(?:er|e)(?:\s+at)?|forutsett(?:er|e)(?:\s+at)?|"
    r"etter(?:\s+at)?|når|fra|bruk(?:er|e)|benytt(?:er|e)|treng(?:er|e))"
)
_BARE_DEP_VERB = (
    r"(?:depends?\s+on|depending\s+on|avheng(?:er|e|ig)\s+av|"
    r"builds?\s+(?:up)?on|building\s+on|bygg(?:er|e|et)\s+på|bygd\s+på|forutsett(?:er|e))"
)
_MODAL = r"(?:(?:is|must|should|will|can|er|skal|må|bør|vil|kan|kommer|runs|kjøres)\s+)?"
_STRUCTURED_DECL = re.compile(
    rf"(?:^[ \t]*(?:#{{1,6}}[ \t]+(?:\d{{1,2}}[.)][ \t]+)?|(?:[-*+]|\d{{1,2}}[.)])[ \t]+)"
    rf"(?:\*{{1,2}}|_{{1,2}})?{_LABEL}[ \t]*#?(\d{{1,2}})\b"
    rf"|(?:^|(?<=[.;!?])[ \t]++)[ \t]*(?:\*{{2}}|_{{2}})[ \t]*{_LABEL}[ \t]*#?(\d{{1,2}})\b(?=[^\n*_]*(?:\*{{2}}|_{{2}}))"
    rf"|(?:^|(?<=[.;!?])[ \t]++)[ \t]*{_LABEL}[ \t]*#?(\d{{1,2}})\b(?=[ \t]*(?:[:—–(]|-[ \t])))",
    re.I | re.M,
)
_PROSE_DECL = re.compile(rf"(?:^|(?<=[.;!?])[ \t]++)[ \t]*{_LABEL}[ \t]*#?(\d{{1,2}})\b", re.I | re.M)
_DANGLING_REF = re.compile(rf"(?:\b{_DEP_VERB}:?|\b(?:on|på|av|til|and|og)|,|&)[ \t]*\Z", re.I)
_INLINE_EDGE = re.compile(rf"\A[ \t]*{_MODAL}\b{_DEP_VERB}\b", re.I)
_SUBJECT = re.compile(rf"\b{_LABEL}[ \t]*#?(\d{{1,2}})\b[ \t]*{_MODAL}\Z", re.I)
_CLAUSE_SPLIT = re.compile(r"[.;!?\n(),]|\b(?:and|but|og|men)\b", re.I)
_NEGATION = re.compile(
    r"(?:\b(?:not|no|never|without|neither|nor|nothing|none|independent(?:ly)?|separate(?:ly)?|apart|before|"
    r"ikke|ingen|intet|aldri|uten|verken|hverken|uavhengig|skilt|isolert|før)\b|n['’]t\b)",
    re.I,
)
_LABELED_REF = re.compile(
    rf"\b({_DEP_VERB})(?::[ \t]*|[ \t]+)(?:the[ \t]+)?{_TARGET_LABEL}[ \t]*#?(\d{{1,2}}"
    rf"(?:[ \t]*(?:,|&|\band\b|\bog\b)[ \t]*(?:{_TARGET_LABEL}[ \t]*)?#?\d{{1,2}})*)\b(?!\.\d)",
    re.I,
)
_BARE_REF = re.compile(
    rf"\b({_BARE_DEP_VERB})(?::[ \t]*|[ \t]+)(?<![.\w])#?(\d{{1,2}}"
    rf"(?:[ \t]*(?:,|&|\band\b|\bog\b)[ \t]*#?\d{{1,2}})*)\b"
    rf"(?=[ \t]*(?:[,;:)\]\n]|\.(?!\d)|$))",
    re.I,
)
_ARROW_REF = re.compile(
    rf"\b{_LABEL}[ \t]*#?(\d{{1,2}})\b[ \t]*(?:->|→)[ \t]*\b{_LABEL}[ \t]*#?(\d{{1,2}})\b", re.I
)
_NUMBERS = re.compile(r"\d{1,2}")
_PRESERVE = re.compile(
    r"\b(?:(?:med|with|using|use|bruk|benytt|require)\s+|(?:verification|verifikasjon)\s*[:=]\s*)"
    r"(?:\*\*)?PRESERVE(?:\*\*)?(?:\s+verification)?(?:\s+for (?:all parts|every part|alle deler))?[.!]?$",
    re.I,
)


def _without_code_blocks(request):
    return _INDENTED.sub("\n\n", _FENCE.sub("", request))


def requests_preserve(kind, request):
    """Only an explicit proof instruction in refactoring prose can strengthen the default."""
    if kind != "refactor":
        return False
    body = _INLINE.sub(" ", _without_code_blocks(request))
    return any(_PRESERVE.search(sentence.strip()) and not _NEGATION.search(sentence)
               for sentence in re.split(r"\n|(?<=[.!?])\s+", body))


def _declarations(body):
    structured = []
    for match in _STRUCTURED_DECL.finditer(body):
        index = match.lastindex
        structured.append((int(match.group(index)), match.start(), match.end(index)))
    if structured:
        return structured
    prose = []
    seen = set()
    for match in _PROSE_DECL.finditer(body):
        before = body[:match.start()]
        if before.endswith("\n") and not before.endswith("\n\n"):
            previous = before[:-1].rsplit("\n", 1)[-1]
            if _DANGLING_REF.search(previous):
                continue
        number = int(match.group(1))
        if number in seen and _INLINE_EDGE.match(body[match.end():]):
            continue
        seen.add(number)
        prose.append((number, match.start(), match.end(1)))
    return prose


def _collect_edges(section, current, edges):
    for match in _ARROW_REF.finditer(section):
        clause = _CLAUSE_SPLIT.split(section[:match.start()])[-1]
        if not _NEGATION.search(clause):
            edges.add((int(match.group(2)), int(match.group(1))))
    for pattern in (_LABELED_REF, _BARE_REF):
        for match in pattern.finditer(section):
            clause = _CLAUSE_SPLIT.split(section[:match.start()])[-1]
            if _NEGATION.search(clause):
                continue
            subject = _SUBJECT.search(clause)
            owner = int(subject.group(1)) if subject else current
            if owner <= 0:
                continue
            for raw in _NUMBERS.findall(match.group(2)):
                edges.add((owner, int(raw)))


def milestone_order(request):
    """Return the count and links for numbered milestones with explicit earlier prerequisites."""
    body = _INLINE.sub(" ", _without_code_blocks(request))
    decls = _declarations(body)
    numbers = [number for number, _, _ in decls]
    count = len(numbers)
    if count < 2 or numbers != list(range(1, count + 1)):
        return 0, set()
    edges = set()
    _collect_edges(body[:decls[0][1]], 0, edges)
    for index, (number, _, end) in enumerate(decls):
        next_start = decls[index + 1][1] if index + 1 < count else len(body)
        _collect_edges(body[end:next_start], number, edges)
    if not edges or not all(1 <= target < owner <= count for owner, target in edges):
        return 0, set()
    return count, edges


def ordered_milestones(request):
    return bool(milestone_order(request)[0])


def keeps_order(parts, count, edges):
    """Check explicit links transitively. Extra parts may split a milestone and shift its numbers."""
    if len(parts) < count:
        return False
    ancestors = {}
    for part in parts:
        seen = set(part["dependencies"])
        ancestors[part["id"]] = seen.union(*(ancestors[parent] for parent in seen))
    # The composer limits answers to twelve parts. A split can add intermediate deliveries,
    # but the planned graph must still contain the requested sequence in the same order.
    return any(all(order[target - 1] in ancestors[order[owner - 1]] for owner, target in edges)
               for order in combinations(ancestors, count))


def needs_plan(request):
    """Stay on the ordinary path unless the request spans modules, a large file set or dependent milestones."""
    body = _without_code_blocks(request)
    return (module_change(body) or any(int(n) > OWNER_FILES for n in _COUNT.findall(body))
            or len(set(_FILE.findall(body))) > OWNER_FILES or ordered_milestones(request))
