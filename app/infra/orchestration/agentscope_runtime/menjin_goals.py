"""Recognize requests for restricted access records before a tool runs."""

import re

_ACCESS = re.compile(r"(?:进出|出入)(?:门|岗)?(?:核验)?记录|过(?:门|岗)记录|门禁(?:核验)?记录")


def asks_access_records(message: str) -> bool:
    return _ACCESS.search(message) is not None
