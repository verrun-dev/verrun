"""Suggest module-local Liquibase masters and conventional Spring Flyway locations."""
from collections import defaultdict
import json
import re
from xml.etree import ElementTree

from verrun.proposal_common import CUT

RESOURCE = re.compile(r"(?:[^/]+/)?src/main/resources/")
CONFIG = re.compile(r"(?:config/)?application(?:-[^/]+)?\.(?:properties|ya?ml)")
MASTER = re.compile(r"classpath:/?(db/changelog/[A-Za-z0-9][A-Za-z0-9_.-]*\.xml)")
# Proposal helpers cannot import engine modules. Keep this subset of migration_conventions.VERSIONED
# limited to a single conventional folder. The engine still validates each version and the SQL.
FLYWAY = re.compile(r"db/migration/V[0-9]+(?:[._][0-9]+)*__[^/]+\.sql")
MAX_MODULES = 8


def spring_location(name, text, tool):
    """Accept flat properties or plain two-space mappings. Leave dynamic settings to the owner."""
    properties = name.endswith(".properties")
    seen, parents = set(), []
    target = "db/migration" if tool == "flyway" else None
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
        if not properties and not value:
            if normalized.startswith(f"spring.{tool}."):
                return None
            parents.append(field[1])
            continue
        if tool == "liquibase" and normalized.startswith("spring.liquibase."):
            if key != "spring.liquibase.change-log" or not (match := MASTER.fullmatch(value.strip())):
                return None
            target = match[1]
        elif tool == "flyway" and normalized.startswith("spring.flyway"):
            if key == "spring.flyway.enabled" and value.strip().lower() == "true":
                continue
            if key != "spring.flyway.locations" or not re.fullmatch(r"classpath:/?db/migration", value.strip()):
                return None
        elif not properties and value.startswith(("&", "*", "{", "|", ">")):
            return None
    return target


def proposal(bases, inventory, names, read):
    """Bound the number of resource reads independently of repository size."""
    roots = {base + "src/main/resources/" for base in bases}
    configs, liquibase, flyway = defaultdict(list), set(), defaultdict(list)
    for name in inventory:
        path = RESOURCE.match(name)
        if not path or (root := path[0]) not in roots:
            continue
        relative = name[len(root):]
        if CONFIG.fullmatch(relative):
            configs[root].append(relative)
        elif relative.startswith("db/changelog/") and relative.endswith(".xml"):
            liquibase.add(root)
        elif relative.startswith("db/migration/"):
            flyway[root].append(relative)
    candidates = liquibase | flyway.keys()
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
        config, settings = "", ""
        if configs[root]:
            config = configs[root][0]
            if len(configs[root]) != 1 or config not in {"application.properties", "application.yml",
                                                         "application.yaml"}:
                continue
            settings = whole(root + config)
            if settings is None:
                continue
        if (root in flyway and all(root + path in allowed and FLYWAY.fullmatch(path) for path in flyway[root])
                and spring_location(config, settings, "flyway")):
            lines.extend(['[[quality.migrations]]', 'tool = "flyway"',
                          f'locations = [{json.dumps(root + "db/migration")}]', ""])
            notes.append(f"Versioned SQL in {root}db/migration. Confirm the Flyway location "
                         "and the integration reports that exercise it")
            del flyway[root]
        if root not in liquibase:
            continue
        master = spring_location(config, settings, "liquibase")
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
        liquibase.remove(root)
    if flyway:
        notes.append("Review unconfirmed db/migration locations manually before changing Flyway migrations")
    if liquibase:
        notes.append("Review unconfirmed db/changelog locations manually before changing migrations")
    return lines, notes
