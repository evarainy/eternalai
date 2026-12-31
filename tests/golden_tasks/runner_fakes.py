"""Counting values for Golden runner meta-tests."""

from typing import Any


class CanaryValue:
    def __init__(self, marker: str) -> None:
        self.marker = marker
        self.str_calls = 0
        self.repr_calls = 0

    def __str__(self) -> str:
        self.str_calls += 1
        return self.marker

    def __repr__(self) -> str:
        self.repr_calls += 1
        return self.marker


class CountingDump:
    def __init__(self, value: Any) -> None:
        self.value = value
        self.call_count = 0

    def model_dump(self) -> Any:
        self.call_count += 1
        return self.value
