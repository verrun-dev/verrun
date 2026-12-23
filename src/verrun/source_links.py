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

IDENTIFIER = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
# A line that states a dependency. A sentence that merely starts with one of the words is not one.
IMPORTING = re.compile(
    r"\s*(?:import\b|from\s+[\w./]+\s+import\b|using\s+[\w.=\s]+;|use\s+[\w:\\{}, ]+;|"
    r"(?:require|include)\w*\s*[(\"'<]|#\s*include\b|export\b.*\bfrom\b)")
FROM = re.compile(r"\s*from\s+([\w./]+)\s+import\b")
READ_LIMIT = 65536  # bytes of one file that are read for its references
LINE_LIMIT = 1000   # characters of one line: each name on a line is looked up in the line again
REFERRERS = 48      # files naming a followed file that are read to learn which one they name
RING = 8            # linked files that are followed one step further


def stem(path):
    """The name a file is known by in other files: its name up to the first dot."""
    return posixpath.basename(path).split(".", 1)[0]


def distinctive(name):
    """A name that is unlikely to be an ordinary word: mixed case, an underscore or a digit."""
    return len(name) >= 4 and (name[1:] != name[1:].lower() or "_" in name or any(c.isdigit() for c in name))


def stem_index(code):
    """Every file by the name other files would use for it. Two files can share one name."""
    index = {}
    for path in code:
        name = stem(path)
        if IDENTIFIER.fullmatch(name):
            index.setdefault(name, []).append(path)
    return index


def _segments(line, name):
    """The package or folder names that lead to `name` on an import line, the name last."""
    if found := FROM.match(line):
        lead = [part for part in re.split(r"[./]", found.group(1)) if part]
        if lead and lead[-1] != name:
            return [*lead, name]
    qualified = re.search(r"[\w./\\-]*(?<![\w])" + re.escape(name) + r"(?![\w])", line)
    parts = re.split(r"[./\\]", qualified.group(0)) if qualified else [name]
    return [part for part in parts if part] or [name]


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


def _imported(path, line, name, targets):
    """The file an import line names, or None when the line leads outside the project or to several files."""
    segments = _segments(line, name)
    if len(segments) == 1:
        return targets[0] if len(targets) == 1 else _nearest(path, targets)
    # A qualified name must agree with the folders too: java.util.List is not the project's own List.
    best = max(_overlap(target, segments) for target in targets)
    matching = [target for target in targets if _overlap(target, segments) == best]
    return matching[0] if best >= 2 and len(matching) == 1 else None


def references(path, text, index):
    """{file: "import" or "mention"} for the project files this text names, itself left out."""
    found = {}
    for line in text.splitlines():
        line = line[:LINE_LIMIT]
        importing = bool(IMPORTING.match(line))
        for name in dict.fromkeys(IDENTIFIER.findall(line)):
            targets = index.get(name)
            if not targets:
                continue
            if importing:
                target = _imported(path, line, name, targets)
            elif distinctive(name):
                target = targets[0] if len(targets) == 1 else _nearest(path, targets)
            else:
                continue
            if target and target != path and found.get(target) != "import":
                found[target] = "import" if importing else "mention"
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
        names = sorted({stem(target) for target in wanted if distinctive(stem(target))} - searched)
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
