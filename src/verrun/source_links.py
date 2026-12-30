"""References between source files, read from their text: which files a file names, and how surely.

Two kinds of link are told apart. An import is stated in the source: the name stands on an import line and
its package or folder leads to exactly one file. A mention is a name match only: the file's name occurs in
the text. Both are leads to inspect. Neither grants read or write access to anything.

Nothing here knows a language. A file is known by its name without the extension, which is the class or
module it holds in Java, Kotlin, C#, Python and TypeScript alike. A language that names a package and not a
file on its import lines, as Go does, gets no links, and discovery then ranks by names alone as before.
"""
import posixpath
import re

from .source_reading import READ_LIMIT  # noqa: F401 (the bound of the text these functions are given)

IDENTIFIER = re.compile(r"[^\W\d]\w*")  # a name of a file or a class, in any alphabet
QUALIFIED = re.compile(r"[\w./\\-]+")   # a name with the packages or folders that lead to it
# A line that states a dependency. A sentence that merely starts with one of the words is not one, and neither
# is a call of a function that happens to be named require: the operand of require and include is quoted.
IMPORTING = re.compile(
    r"\s*(?:import\b|from\s+[\w./]+\s+import\b|using\s+[\w.=][\w.=\s]*;|use\s+[\w:\\{},][\w:\\{}, ]*;|"
    r"(?:(?:const|let|var)\s[^=]{0,200}=\s*)?(?:require|include)\w*\s*\(?\s*[\"'<]|#\s*include\b|"
    r"export\b.*\bfrom\b)")
FROM = re.compile(r"\s*from\s+([\w./]+)\s+import\b")
LINE_LIMIT = 1000   # characters of one line that are read
REFERRERS = 48      # files naming a followed file that are read to learn which one they name
RING = 8            # linked files that are followed one step further


def stem(path):
    """The name a file is known by in other files: its name up to the first dot."""
    return posixpath.basename(path).split(".", 1)[0]


def _dunder(name):
    return name.startswith("__") and name.endswith("__")


def distinctive(name):
    """A name that is unlikely to be an ordinary word: mixed case, an underscore or a digit. A name such as
    __init__ stands in every file of its language and says nothing."""
    return (len(name) >= 4 and not _dunder(name)
            and (name[1:] != name[1:].lower() or "_" in name or any(c.isdigit() for c in name)))


def stem_index(code):
    """Every file by the name other files would use for it. Two files can share one name."""
    index = {}
    for path in code:
        name = stem(path)
        if IDENTIFIER.fullmatch(name) and not _dunder(name):
            index.setdefault(name, []).append(path)
    return index


def _qualified(line):
    """{name: (segments, relative, tail)} for the names of an import line, read in one pass over the line.

    segments are the package or folder names that lead to the name, the name last; relative says that the
    path starts at the importing file (./x, ../x, .x); tail is the last component of a path written with
    slashes, as order.service in ./order.service. Of two places a name stands in, the longer path counts.
    """
    found = {}
    lead = FROM.match(line)
    after = lead.end() if lead else None
    for match in QUALIFIED.finditer(line):
        raw = match.group(0)
        relative = raw.startswith(".")
        parts = [part for part in re.split(r"[./\\]", raw) if part]
        tail = re.split(r"[/\\]", raw)[-1] if "/" in raw or "\\" in raw else ""
        for number, part in enumerate(parts):
            if not IDENTIFIER.fullmatch(part):
                continue
            segments = parts[:number + 1]
            if lead and len(segments) == 1 and match.start() >= after:
                # from a.b import c: the module leads to the name, and from . import c starts at this file.
                module = lead.group(1)
                segments = [*(item for item in re.split(r"[./]", module) if item), part]
                relative = module.startswith(".")
            known = found.get(part)
            if known is None or (len(segments), relative) > (len(known[0]), known[1]):
                found[part] = (segments, relative, tail if number == len(parts) - 1 or tail.startswith(part) else "")
    return found


def _overlap(path, segments):
    """How many trailing names of an import the path of a file ends with, the file's own name included."""
    parts = posixpath.splitext(path)[0].split("/")
    parts[-1] = stem(path)
    count = 0
    while count < min(len(parts), len(segments)) and parts[-1 - count] == segments[-1 - count]:
        count += 1
    return count


def _nearest(path, targets):
    """The one target in the same folder, else the one that shares most leading folders, else None."""
    if len(targets) == 1:
        return targets[0]
    folder = posixpath.dirname(path)
    same = [target for target in targets if posixpath.dirname(target) == folder]
    if len(same) == 1:
        return same[0]
    here = folder.split("/")

    def shared(target):
        there, count = posixpath.dirname(target).split("/"), 0
        while count < min(len(here), len(there)) and here[count] == there[count]:
            count += 1
        return count

    best = max(map(shared, targets))
    nearest = [target for target in targets if shared(target) == best]
    return nearest[0] if len(nearest) == 1 else None


def _named_file(name, tail, targets):
    """The targets whose file name is the imported name itself: OrderService.ts and not OrderService.test.ts,
    which shares its stem. All targets when none or several are."""
    for wanted in filter(None, (tail, name)):
        exact = [target for target in targets if posixpath.splitext(posixpath.basename(target))[0] == wanted]
        if exact:
            return exact
    return targets


