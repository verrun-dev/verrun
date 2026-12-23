"""Suggest module-local Liquibase layouts from literal Spring settings only."""
from collections import defaultdict
import json
import re
from xml.etree import ElementTree

from verrun.proposal_common import CUT

RESOURCE = re.compile(r"(?:[^/]+/)?src/main/resources/")
CONFIG = re.compile(r"(?:config/)?application(?:-[^/]+)?\.(?:properties|ya?ml)")
MASTER = re.compile(r"classpath:/?(db/changelog/[A-Za-z0-9][A-Za-z0-9_.-]*\.xml)")
MAX_MODULES = 8


def declared_master(name, text):
    """Accept flat properties or plain two-space mappings. Leave dynamic settings to the owner."""
    properties = name.endswith(".properties")
    seen, parents = set(), []
    target = None
    for line in text.splitlines():
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        if "\\" in line or "\t" in line:
            return None
        if properties:
            field = re.fullmatch(r" *([\w.-]+) *[=:] *(.*)", line)
        else:
            field = re.fullmatch(r" *([\w.-]+):(?: +(.*))?", line)
        if not field:
            return None
        key, value = field.groups()
        if not properties:
            spaces = len(line) - len(line.lstrip(" "))
            if spaces % 2 or spaces // 2 > len(parents):
                return None
            parents = parents[:spaces // 2]
            key = ".".join([*parents, key])
        normalized = key.replace("-", "").replace("_", "").lower()
        if normalized in seen or normalized.startswith(("spring.config", "spring.profiles")):
            return None
        seen.add(normalized)
        if normalized.startswith("spring.liquibase.") and key != "spring.liquibase.change-log":
            return None
        if not properties and not value:
            parents.append(field[1])
            continue
        if normalized == "spring.liquibase.changelog":
            if key != "spring.liquibase.change-log" or not (match := MASTER.fullmatch(value.strip())):
                return None
            target = match[1]
        elif not properties and value.startswith(("&", "*", "{", "|", ">")):
            return None
    return target


def proposal(bases, inventory, names, read):
    """Bound the number of resource reads independently of repository size."""
    roots = {base + "src/main/resources/" for base in bases}
    configs, candidates = defaultdict(list), set()
    for name in inventory:
        path = RESOURCE.match(name)
        if not path or (root := path[0]) not in roots:
            continue
        relative = name[len(root):]
        if CONFIG.fullmatch(relative):
            configs[root].append(relative)
        elif relative.startswith("db/changelog/") and relative.endswith(".xml"):
            candidates.add(root)
    if not candidates:
        return [], []
    allowed = set(names).intersection(inventory)

    def whole(name):
        try:
            value = read(name) if name in allowed else None
        except (OSError, UnicodeError):
            return None
        return value if value and not CUT.search(value) else None

    lines, notes = [], []
    for root in sorted(candidates)[:MAX_MODULES]:
        if len(configs[root]) != 1:
            continue
        config, = configs[root]
        if config not in {"application.properties", "application.yml", "application.yaml"}:
            continue
        master = declared_master(config, whole(root + config) or "")
        if not master or not (xml := whole(root + master)) or "<!DOCTYPE" in xml or "<!ENTITY" in xml:
            continue
        try:
            element = ElementTree.fromstring(xml)
        except (ElementTree.ParseError, ValueError):
            continue
        if element.tag not in ("databaseChangeLog", "{http://www.liquibase.org/xml/ns/dbchangelog}databaseChangeLog"):
            continue
        lines.extend(['[[quality.migrations]]', 'tool = "liquibase"',
                      f'locations = [{json.dumps(root + "db/changelog")}]',
                      f'master = {json.dumps(root + master)}', ""])
        notes.append(f"{root}{config} names {root}{master}. Confirm the Liquibase location "
                     "and the integration reports that exercise it")
    if len(notes) < len(candidates):
        notes.append("Review unconfirmed db/changelog locations manually before changing migrations")
    return lines, notes
