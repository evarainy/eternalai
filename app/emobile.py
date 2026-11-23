"""Current-session authorization for the separate E-Mobile connection."""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass, field, replace
from typing import Any, Protocol

from app.im_client import IMClientService, check_im_session
from app.ports.auth import (
    AuthenticatedSessionContext,
    Principal,
    SessionRevocationStorePort,
    authenticated_session,
)
from app.ports.credential_binding import CredentialBindingStorePort, CredentialBindingVerifierPort
from app.ports.im_client import IMClientError, IMClientRequest
from app.ports.system_entry import EntryPasswordReaderPort, SystemEntryError
from app.system_entry.service import verify_oa_owner

_log = logging.getLogger(__name__)


class Connector(Protocol):
    async def call(self, scope: str, operation: str, **data: Any) -> dict[str, Any]: ...
    async def aclose(self) -> None: ...


@dataclass(frozen=True, slots=True)
class Lease:
    session: AuthenticatedSessionContext = field(repr=False)
    binding_id: str = field(repr=False)
    revision: int
    scope: str = field(repr=False)

    @property
    def expires_ms(self) -> int:
        return int(self.session.expires_at.timestamp() * 1000)


class EMobileService:
    def __init__(
        self, *, connector: Connector, bindings: CredentialBindingStorePort,
        reader: EntryPasswordReaderPort, verifier: CredentialBindingVerifierPort,
        revocations: SessionRevocationStorePort, tenant_id: str,
        zulip: IMClientService | None,
        peer_ids: Callable[[list[str]], Awaitable[dict[str, int]]] | None,
    ) -> None:
        self._connector, self._bindings, self._reader = connector, bindings, reader
        self._verifier, self._revocations, self._tenant_id = verifier, revocations, tenant_id
        self._zulip, self._peer_ids = zulip, peer_ids
        self._watchers: dict[str, asyncio.Task[None]] = {}

    async def _lease(self, principal: Principal) -> Lease | None:
        session = authenticated_session.get()
        if session is None or session.principal != principal:
            raise IMClientError("authentication_required", 401, "Authentication required.")
        await check_im_session(self._revocations, session)
        if principal.org_ctx.tenant_id != self._tenant_id:
            raise IMClientError("EMOBILE_DISABLED", 503, "E-Mobile is not configured.")
        binding = await self._bindings.get_browser_binding_status(principal)
        if (binding.binding_state not in {"unverified", "active"}
                or binding.binding_id is None or binding.binding_revision is None):
            return None
        key = [principal.org_ctx.tenant_id, principal.ai_user_id,
               binding.binding_id, binding.binding_revision]
        scope = hashlib.sha256(
            b"emobile\0" + session.fingerprint + json.dumps(key).encode(),
        ).hexdigest()
        return Lease(session, binding.binding_id, binding.binding_revision, scope)

    async def _invalidate(self, scope: str) -> None:
        try:
            await self._connector.call(scope, "invalidate")
        except IMClientError:
            _log.info("im stage=invalidate source=emobile result=failed code=EMOBILE_UNAVAILABLE")

    async def _revalidate(self, lease: Lease) -> None:
        try:
            await check_im_session(self._revocations, lease.session)
            current = await self._bindings.get_browser_binding_status(lease.session.principal)
            if (current.binding_id != lease.binding_id or current.binding_revision != lease.revision
                    or current.binding_state not in {"unverified", "active"}):
                raise IMClientError("EMOBILE_BINDING_CHANGED", 409, "OA binding changed.")
        except IMClientError:
            await self._invalidate(lease.scope)
            raise

    async def _watch(self, lease: Lease) -> None:
        # Subsequent authenticated requests extend the connector's rolling deadline.
        session = replace(
            lease.session, expires_at=lease.session.instance_expires_at or lease.session.expires_at,
        )
        lease = replace(lease, session=session)
        try:
            while True:
                await asyncio.sleep(15)
                await self._revalidate(lease)
        except IMClientError:
            return
        finally:
            self._watchers.pop(lease.scope, None)

    async def _login(self, lease: Lease, **captcha: Any) -> dict[str, Any]:
        principal = lease.session.principal
        try:
            credential = await self._reader.load_password_for_entry(
                principal.ai_user_id, "oa", tenant_id=principal.org_ctx.tenant_id,
            )
            await verify_oa_owner(self._verifier, principal, credential)
        except SystemEntryError as error:
            _log.info("im stage=oa_owner source=emobile result=failed code=%s", error.code)
            raise IMClientError(error.code, 409, "OA binding could not be verified.") from None
        await self._revalidate(lease)
        return await self._connector.call(
            lease.scope, "login", username=credential.login_id.get_secret_value(),
            password=credential.password.get_secret_value(), tenantId=self._tenant_id,
            directoryUserId=principal.org_ctx.directory_user_id,
            expiresAt=lease.expires_ms, **captcha,
        )

    async def _map_peers(self, principal: Principal, items: list[dict[str, Any]]) -> None:
        zulip = self._zulip
        if zulip is None or self._peer_ids is None:
            return
        keys = list({
            item["personKey"] for item in items if item.get("personKey") and not item["isGroup"]
        })
        if not keys:
            return
        try:
            lease = await zulip.acquire(principal)
            candidates = await self._peer_ids(keys)

            async def visible(im_id: int) -> bool:
                async def empty() -> AsyncIterator[bytes]:
                    yield b""

                async with zulip.request(lease, IMClientRequest(
                    kind="api", method="GET", path=f"/users/{im_id}", query=b"",
                    headers={}, body=empty(), session_scope=lease.scope,
                )) as response:
                    return response.status == 200

            allowed = await asyncio.gather(*(visible(im_id) for im_id in candidates.values()))
            ids = {key: candidates[key] for key, ok in zip(candidates, allowed, strict=True) if ok}
        except IMClientError:
            return  # The independent legacy list remains usable during a new-channel outage.
        for item in items:
            if not item["isGroup"] and item.get("personKey") in ids:
                item["zulipUserId"] = ids[item["personKey"]]

    async def execute(
        self, principal: Principal, operation: str, **args: Any,
    ) -> dict[str, Any]:
        lease = await self._lease(principal)
        if lease is None:
            if operation in {"status", "start", "restart"}:
                return {
                    "phase": "unbound", "code": None, "connection": None,
                    "generation": None, "sequence": 0,
                }
            raise IMClientError("EMOBILE_BINDING_CHANGED", 409, "OA binding changed.")
        await self._revalidate(lease)
        if operation in {"start", "restart"}:
            if lease.scope not in self._watchers:
                self._watchers[lease.scope] = asyncio.create_task(self._watch(lease))
            result = await self._connector.call(
                lease.scope, operation, expiresAt=lease.expires_ms, **args,
            )
            if result["phase"] == "password":
                result = await self._login(lease, connection=result["connection"])
        elif operation == "login":
            result = await self._login(lease, **args)
        else:
            result = await self._connector.call(
                lease.scope, operation, expiresAt=lease.expires_ms, **args,
            )
        if operation in {"conversations", "search", "resolve"}:
            items = result["items"]
            await self._map_peers(principal, items)
            for item in items:
                item.pop("personKey", None)
        await self._revalidate(lease)
        if result.get("phase") == "verified":
            result = await self._connector.call(
                lease.scope, "activate", generation=result["generation"],
                expiresAt=lease.expires_ms,
            )
            await self._revalidate(lease)
        return result

    async def aclose(self) -> None:
        watchers = tuple(self._watchers.items())
        for _, task in watchers:
            task.cancel()
        await asyncio.gather(*(task for _, task in watchers), return_exceptions=True)
        await asyncio.gather(*(self._invalidate(scope) for scope, _ in watchers))
        await self._connector.aclose()
