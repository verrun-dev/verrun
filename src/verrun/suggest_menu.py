"""Presentation limits and numbering for one already checked suggestion result."""
from dataclasses import dataclass

SHOWN, ACCEPTED = 3, 5  # default menu size and maximum rows checked from one answer


@dataclass(frozen=True)
class Menu:
    shown: tuple
    repeated: int
    more: int


def menu(found, limit=SHOWN):
    """Group only identical checked rows. The original answer and its analysis indices stay intact."""
    rows = found["suggestions"]
    distinct = []
    for item in rows:  # at most ACCEPTED, and the complete row includes the request and evidence
        if item not in distinct:
            distinct.append(item)
    shown = tuple(distinct[:limit])
    return Menu(shown, len(rows) - len(distinct), len(distinct) - len(shown))
