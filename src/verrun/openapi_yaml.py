"""The deterministic YAML subset used by OpenAPI contracts."""

import json
import math
import re


KEY = re.compile(r"""("(?:[^"\\]|\\.)*"|'(?:[^']|'')*'|[^'"\[\]{},][^\n]*?):(?=\s|$)""")
QUOTED = re.compile(r'''"(?:[^"\\]|\\.)*"|'(?:[^']|'')*' ''', re.X)
NUMBER = re.compile(r"-?(?:0|[1-9][0-9]*)(?:\.[0-9]+)?(?:[eE][+-]?[0-9]+)?")
OTHER_NUMBER = re.compile(
    r"[+-]?(?:0[xob][0-9a-fA-F_]+|[0-9]+(?:\.[0-9]*)?(?:[eE][+-]?[0-9]+)?|\.[0-9]+|\.inf|\.nan)",
    re.I,
)
BLOCK = re.compile(r"[|>](?:[+-][1-9]?|[1-9][+-]?)?")
DEPTH = 64


def put(mapping, key, value):
    if not isinstance(key, str) or key in mapping or key == "<<":
        raise ValueError("duplicate or unsupported mapping key")
    mapping[key] = value


class BlockText(str):
    """Opaque description text, never interpreted as a reference or structural identifier."""


def comment(line):
    """Strip a comment outside quoted scalars. Apostrophes in plain words are ordinary text."""
    pos = 0
    while pos < len(line):
        char = line[pos]
        boundary = pos == 0 or line[pos - 1] in " \t:[{,"
        if char in "\"'" and boundary:
            match = QUOTED.match(line, pos)
            if match:
                pos = match.end()
                continue
        if char == "#" and (pos == 0 or line[pos - 1].isspace()):
            return line[:pos].rstrip()
        pos += 1
    return line.rstrip()


def number(raw):
    value = float(raw)
    if not math.isfinite(value):
        raise ValueError("non-finite numeric scalar")
    return value


def plain(raw, *, key=False):
    if (not raw or raw[0] in "&*!@%`>|'\":[{"
            or re.match(r"[-?:](?:\s|$)", raw) or raw.startswith("#") or re.search(r":(?:\s|$)", raw)):
        raise ValueError("unsupported YAML scalar")
    if key:
        return raw
    if raw.lower() in {"null", "true", "false"} or raw == "~":
        return {"null": None, "true": True, "false": False, "~": None}[raw.lower()]
    if NUMBER.fullmatch(raw):
        return json.loads(raw, parse_float=number)
    if OTHER_NUMBER.fullmatch(raw):
        raise ValueError("unsupported numeric YAML scalar")
    return raw


class Flow:
    def __init__(self, raw):
        self.raw = raw
        self.pos = 0

    def next(self):
        while self.pos < len(self.raw) and self.raw[self.pos].isspace():
            self.pos += 1
        return self.raw[self.pos:self.pos + 1]

    def take(self, token):
        if self.next() != token:
            raise ValueError("invalid YAML flow collection")
        self.pos += 1

    def scalar(self, stops="", *, key=False):
        if self.next() in ('"', "'"):
            match = QUOTED.match(self.raw, self.pos)
            if not match:
                raise ValueError("unterminated YAML quote")
            self.pos = match.end()
            text = match[0]
            return json.loads(text) if text.startswith('"') else text[1:-1].replace("''", "'")
        start = self.pos
        while self.pos < len(self.raw) and self.raw[self.pos] not in stops:
            self.pos += 1
        return plain(self.raw[start:self.pos].rstrip(), key=key)

    def value(self, depth, *, nested=False):
        if depth > DEPTH:
            raise ValueError("YAML nesting limit")
        token = self.next()
        if token not in ("{", "["):
            return self.scalar(",[]{}" if nested else "")
        self.pos += 1
        mapping = token == "{"
        end = "}" if mapping else "]"
        result = {} if mapping else []
        while self.next() != end:
            if mapping:
                quoted = self.next() in ('"', "'")
                key = self.scalar(":,[]{}", key=True)
                self.take(":")
                if not quoted and not self.raw[self.pos:self.pos + 1].isspace():
                    raise ValueError("plain YAML flow keys require a space after the colon")
                put(result, key, self.value(depth + 1, nested=True))
            else:
                result.append(self.value(depth + 1, nested=True))
            if self.next() == end:
                break
            self.take(",")
        self.take(end)
        return result


class YAML:
    def __init__(self, text):
        self.lines = text.split("\n")
        self.pos = 0

    def peek(self):
        while self.pos < len(self.lines):
            raw = self.lines[self.pos].rstrip("\r")
            body = raw.lstrip(" ")
            if body.startswith("\t"):
                raise ValueError("tab indentation in YAML")
            if text := comment(body):
                return len(raw) - len(body), text
            self.pos += 1
        return -1, ""

    def value(self, text, indent, depth, *, indentless=False):
        if not text:
            child, line = self.peek()
            if child > indent or (indentless and child == indent and sequence(line)):
                return self.node(child, depth + 1)
            return None
        if BLOCK.fullmatch(text):
            indicator = next((int(c) for c in text if c.isdigit()), None)
            minimum = indent + indicator if indicator is not None else None
            while self.pos < len(self.lines):
                raw = self.lines[self.pos]
                if raw.strip():
                    level = len(raw) - len(raw.lstrip(" "))
                    if level <= indent:
                        break
                    if minimum is None:
                        minimum = level
                    if level < minimum:
                        raise ValueError("inconsistent YAML block scalar indentation")
                self.pos += 1
            return BlockText("")
        if text.startswith(("[", "{")):
            lines = [text]
            while (child := self.peek())[0] > indent or (
                    child[0] == indent and child[1].startswith(("]", "}"))):
                lines.append(child[1])
                self.pos += 1
            text = "\n".join(lines)
        flow = Flow(text)
        value = flow.value(depth)
        if flow.next():
            raise ValueError("unexpected YAML content after scalar")
        return value

    def pair(self, mapping, text, indent, depth):
        match = KEY.match(text)
        if not match:
            raise ValueError("expected a YAML mapping entry")
        key = Flow(match[1]).scalar(key=True)
        put(mapping, key, self.value(text[match.end():].lstrip(), indent, depth, indentless=True))

    def node(self, indent, depth):
        if depth > DEPTH:
            raise ValueError("YAML nesting limit")
        _, line = self.peek()
        if not sequence(line):
            mapping = {}
            while (item := self.peek())[0] == indent and item[1] != "...":
                self.pos += 1
                self.pair(mapping, item[1], indent, depth)
            return mapping
        items = []
        while (item := self.peek())[0] == indent and sequence(item[1]):
            self.pos += 1
            text = item[1][1:].lstrip()
            if KEY.match(text):
                # Compact sequence mapping: the dash is followed by the first key on the same line.
                child = indent + len(item[1]) - len(text)
                mapping = {}
                self.pair(mapping, text, child, depth + 1)
                while (item := self.peek())[0] == child:
                    self.pos += 1
                    self.pair(mapping, item[1], child, depth + 1)
                items.append(mapping)
            else:
                items.append(self.value(text, indent, depth))
        return items


def sequence(line):
    return line == "-" or line.startswith("- ")


def loads(text):
    parser = YAML(text)
    if parser.peek() == (0, "---"):
        parser.pos += 1
    indent, _ = parser.peek()
    if indent != 0:
        raise ValueError("expected one YAML document")
    result = parser.node(0, 0)
    if parser.peek() == (0, "..."):
        parser.pos += 1
    if parser.peek()[1]:
        raise ValueError("unsupported YAML document")
    return result
