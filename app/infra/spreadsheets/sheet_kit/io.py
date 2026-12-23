from collections.abc import Iterable
from io import BytesIO
from typing import Any

from openpyxl import load_workbook  # type: ignore[import-untyped]

from . import data, log
from .table import Table


class Workbook:
    def __init__(self, content: bytes):
        self.book = load_workbook(BytesIO(content), data_only=False)

    def table(
        self,
        sheet: str,
        *,
        header_rows: Iterable[int],
        first_row: int,
        cols: str,
        footer_rows: Iterable[int] = (),
    ) -> Table:
        return Table(self.book[sheet], header_rows, first_row, footer_rows, cols)


_workbook: Workbook | None = None
output: tuple[dict[str, Any], bytes] | None = None


def initialize(content: bytes, snapshots: dict[str, list[dict[str, Any]]]) -> None:
    global _workbook, output
    _workbook = output = None
    log.reset()
    data.snapshots.clear()
    _workbook = Workbook(content)
    data.snapshots.update(snapshots)


def open() -> Workbook:
    if _workbook is None:
        raise RuntimeError("no_workbook")
    return _workbook


def save() -> None:
    global output
    stream = BytesIO()
    open().book.save(stream)
    output = (log.report(), stream.getvalue())
