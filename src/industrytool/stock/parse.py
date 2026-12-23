"""Read inventory text copied out of the game.

Accepted, one stack per line:

- the inventory list view (select all, copy): tab-separated, name first,
  quantity second (blank for a single unstacked item), then group, size, price...
- ``Name 123``, ``Name x 123``, ``123 x Name``, ``Name<TAB>123`` (Multibuy style)
- a bare ``Name`` (one unit)

Quantities may use ``,`` ``.`` spaces or ``'`` as thousands separators. The same
item on several lines is summed. Names are matched without regard to case.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass, field

_SEPARATORS = re.compile(r"[,.\s\u00a0\u202f']")
_NUMBER = r"\d[\d,.\s\u00a0\u202f']*"
_PATTERNS = (
    re.compile(rf"^(?P<qty>{_NUMBER})\s*[x\u00d7]\s+(?P<name>.+)$", re.IGNORECASE),
    re.compile(rf"^(?P<name>.+?)\s+[x\u00d7]\s*(?P<qty>{_NUMBER})$", re.IGNORECASE),
    re.compile(rf"^(?P<name>.+?)\s+(?P<qty>{_NUMBER})$"),
)


@dataclass
class ParsedStock:
    quantities: dict[int, int] = field(default_factory=dict)
    unknown: list[str] = field(default_factory=list)  # lines with no known item name
    skipped: list[str] = field(default_factory=list)  # known items left out (blueprints)


def parse_quantity(text: str) -> int | None:
    digits = _SEPARATORS.sub("", text.strip())
    return int(digits) if digits.isdigit() else None


def parse_stock(
    text: str,
    resolve: Callable[[str], int | None],
    *,
    skip: Callable[[int], bool] = lambda _: False,
) -> ParsedStock:
    """``resolve`` maps a name to a type id; ``skip`` marks ids to leave out."""
    result = ParsedStock()
    for raw in text.splitlines():
        line = raw.strip()
        if not line:
            continue
        found = _parse_line(line, resolve)
        if found is None:
            result.unknown.append(line)
            continue
        type_id, quantity = found
        if skip(type_id):
            result.skipped.append(line.split("\t")[0].strip())
            continue
        result.quantities[type_id] = result.quantities.get(type_id, 0) + quantity
    return result


def _parse_line(line: str, resolve: Callable[[str], int | None]) -> tuple[int, int] | None:
    if "\t" in line:
        fields = [f.strip() for f in line.split("\t")]
        type_id = resolve(fields[0])
        if type_id is None:
            return None
        rest = fields[1:]
        if not rest or rest[0] == "":
            return type_id, 1
        quantity = parse_quantity(rest[0])
        return (type_id, quantity) if quantity is not None else (type_id, 1)

    type_id = resolve(line)  # names can end in digits or contain " x "
    if type_id is not None:
        return type_id, 1
    for pattern in _PATTERNS:
        match = pattern.match(line)
        if match is None:
            continue
        quantity = parse_quantity(match["qty"])
        type_id = resolve(match["name"].strip())
        if quantity is not None and type_id is not None:
            return type_id, quantity
    return None
