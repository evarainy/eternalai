"""Grant-scoped retention. No payload traversal or serialization while disabled."""

import json
import re
import secrets
from typing import Any
from uuid import uuid4

from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.ports.trace import (
    REDACTED_TRACE_VALUE,
    L2DestructionAudit,
    L2DetailRecord,
    L2RetentionGrant,
    redact_trace_attributes,
)
from app.user_memories import sensitive_kind

_PRIVATE = re.compile(r"memor(?:y|ies)|thinking|reasoning|<think\b|个人记忆|本人记忆", re.I)
_CREDENTIAL = re.compile(
    r"password|passwd|bearer\s|cookie|session[\s_-]?id|token\b|api[\s_-]?key|"
    r"authorization|secret|credential|密码|口令|令牌|验证码|pin[\s:=]*\d",
    re.I,
)


def _mentions_memory_tool(value: Any) -> bool:
    if isinstance(value, str):
        return "history.memories" in value.casefold()
    if isinstance(value, dict):
        return any(_mentions_memory_tool(item) for item in value.values())
    if isinstance(value, (tuple, list)):
        return any(_mentions_memory_tool(item) for item in value)
    return False


def _strip_private(value: Any) -> Any:
    if isinstance(value, dict):
        # A tagged block taints its contents, including sibling text/tool output.
        if any(
            (_PRIVATE.search(k) and v is True)
            or (
                k.casefold()
                in (
                    "name",
                    "type",
                    "tool",
                    "source",
                    "origin",
                    "tool_name",
                    "capability_id",
                    "derived_from",
                    "provenance",
                    "kind",
                )
                and isinstance(v, str)
                and _PRIVATE.search(v)
            )
            for k, v in value.items()
        ):
            return None
        return {
            k: _strip_private(v)
            for k, v in value.items()
            if not _PRIVATE.search(k) and not _CREDENTIAL.search(k) and not sensitive_kind(k)
        }
    if isinstance(value, (tuple, list)):
        # A tool reply may carry only a call ID. Never keep sibling replies
        # from a transcript containing a private memory tool invocation.
        if _mentions_memory_tool(value):
            return None
        return [_strip_private(item) for item in value]
    if isinstance(value, str):
        if _PRIVATE.search(value):
            return None
        if _CREDENTIAL.search(value) or sensitive_kind(value):
            return REDACTED_TRACE_VALUE
    if not isinstance(value, (str, int, float, bool, type(None))):
        raise ValueError("json_detail_required")
    return value


def _aad(tenant: str, run: str, grant: str, detail: str) -> bytes:
    return json.dumps([tenant, run, grant, detail]).encode()


