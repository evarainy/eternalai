from __future__ import annotations

import importlib.util
from pathlib import Path
from types import ModuleType


def load_migration(name: str, path: Path, error_message: str) -> ModuleType:
    """Each caller replaces op, so always execute a fresh module."""
    spec = importlib.util.spec_from_file_location(name, path)
    if spec is None or spec.loader is None:
        raise AssertionError(error_message)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class OperationsRecorder:
    def __init__(self) -> None:
        self.calls: list[tuple[str, tuple[object, ...], dict[str, object]]] = []

    def create_table(self, *args: object, **kwargs: object) -> None:
        self.calls.append(("create_table", args, kwargs))

    def create_index(self, *args: object, **kwargs: object) -> None:
        self.calls.append(("create_index", args, kwargs))

    def drop_index(self, *args: object, **kwargs: object) -> None:
        self.calls.append(("drop_index", args, kwargs))

    def drop_table(self, *args: object, **kwargs: object) -> None:
        self.calls.append(("drop_table", args, kwargs))
