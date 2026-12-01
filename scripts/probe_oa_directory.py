"""Run a read-only directory query from an approved intranet process.

Use the isolated workbench environment's existing configuration and selected
OA binding. The command produces aggregate query evidence on stdout.
"""

from __future__ import annotations

import argparse
import asyncio
import json
from collections.abc import Sequence
from dataclasses import asdict
from typing import NoReturn

from app.config import OADirectoryProbeSettings
from app.db.session import make_async_engine, make_async_session_factory
from app.infra.auth.postgresql import PostgreSQLCredentialStore
from app.infra.organization_directory.oa_source import (
    OADirectoryQuery,
    OADirectoryQueryEvidence,
    probe_bound_oa_directory,
)
from app.ports.organization_directory_sync import DirectorySourceError


class _ProbeArguments(argparse.ArgumentParser):
    def error(self, message: str) -> NoReturn:
        raise DirectorySourceError("source_unconfigured")


async def _probe(query: OADirectoryQuery) -> OADirectoryQueryEvidence:
    try:
        settings = OADirectoryProbeSettings.from_environment()
    except (RuntimeError, ValueError):
        raise DirectorySourceError("source_unconfigured") from None
    engine = make_async_engine(database_url=settings.database_url)
    try:
        store = PostgreSQLCredentialStore(
            session_factory=make_async_session_factory(engine=engine),
            encryption_key=settings.credential_encryption_key,
        )
        return await probe_bound_oa_directory(
            credential_store=store,
            ai_user_id=settings.source_ai_user_id,
            tenant_id=settings.source_tenant_id,
            base_url=settings.oa_base_url,
            timeout_seconds=settings.oa_timeout_seconds,
            profile_path=settings.oa_user_profile_path,
            query=query,
        )
    finally:
        await engine.dispose()


def main(argv: Sequence[str] | None = None) -> int:
    parser = _ProbeArguments(description="Inspect one authorized OA unit on the intranet.")
    parser.add_argument("--unit-name", required=True, help="Exact OA unit name")
    parser.add_argument("--unit-id", required=True, help="Locally verified OA unit identifier")
    parser.add_argument("--virtual-company-id", required=True, help="Local OA tree scope")
    try:
        args = parser.parse_args(argv)
        query = OADirectoryQuery(args.unit_name, args.unit_id, args.virtual_company_id)
        evidence = asyncio.run(_probe(query))
    except DirectorySourceError as exc:
        print(json.dumps({"status": "failed", "code": exc.code}))
        return 1
    except Exception:
        print('{"status":"failed","code":"source_unavailable"}')
        return 1

    report = {
        "status": "observed" if evidence.query_complete else "partial",
        **asdict(evidence),
        "whole_unit_coverage": "unverified",
    }
    if not evidence.query_complete:
        report["code"] = (
            evidence.page_error_code or evidence.count_error_code or "snapshot_incomplete"
        )
    print(json.dumps(report))
    return 0 if evidence.query_complete else 1


if __name__ == "__main__":
    raise SystemExit(main())
