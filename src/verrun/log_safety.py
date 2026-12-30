"""Redact text for the terminal, saved history and provider logs."""
import json
import os
import re
import shutil
import stat

from .core import atomic_write, require
from .providers import CREDENTIAL_VALUE, redact


LOG_DEPTH = 4  # levels of escaped JSON inside a saved log that are checked; fixed, not a setting
OMITTED = "[omitted: nested too deep]"
WITHHELD = "[log withheld: redaction failed]"
# One quoted stretch, never across a real line break. Without a closing quote, as in an event that was cut off, it ends
# with the line: looking for another start in it would take time that grows with the square of its length.
QUOTED = re.compile(r'"((?:[^"\\\n]+|\\.)*)("?)')
# A redacted value that goes on in an escaped character a credential can have: / + - . = _ ~, a digit or a letter.
PARTLY = re.compile(r"\[redacted\]\\+(?:/|u00(?:2[bdef]|3[0-9d]|[46][1-9a-f]|[57][0-9a]|5f|7e))", re.I)
ESCAPE = re.compile(r'\\(?:u[0-9a-fA-F]{4}|.)', re.S)
ESCAPED = {'"': '"', "\\": "\\", "/": "/", "b": "\b", "f": "\f", "n": "\n", "r": "\r", "t": "\t"}


# A break in a credential of saved text: line breaks with the blanks around them, real or as the escapes of JSON. The
# checks that refuse an edit keep the stricter one-line pattern. Every repetition here is possessive, so that no text
# takes more than one pass.
# Keep horizontal padding separate. A possessive prefix must not consume a Unicode line break.
HORIZONTAL = r"(?:[^\S\r\n\x85\u2028\u2029]|\\++(?:t|u0009))"
LINE_CHARS = r"[\r\n\x85\u2028\u2029]"
LINE_ESCAPE = r"(?:[nr]|u000[ad]|u0085|u202[89])"
GAP = rf"(?:{HORIZONTAL}*+(?:{LINE_CHARS}|\\++{LINE_ESCAPE})(?:{HORIZONTAL}|{LINE_CHARS}|\\++{LINE_ESCAPE})*+)"
BREAK = re.compile(GAP, re.I)
# Test only one escape marker at each offset, including in long runs of backslashes.
LINE = re.compile(rf"{LINE_CHARS}|\\{LINE_ESCAPE}", re.I)


def broken_credential(characters, *labels, start=r"(?:\b|(?<=\\[nrt]))", after=""):
    """A label and a value of these characters, with breaks anywhere in them."""
    label = "|".join(f"{GAP}?+".join(map(re.escape, label)) for label in labels)
    return re.compile(rf"{start}(?:{label})(?:{after or GAP + '?+'})"
                      rf"(?P<value>[{characters}]++(?:{GAP}[{characters}]++)*+)(?P<padding>=*+)", re.I)


# The forms of CREDENTIAL_VALUE: the pattern, and how many characters its value has at least.
BROKEN = ((broken_credential(r"A-Za-z0-9_\-", "sk-", "ghp_", "AIza"), 12),
          (broken_credential(r"A-Za-z0-9_.\-", "eyJ"), 22),
          (broken_credential(r"A-Za-z0-9_.~+/\-", "Bearer", start="",
                             after=rf"{GAP}|{HORIZONTAL}++"), 20))
# A quote or backslash ends an address: past it is another value of a JSON event.
BROKEN_URL = re.compile(rf""":{GAP}?+/{GAP}?+/{GAP}?+(?P<user>[^/\s:@"\\]++(?:{GAP}[^/\s:@"\\]++)*+){GAP}?+:"""
                        rf"""(?P<rest>(?:[^/\s"\\]++|{GAP})++)""", re.I)