class PostgreSQLTraceL2Store:
    def __init__(
        self,
        sessions: async_sessionmaker[AsyncSession],
        *,
        enabled: bool = False,
        key: bytes | None = None,
    ) -> None:
        self._sessions = sessions
        if enabled and (key is None or len(key) != 32):
            raise ValueError("independent_l2_key_required")
        self._cipher = AESGCM(key) if enabled and key is not None else None

    async def grant(self, grant: L2RetentionGrant) -> None:
        if self._cipher is None or grant.revoked_at is not None or grant.expires_at.tzinfo is None:
            raise ValueError("l2_disabled_or_invalid_grant")
        async with self._sessions.begin() as db:
            result = await db.execute(
                text("""
                INSERT INTO trace_l2_grants
                (tenant_id,grant_id,run_id,granted_by,authorized_reviewers,expires_at)
                SELECT :tenant_id,:grant_id,:run_id,:granted_by,
                       CAST(:reviewers AS jsonb),:expires_at
                WHERE :expires_at > clock_timestamp() RETURNING grant_id
            """),
                {**grant.model_dump(), "reviewers": json.dumps(grant.authorized_reviewers)},
            )
            if result.scalar_one_or_none() is None:
                raise ValueError("l2_disabled_or_invalid_grant")

    async def revoke(self, *, tenant_id: str, grant_id: str) -> None:
        if self._cipher is None:
            raise ValueError("l2_disabled_or_invalid_grant")
        async with self._sessions.begin() as db:
            result = await db.execute(
                text("""
                UPDATE trace_l2_grants SET revoked_at=clock_timestamp()
                WHERE tenant_id=:tenant AND grant_id=:grant AND revoked_at IS NULL
                RETURNING grant_id
            """),
                {"tenant": tenant_id, "grant": grant_id},
            )
            if result.scalar_one_or_none() is None:
                raise ValueError("grant_not_active")

    async def write_detail(
        self,
        *,
        tenant_id: str,
        run_id: str,
        grant_id: str,
        payload: dict[str, Any],
        truncated: bool = False,
        memory_injected: bool = False,
    ) -> str | None:
        # Rephrased personal memory cannot be isolated by inspecting field names.
        if self._cipher is None or memory_injected:
            return None
        params = {"tenant": tenant_id, "run": run_id, "grant": grant_id}
        async with self._sessions.begin() as db:
            grant = await db.scalar(
                text("""
                SELECT expires_at FROM trace_l2_grants
                WHERE tenant_id=:tenant AND grant_id=:grant AND run_id=:run
                AND revoked_at IS NULL AND expires_at>clock_timestamp() FOR SHARE
            """),
                params,
            )
            if grant is None:
                raise PermissionError("inactive_l2_grant")
            safe = redact_trace_attributes(_strip_private(payload) or {})
            detail = uuid4().hex
            record = L2DetailRecord(
                detail_id=detail,
                payload=safe,
                status="truncated" if truncated else "redacted" if safe != payload else "full",
            )
            nonce = secrets.token_bytes(12)
            encrypted = self._cipher.encrypt(
                nonce, record.model_dump_json().encode(), _aad(tenant_id, run_id, grant_id, detail)
            )
            result = await db.execute(
                text("""
                INSERT INTO trace_l2_details (tenant_id,grant_id,detail_id,nonce,ciphertext)
                SELECT :tenant,:grant,:detail,:nonce,:ciphertext
                WHERE clock_timestamp() < :expiry RETURNING detail_id
            """),
                {
                    **params,
                    "detail": detail,
                    "nonce": nonce,
                    "ciphertext": encrypted,
                    "expiry": grant,
                },
            )
            if result.scalar_one_or_none() is None:
                raise PermissionError("expired_l2_grant")
            return detail

    async def read_detail(
        self, *, tenant_id: str, grant_id: str, detail_id: str, reviewer: str
    ) -> L2DetailRecord:
        if self._cipher is None:
            return L2DetailRecord(detail_id=detail_id, status="not_recorded")
        params = {"tenant": tenant_id, "grant": grant_id, "detail": detail_id}
        async with self._sessions.begin() as db:
            row = (
                (
                    await db.execute(
                        text("""
                SELECT *, expires_at <= clock_timestamp() AS expired FROM trace_l2_grants
                WHERE tenant_id=:tenant AND grant_id=:grant
                FOR SHARE
            """),
                        params,
                    )
                )
                .mappings()
                .one_or_none()
            )
            if (
                not row
                or row["revoked_at"] is not None
                or reviewer not in row["authorized_reviewers"]
            ):
                return L2DetailRecord(detail_id=detail_id, status="invisible")
            if row["expired"]:
                return L2DetailRecord(detail_id=detail_id, status="expired")
            encrypted = (
                await db.execute(
                    text("""
                SELECT nonce,ciphertext FROM trace_l2_details
                WHERE tenant_id=:tenant AND grant_id=:grant AND detail_id=:detail
            """),
                    params,
                )
            ).one_or_none()
            if encrypted is None:
                return L2DetailRecord(detail_id=detail_id, status="not_recorded")
            data = self._cipher.decrypt(
                encrypted.nonce,
                encrypted.ciphertext,
                _aad(tenant_id, row["run_id"], grant_id, detail_id),
            )
            if await db.scalar(
                text("SELECT clock_timestamp() >= :expiry"), {"expiry": row["expires_at"]}
            ):
                return L2DetailRecord(detail_id=detail_id, status="expired")
            return L2DetailRecord.model_validate_json(data)

    async def destroy_expired_details(self) -> L2DestructionAudit:
        async with self._sessions.begin() as db:
            cutoff = await db.scalar(text("SELECT clock_timestamp()"))
            # Wait out in-flight writers before deleting and verifying the same cohort.
            await db.execute(
                text("""
                SELECT grant_id FROM trace_l2_grants WHERE expires_at<=:cutoff FOR UPDATE
            """),
                {"cutoff": cutoff},
            )
            expired = """
                WHERE EXISTS (SELECT 1 FROM trace_l2_grants g WHERE g.tenant_id=d.tenant_id
                    AND g.grant_id=d.grant_id AND g.expires_at<=:cutoff)
            """
            deleted = await db.execute(
                text(
                    "WITH gone AS (DELETE FROM trace_l2_details d "
                    + expired
                    + " RETURNING 1) SELECT count(*) FROM gone"
                ),
                {"cutoff": cutoff},
            )
            remaining = await db.scalar(
                text("SELECT EXISTS (SELECT 1 FROM trace_l2_details d " + expired + ")"),
                {"cutoff": cutoff},
            )
            audit = L2DestructionAudit(
                audit_id=uuid4().hex,
                destroyed_count=deleted.scalar_one(),
                verified_zero_remaining=not remaining,
                destroyed_at=await db.scalar(text("SELECT clock_timestamp()")),
            )
            if audit.destroyed_count == 0 and audit.verified_zero_remaining:
                return audit
            await db.execute(
                text("""
                INSERT INTO trace_l2_destruction_audits
                (audit_id,destroyed_count,verified_zero_remaining,destroyed_at)
                VALUES (:audit_id,:destroyed_count,:verified_zero_remaining,:destroyed_at)
            """),
                audit.model_dump(),
            )
            return audit
