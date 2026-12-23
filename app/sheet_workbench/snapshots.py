"""Extract only the same approved display data as one-click dataset export."""

import json
from collections.abc import Iterator
from typing import Any

from app.chat_sources import LOCAL_READS, mask_personal_numbers
from app.credential_markers import has_credential_assignment, has_display_text_credential_marker
from app.ports.sheet_workbench import Snapshot
from app.turn_datasets import DATASET_MAX_BYTES, DATASET_MAX_ROWS, _dataset_paths


def unsafe_text(value: str) -> bool:
    return has_credential_assignment(value) or has_display_text_credential_marker(value)


def preview(value: Any) -> str:
    text = str(value)
    return "已脱敏" if unsafe_text(text) else mask_personal_numbers(text)[:120]


def extract(capability: str, label: str, projected: dict[str, Any]) -> Iterator[Snapshot]:
    payload = (
        projected.get("data")
        if capability in LOCAL_READS or {"summary", "data"} <= projected.keys()
        else projected
    )
    if not isinstance(payload, dict):
        return
    coverage = projected.get("coverage")
    truncated = projected.get("is_complete") is False or (
        isinstance(coverage, dict)
        and (coverage.get("has_more") is True or coverage.get("truncated") is True)
    )
    for path, records in _dataset_paths(payload):
        rows = [
            {
                key: value
                for key, value in row.items()
                if key != "actions"
                and 0 < len(key) <= 80
                and not unsafe_text(key)
                and (
                    value is None
                    or type(value) in (int, float, bool)
                    or (isinstance(value, str) and not unsafe_text(value))
                )
            }
            for row in records[:DATASET_MAX_ROWS]
        ]
        fields = list(dict.fromkeys(key for row in rows for key in row))
        if not fields or len(json.dumps(rows, ensure_ascii=False).encode()) > DATASET_MAX_BYTES:
            continue
        samples = [
            {
                key: preview(value) if isinstance(value, str) or (
                    type(value) is int and len(str(value)) >= 11
                ) else value
                for key, value in row.items()
            }
            for row in rows[:3]
        ]
        observed = projected.get("observed_at") or projected.get("read_at")
        yield Snapshot(
            dataset_id="pending",
            label=preview(f"{label} · {path}"),
            fields=fields,
            samples=samples,
            rows=rows,
            row_count=len(rows),
            observed_at=preview(observed)[:64] if observed else None,
            truncated=truncated or len(rows) < len(records),
        )


def hint(item: Snapshot) -> str:
    samples = json.dumps(item.samples, ensure_ascii=False, separators=(",", ":"))
    partial = "，已截断" if item.truncated else ""
    return (
        f"数据集 {item.dataset_id}（{item.label} · {item.row_count} 行{partial} · "
        f"精确字段名 {json.dumps(item.fields, ensure_ascii=False)} · "
        f"前3条脱敏样本 {samples[:900]}）"
    )
