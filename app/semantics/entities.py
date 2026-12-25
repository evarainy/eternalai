"""Match only names present in this turn's authorized result."""

import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Literal

from app.semantics.contracts import EntityDimension

_DIGITS = str.maketrans("零〇一二两三四五六七八九", "001223456789")
_NUMBER = re.compile(r"第?([零〇一二两三四五六七八九十百0-9]+)")


def _number(match: re.Match[str]) -> str:
    text = match[1].translate(_DIGITS)
    if text.isdecimal():
        return text
    parts = re.fullmatch(r"(?:(\d)百)?0?(?:(\d?)十)?(\d)?", text)
    if not parts:
        return match[0]
    hundreds, tens, ones = parts.groups()
    tens_value = int(tens or 1) if tens is not None else 0
    return str(int(hundreds or 0) * 100 + tens_value * 10 + int(ones or 0))


def normalize_entity(name: str) -> str:
    return _NUMBER.sub(_number, "".join(name.casefold().split()))


def gate_candidate(needle: str, name: str, app_type: str | None) -> bool:
    """A type match is a clarification candidate, never an exact gate identifier."""
    return bool(needle) and any(
        needle in "".join(field.casefold().split()) for field in (name, app_type or "")
    )


@dataclass(frozen=True, slots=True)
class EntityMatch:
    status: Literal["exact", "ambiguous", "not_found"]
    candidates: tuple[str, ...]


def resolve_entity(
    query: str, rows: Iterable[Mapping[str, object] | str], dimension: EntityDimension,
) -> EntityMatch:
    """Accept projected rows or names. Never promote a substring to an exact entity."""
    key = normalize_entity(query)
    if not key:
        return EntityMatch("not_found", ())
    column = dimension.field.rsplit(".", 1)[-1]
    names: dict[str, str] = {}
    for row in rows:
        value = row if isinstance(row, str) else row.get(column)
        if isinstance(value, str) and value.strip():
            names[value.strip()] = normalize_entity(value)
    keys = {key}
    for alias in dimension.aliases:
        group = {normalize_entity(term) for term in (alias.term, *alias.aliases)}
        if key in group:
            keys.update(group)
    hits = tuple(name for name, normalized in names.items() if normalized in keys)
    if len(hits) == 1:
        return EntityMatch("exact", hits)
    if not hits and not any(char.isdigit() for char in key):
        hits = tuple(name for name, normalized in names.items() if key in normalized)
    return EntityMatch("ambiguous" if hits else "not_found", hits)