# Words, names and numbers, also joined as in Content-Type, 2026-12-16 or src/main/OrderService2.kt. Random
# characters rarely look like it.
WORD = r"(?:[A-Z]?[a-z]{1,16}+(?:[A-Z][a-z]{1,16}+)*+[0-9]{0,4}+|[A-Z]{1,16}+|[0-9]{1,11}+)"
ORDINARY = re.compile(rf"[-_./]*+{WORD}(?:[-_./]++{WORD})*+[-_./]*+")
PORT = re.compile(r"[0-9]{2,5}")


def broken_spans(text):
    """Where the text holds a credential that breaks run through, as (start, end).

    Ordinary text is told from a part of a value by its look only. A label before nothing but ordinary words is no
    credential. A first line that is long enough to be a whole credential ends before ordinary lines: when nothing else
    follows it, or when three or more of them close the run. In every other case all the parts count. So lines without
    blanks after a credential can go with it, and a last part that looks like a word can stay after a whole first line."""
    for pattern, least in BROKEN:
        position = 0
        while match := pattern.search(text, position):
            begin, end = match.span("value")
            gaps = [gap.span() for gap in BREAK.finditer(text, begin, end)]
            parts = list(zip([begin, *(after for _, after in gaps)], [*(before for before, _ in gaps), end]))
            if sum(after - before for before, after in parts) < least:
                position = begin  # another label can start inside what is too short for this one
                continue
            last = max((at for at, part in enumerate(parts) if not ORDINARY.fullmatch(text, *part)), default=None)
            whole, closing = parts[0][1] - parts[0][0] >= least, len(parts) - 1 - (last or 0)
            # One or two ordinary lines after a part that is not ordinary can be the end of the value. More are not.
            stop = parts[last or 0][1] if whole and (closing >= 3 or closing and not last) else match.end()
            if last is not None and LINE.search(text, match.start(), stop):
                yield begin if pattern is BROKEN[-1][0] else match.start(), stop
            # Every label before the end has its value up to the same end. Only a label that is the end itself, as
            # Bearer before a space can be, has another one.
            position, left = end, len("Bearer")
            for before, after in reversed(parts):
                position = max(before, after - left)
                left -= after - position
                if not left:
                    break
            position = max(position, begin)
    position = 0
    while match := BROKEN_URL.search(text, position):
        position = match.start("user")  # the next address can start in what this one took
        rest = match["rest"]
        at, first = rest.rfind("@"), re.match(r"[^\s\\]*", rest)[0]
        # host:8080 at the end of a line, also as [::1]:8080 or with a full stop after it, has no user and password
        port = at > len(first) and not LINE.search(match["user"]) and PORT.fullmatch(first.rstrip(".,;:!?)]}>'`").rpartition(":")[2])
        if (at > 0 and not port and BREAK.sub("", rest[:at])
                and LINE.search(text, match.start(), match.start("rest") + at)):
            yield match.start("user"), match.start("rest") + at + 1


def printable(text, keep=""):
    """Text from a test report for the terminal: a character the terminal would act on becomes a ?. The spaces that
    numbers are written with in some languages stay."""
    return "".join(c if c in keep or c in "\u00a0\u202f" or c.isprintable() else "?" for c in str(text))


def redact_saved(text):
    """redact for text that is saved to be read later, where a credential can run over several lines."""
    spans = [(found.end("bearer") if found["bearer"] else found.start(), found.end())
             for found in CREDENTIAL_VALUE.finditer(text)]
    kept, position = [], 0
    for start, end in sorted([*spans, *broken_spans(text)]):
        if start >= position:
            kept += [text[position:start], "[redacted]"]
        position = max(position, end)
    return "".join([*kept, text[position:]])


def redact_history(text):
    """Redact saved evidence without altering whitespace outside credentials."""
    text = redact_saved(text)
    # Match Bearer values on a copy with single-character whitespace substitutions.
    # The offsets still point into the original text, even across a line break.
    spaced = re.sub(r"\s", " ", text)
    spans = [(match.end("bearer"), match.end())
             for match in CREDENTIAL_VALUE.finditer(spaced) if match["bearer"]]
    for start, end in reversed(spans):
        text = text[:start] + "[redacted]" + text[end:]
    return text


