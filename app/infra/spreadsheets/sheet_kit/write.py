import math
from typing import Any


def write(cell: Any, value: Any) -> None:
    if isinstance(value, float) and not math.isfinite(value):
        raise ValueError("non_finite_number")
    if isinstance(value, (float, int)) and abs(value) > 10**15:
        value = str(value)
    if cell.data_type == "f":
        cell.parent.parent.calculation.fullCalcOnLoad = True
    cell.value = value
    if isinstance(value, str):
        cell.data_type = "s"


def formula(cell: Any, expr: str) -> None:
    cell.value = expr if expr.startswith("=") else "=" + expr
    cell.parent.parent.calculation.fullCalcOnLoad = True