def _imported(path, name, targets, segments, relative, tail):
    """(file, kind) for a name on an import line, or None.

    An import is stated when every package or folder name of the line agrees with the path of one file, or
    when the line says the path starts at the importing file. A line whose packages agree only in part, as
    java.util.List beside the project's own util/List, or that gives no path at all, as import logging,
    states nothing about a project file: a name that is unlikely to be an ordinary word is then a name
    match, like anywhere else in the text.
    """
    targets = _named_file(name, tail, targets)
    if len(segments) >= 2:
        whole = [target for target in targets if _overlap(target, segments) == len(segments)]
        if len(whole) == 1:
            return whole[0], "import"
        if not whole and not relative:
            best = max(_overlap(target, segments) for target in targets)
            partly = [target for target in targets if _overlap(target, segments) == best]
            return (partly[0], "mention") if best >= 2 and len(partly) == 1 and distinctive(name) else None
        targets = whole or targets
    if relative:
        target = _nearest(path, targets)
        return (target, "import") if target else None
    if len(segments) >= 2 or not distinctive(name):
        return None
    target = _nearest(path, targets)
    return (target, "mention") if target else None


def references(path, text, index):
    """{file: "import" or "mention"} for the project files this text names, itself left out."""
    found = {}
    # A file that names its own class names itself. OrderService.test.ts is another file than the
    # OrderService it shares a stem with, and names that one.
    own = posixpath.splitext(posixpath.basename(path))[0]
    for line in text.splitlines():
        line = line[:LINE_LIMIT]
        qualified = _qualified(line) if IMPORTING.match(line) else None
        for name in dict.fromkeys(IDENTIFIER.findall(line)):
            targets = [target for target in index.get(name, ()) if target != path] if name != own else None
            if not targets:
                continue
            if qualified is not None:
                link = _imported(path, name, targets, *qualified.get(name, ([name], False, "")))
            elif distinctive(name):
                target = _nearest(path, _named_file(name, "", targets))
                link = (target, "mention") if target else None
            else:
                continue
            if link and found.get(link[0]) != "import":
                found[link[0]] = link[1]
    return found


def neighbourhood(core, index, read, named, rank, expandable, *, referrers=REFERRERS, ring=RING):
    """The links around the core files: one step out, and one more step from the best connected of those.

    read(path) gives the text of a file or None, named(names) the files that hold one of the names or None when
    no search is available, rank(path) the order in which files are read when there are more than the bound, and
    expandable(path) says whether a linked file is worth a second step (a test is a leaf). Returns
    ({(source, target): kind}, [the files of the second step]). The work is bounded by the arguments, whatever
    the size of the project: at most len(core) + ring + 2 * referrers files are read and two searches are made.
    The second search is what finds a controller from a repository: it names the service, not the repository.
    """
    edges, searched = {}, set()

    def outgoing(path):
        text = read(path)
        if text is not None:
            for target, kind in references(path, text, index).items():
                edges[path, target] = kind

    def incoming(targets):
        """Read the files that name one of the targets, and keep their links to the targets."""
        wanted = set(targets)
        # Every followed file is searched for by its name. What the files found state about a name that is an
        # ordinary word is kept only when it stands on an import line: references() decides that.
        names = sorted({stem(target) for target in wanted
                        if len(stem(target)) >= 3 and IDENTIFIER.fullmatch(stem(target)) and not _dunder(stem(target))}
                       - searched)
        searched.update(names)
        found = named(names) if names else None
        for path in sorted(set(found or ()) - wanted, key=rank)[:referrers]:
            text = read(path)
            if text is None:
                continue
            for target, kind in references(path, text, index).items():
                if target in wanted:
                    edges[path, target] = kind

    def beside(inner):
        """The files outside `inner` that have a link with a file in it, best connected first."""
        touched = {}
        for source, target in edges:
            for one, other in ((source, target), (target, source)):
                if other in inner and one not in inner:
                    touched.setdefault(one, set()).add(other)
        return sorted((path for path in touched if expandable(path)),
                      key=lambda path: (-len(touched[path]), rank(path)))[:ring]

    inner = set(core)
    for path in core:
        outgoing(path)
    incoming(core)
    first = beside(inner)
    for path in first:
        outgoing(path)
    incoming(first)
    return edges, first


def weights(edges, core, first):
    """How strongly each file is tied to the followed files: two for a link with a core file, one for a link
    with a file of the second step."""
    inner, outer, weight = set(core), set(first), {}
    for source, target in edges:
        for one, other in ((source, target), (target, source)):
            gain = 2 if other in inner else 1 if other in outer else 0
            if gain:
                weight[one] = weight.get(one, 0) + gain
    return weight


def reasons(path, edges, followed, limit=2):
    """Why a file is linked, in words: what it imports or names, and what imports or names it."""
    said = []
    for other in followed:
        if kind := edges.get((path, other)):
            said.append(("imports " if kind == "import" else "names ") + stem(other))
        if kind := edges.get((other, path)):
            said.append(("imported by " if kind == "import" else "named by ") + stem(other))
    # What the source states comes before a name match.
    said.sort(key=lambda text: text.startswith("name"))
    return ", ".join(said[:limit])
