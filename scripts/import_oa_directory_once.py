"""Publish a verified OA query to an empty, isolated workbench directory."""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import os
import re
from collections.abc import Sequence
from contextlib import AsyncExitStack
from typing import NoReturn

from sqlalchemy.ext.asyncio import create_async_engine

from app.config import OADirectoryProbeSettings
from app.db.config import normalize_database_url
from app.db.session import make_async_session_factory
from app.infra.auth.postgresql import PostgreSQLCredentialStore
from app.infra.organization_directory.oa_source import (
    OADirectoryQuery,
    read_bound_oa_directory_snapshot,
)
from app.infra.organization_directory.sync_state import PostgreSQLOrganizationDirectorySync
from app.organization_directory_sync import SOURCE_DEADLINE_S
from app.ports.organization_directory_sync import DirectorySourceError

_TARGET_UNIT_SETTING = "ETERNALAI_DIRECTORY_TARGET_UNIT_NAME"
_TARGET_DATABASE_SETTING = "ETERNALAI_DIRECTORY_TARGET_DATABASE_URL"


class _Arguments(argparse.ArgumentParser):
    def error(self, message: str) -> NoReturn:
        raise DirectorySourceError("source_unconfigured")


class _PublicationUnconfirmed(RuntimeError):
    pass


class _SourceConfirmationFailed(DirectorySourceError):
    """The source check failed before the target transaction could commit."""


def _confirm_target(identity: tuple[int, str, str], expected: str) -> None:
    encoded = json.dumps(identity, ensure_ascii=True, separators=(",", ":")).encode()
    if hashlib.sha256(encoded).hexdigest() != expected:
        raise DirectorySourceError("storage_unavailable")


async def _import_once(
    query: OADirectoryQuery, target_database_url: str, target_fingerprint: str
) -> dict[str, int | str]:
    settings = OADirectoryProbeSettings.from_environment()
    if settings.source_tenant_id != "default":
        raise DirectorySourceError("source_unconfigured")
    outcome: dict[str, int | str] | None = None
    may_have_committed = False
    try:
        async with AsyncExitStack() as resources:
            target = create_async_engine(
                normalize_database_url(target_database_url), hide_parameters=True
            )
            resources.push_async_callback(target.dispose)
            source = create_async_engine(
                normalize_database_url(settings.database_url), hide_parameters=True
            )
            resources.push_async_callback(source.dispose)
            credential_store = PostgreSQLCredentialStore(
                session_factory=make_async_session_factory(engine=source),
                encryption_key=settings.credential_encryption_key,
            )
            store = PostgreSQLOrganizationDirectorySync(make_async_session_factory(engine=target))
            async with store.try_acquire() as lease:
                if lease is None:
                    raise DirectorySourceError("storage_unavailable")
                _confirm_target(await lease.read_target_identity(), target_fingerprint)
                fetched_at = await lease.start_initial_attempt()
                try:
                    async with asyncio.timeout(SOURCE_DEADLINE_S):
                        snapshot, confirm_binding = await read_bound_oa_directory_snapshot(
                            credential_store=credential_store,
                            ai_user_id=settings.source_ai_user_id,
                            tenant_id=settings.source_tenant_id,
                            base_url=settings.oa_base_url,
                            timeout_seconds=settings.oa_timeout_seconds,
                            profile_path=settings.oa_user_profile_path,
                            query=query,
                            fetched_at=fetched_at,
                        )
                    if not snapshot.is_complete or not snapshot.memberships:
                        raise DirectorySourceError("snapshot_incomplete")
                except TimeoutError:
                    await lease.mark_initial_attempt_failed(fetched_at, "source_timeout")
                    raise DirectorySourceError("source_timeout") from None
                except DirectorySourceError as exc:
                    await lease.mark_initial_attempt_failed(fetched_at, exc.code)
                    raise

                async def confirm_source() -> None:
                    try:
                        async with asyncio.timeout(settings.oa_timeout_seconds):
                            locked = await resources.enter_async_context(
                                credential_store.lock_session_binding(
                                    settings.source_ai_user_id, "oa",
                                    tenant_id=settings.source_tenant_id,
                                )
                            )
                            if not locked:
                                raise DirectorySourceError("source_binding_unavailable")
                            await confirm_binding()
                    except TimeoutError:
                        raise _SourceConfirmationFailed("source_timeout") from None
                    except DirectorySourceError as exc:
                        raise _SourceConfirmationFailed(exc.code) from None
                    except Exception:
                        raise _SourceConfirmationFailed("storage_unavailable") from None

                may_have_committed = True
                try:
                    await lease.publish_initial_snapshot(snapshot, confirm_source=confirm_source)
                except DirectorySourceError as exc:
                    if exc.code == "storage_unavailable" and not isinstance(
                        exc, _SourceConfirmationFailed
                    ):
                        raise _PublicationUnconfirmed from None
                    may_have_committed = False
                    await lease.mark_initial_attempt_failed(fetched_at, exc.code)
                    raise
                state = await lease.read_status()
                if (
                    state.snapshot_version != 1
                    or state.source_fetched_at != fetched_at
                    or state.last_attempt_status != "succeeded"
                    or state.last_success_at is None
                ):
                    raise _PublicationUnconfirmed
                outcome = {
                    "status": "published",
                    "snapshot_version": state.snapshot_version,
                    "department_count": len(snapshot.departments),
                    "membership_count": len(snapshot.memberships),
                    "coverage": "pending_workbench_acceptance",
                }
    except Exception:
        if outcome is None:
            if may_have_committed:
                raise _PublicationUnconfirmed from None
            raise
        outcome["cleanup"] = "unconfirmed"
    if outcome is None:
        raise _PublicationUnconfirmed
    return outcome


def main(argv: Sequence[str] | None = None) -> int:
    """Run only with the verified intranet profile and a frozen source binding."""
    parser = _Arguments(description="Import the authorized OA unit to an empty workbench.")
    parser.add_argument("--unit-id", required=True)
    parser.add_argument("--virtual-company-id", required=True)
    parser.add_argument("--target-fingerprint", required=True)
    try:
        args = parser.parse_args(argv)
        target_unit_name = os.environ.get(_TARGET_UNIT_SETTING)
        target_database_url = os.environ.get(_TARGET_DATABASE_SETTING)
        if (
            not target_unit_name
            or not target_database_url
            or not re.fullmatch(r"[0-9a-f]{64}", args.target_fingerprint)
        ):
            raise DirectorySourceError("source_unconfigured")
        query = OADirectoryQuery(target_unit_name, args.unit_id, args.virtual_company_id)
        result = asyncio.run(_import_once(query, target_database_url, args.target_fingerprint))
    except _PublicationUnconfirmed:
        print(json.dumps({"status": "unconfirmed", "code": "storage_unavailable"}))
        return 2
    except DirectorySourceError as exc:
        print(json.dumps({"status": "failed", "code": exc.code}))
        return 1
    except Exception:
        print(json.dumps({"status": "failed", "code": "storage_unavailable"}))
        return 1
    print(json.dumps(result))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
