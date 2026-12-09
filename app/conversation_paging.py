"""Cursor encoding shared by the owner's REST and Chat conversation lists."""

from __future__ import annotations

import base64
from datetime import datetime
from uuid import UUID

from app.ports.conversation_history import HistoryCursor


def encode_history_cursor(updated_at: datetime, row_id: UUID) -> str:
    cursor = f"{updated_at.isoformat()}|{row_id}"
    return base64.urlsafe_b64encode(cursor.encode()).decode().rstrip("=")


def decode_history_cursor(cursor: str) -> HistoryCursor:
    padded = cursor + "=" * (-len(cursor) % 4)
    decoded = base64.b64decode(padded, altchars=b"-_", validate=True).decode()
    timestamp, row_id = decoded.split("|")
    updated_at = datetime.fromisoformat(timestamp)
    if updated_at.tzinfo is None:
        raise ValueError("conversation_cursor_invalid")
    return updated_at, UUID(row_id)
