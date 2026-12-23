from collections.abc import Iterable, Mapping
from difflib import SequenceMatcher
from unicodedata import normalize

from .log import header_mapping, unmatched


def normalized(name: object) -> str:
    return "".join(normalize("NFKC", str(name)).casefold().split()) if name is not None else ""


def candidates(name: str, labels: Mapping[str, str], *, fuzzy: bool) -> list[str]:
    if not name:
        return []
    exact = [k for k, v in labels.items() if v == name]
    if exact:
        return exact
    contained = [k for k, v in labels.items() if v and (v in name or name in v)]
    if contained or not fuzzy:
        return contained
    return [k for k, v in labels.items() if SequenceMatcher(None, name, v).ratio() >= 0.8]


def match(source_names: Iterable[str], header_map: Mapping[str, str]) -> dict[str, str]:
    labels = {k: normalized(v) for k, v in header_map.items()}
    result: dict[str, str] = {}
    for name in source_names:
        hits = candidates(normalized(name), labels, fuzzy=True)
        if len(hits) == 1:
            result[name] = hits[0]
        else:
            unmatched.append({"name": name, "candidates": hits})
    header_mapping.update(result)
    return result