CONTROL_SPACES = dict.fromkeys(map(ord, "\v\f\x1c\x1d\x1e\x1f"))


def diagnostic_line(text):
    """Make one line before the caller limits its length. A control space can separate a Bearer label
    from its value or split the value itself. Withhold the line when either reading reveals a credential."""
    kept = "".join(c for c in text if c.isprintable() or c.isspace())
    joined = kept.translate(CONTROL_SPACES)
    safe = redact_history(kept)
    if kept != joined and (safe != kept or redact_history(joined) != joined):
        return "[redacted]"
    return redact(" ".join(safe.split()))


def unescape(inner):
    """The text of a quoted stretch without its JSON escapes. An invalid escape stays as it is."""
    try:
        return json.loads('"' + inner + '"', strict=False)
    except ValueError:
        def one(match):
            escape = match.group(0)
            if len(escape) == 6:
                return chr(int(escape[2:], 16))
            return ESCAPED.get(escape[1], escape)
        return ESCAPE.sub(one, inner)


def log_text(text, clean=redact):
    """The saved copy of provider output: every quoted stretch is redacted raw and with its JSON escapes decoded.

    Escaped JSON inside a stretch is checked down to LOG_DEPTH levels; deeper text is left out. A stretch is
    written again, re-escaped, only when it held a credential. A credential that is still found in the decoded
    result withholds the whole log."""
    def walk(raw, depth):
        def stretch(match):
            inner = match.group(1)
            decoded = unescape(inner)
            if decoded == inner:
                return match.group(0)
            if depth == 0:
                cleaned = OMITTED if unescape(decoded) != decoded else clean(decoded)
            else:
                cleaned = walk(decoded, depth - 1)
            if cleaned == decoded:
                return match.group(0)
            return json.dumps(cleaned, ensure_ascii=True)[:None if match.group(2) else -1]
        # Decoded first: redacting the raw text could take only the part of a value up to an escape inside it, and the
        # rest would look like nothing.
        return clean(QUOTED.sub(stretch, raw))
    result = walk(text, LOG_DEPTH)
    flat = result
    for _ in range(4 * LOG_DEPTH):  # decode again until nothing changes: a missed pairing of quotes still gets checked
        if clean(flat) != flat or PARTLY.search(flat):
            return WITHHELD
        decoded = unescape(flat)
        if decoded == flat:
            break
        flat = decoded
    else:  # still changing after the last round: nested too deep to check, so the log is withheld
        return WITHHELD
    return result


def saved_log(raw):
    """The bytes of a log file. Any failure of the redaction withholds the log instead of saving it raw."""
    try:
        return log_text(raw, redact_saved).encode()
    except Exception:
        return WITHHELD.encode()


def read_regular(path):
    """The bytes of a regular file. Never follows a link and never waits for a pipe, also when one appears just now."""
    descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    try:
        require(stat.S_ISREG(os.fstat(descriptor).st_mode), "not a regular file")
        with os.fdopen(descriptor, "rb", closefd=False) as file:
            return file.read()
    finally:
        os.close(descriptor)


def clean_native_log(path):
    """Replace the log a provider wrote itself by its cleaned copy. Returns whether no raw log is left.

    No error gets out: the caller still has the record of the call to save and the snapshot to delete. An interruption
    does, after the raw log is removed."""
    try:
        if not os.path.lexists(path):
            return True
        if path.is_symlink():  # a link is removed, and what it names is never opened
            path.unlink()
            return True
        if path.is_dir():
            shutil.rmtree(path)
        try:
            saved = saved_log(read_regular(path).decode(errors="replace"))
        except Exception:
            saved = WITHHELD.encode()
        atomic_write(path, saved)
        return True
    except BaseException as error:
        try:
            path.unlink(missing_ok=True)
        except OSError:
            return False
        if not isinstance(error, Exception):
            raise
        return True
