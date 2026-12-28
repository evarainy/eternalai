"""Session-bound organization resolution and confirmation-card identity projection."""

from __future__ import annotations

import asyncio
import base64
import hmac
import json
import logging
import secrets
import time
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from typing import Any
from uuid import uuid4

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from app.im_client import IMClientService, peer_visible
from app.organization_directory_access import (
    DirectoryAccessError,
    FreshDirectoryView,
    read_fresh_directory_view,
)
from app.ports.auth import AuthenticatedSessionContext, Principal, authenticated_session
from app.ports.dispatch_leader_roster import LeaderRosterReadPort
from app.ports.im_client import IMClientError
from app.ports.organization_directory import OrganizationDirectoryPort
from app.semantics.org.contracts import (
    OrgAudienceQuery,
    OrgAudienceResolution,
    OrgCatalogProjection,
    OrgKnowledgeRules,
    ResolvedOrgPerson,
)
from app.semantics.org.default_rules import DEFAULT_ORG_KNOWLEDGE_RULES
from app.semantics.org.resolver import build_org_catalog, resolve_org_audience

_LOG = logging.getLogger(__name__)


def _aad(principal: Principal, auth_session: AuthenticatedSessionContext) -> bytes:
    return json.dumps([
        principal.org_ctx.tenant_id, principal.ai_user_id, auth_session.fingerprint.hex(),
        "im_broadcast_dir_ref_v1",
    ], separators=(",", ":")).encode()


def _valid(principal: Principal, session: AuthenticatedSessionContext | None) -> bool:
    return (
        session is not None and session.principal == principal
        and session.expires_at > datetime.now(UTC)
        and principal.org_ctx.tenant_id == "default"
        and bool((principal.org_ctx.directory_user_id or "").strip())
    )


class OrgAudienceService:
    def __init__(
        self, *, directory: OrganizationDirectoryPort, directory_max_age_s: int,
        leader_roster: LeaderRosterReadPort,
        visible_peer_candidates: Callable[[list[str]], Awaitable[dict[str, int]]] | None,
        im_client: IMClientService | None, encryption_key: bytes,
        rules: OrgKnowledgeRules = DEFAULT_ORG_KNOWLEDGE_RULES,
    ) -> None:
        self._directory = directory
        self._max_age_s = directory_max_age_s
        self._leader_roster = leader_roster
        self._candidates = visible_peer_candidates
        self._client = im_client
        self._rules = rules
        self._cipher = AESGCM(hmac.digest(
            encryption_key, b"eternalai-im-broadcast-dir-ref-v1", "sha256",
        ))

    async def _view(self, principal: Principal) -> FreshDirectoryView | None:
        if not _valid(principal, authenticated_session.get()):
            return None
        fresh = await read_fresh_directory_view(
            self._directory, max_age_s=self._max_age_s, allow_stale=True,
        )
        if principal.org_ctx.directory_user_id not in fresh.memberships:
            return None
        return fresh

    async def catalog(self, principal: Principal) -> OrgCatalogProjection:
        try:
            fresh = await self._view(principal)
            if fresh is None or not _valid(principal, authenticated_session.get()):
                return OrgCatalogProjection("denied")
            return build_org_catalog(fresh.view, self._rules, stale=fresh.recheck())
        except DirectoryAccessError:
            return OrgCatalogProjection("unavailable")

    async def resolve(
        self, principal: Principal, query: OrgAudienceQuery | None = None, *,
        resolutions: tuple[OrgAudienceResolution, ...] = (), recipients: tuple[str, ...] = (),
    ) -> OrgAudienceResolution:
        try:
            fresh = await self._view(principal)
            user_id = principal.org_ctx.directory_user_id
            if fresh is None or not user_id:
                return OrgAudienceResolution("denied")
            try:
                leaders = await self._leader_roster.active_leader_directory_user_ids(
                    principal.org_ctx.tenant_id,
                )
            except Exception:
                _LOG.warning("im_broadcast stage=leader_roster status=unavailable")
                return OrgAudienceResolution("unavailable")
            if not _valid(principal, authenticated_session.get()):
                return OrgAudienceResolution("denied")
            # Re-evaluate each referenced query against the same view and current roster.
            if any(
                r.status != "ready" or r.snapshot_version != fresh.view.snapshot_version
                for r in resolutions
            ):
                return OrgAudienceResolution("unavailable", notes=("请重新解析当前目录。",))
            queries = (query,) if query else tuple(q for r in resolutions for q in r.queries)
            return resolve_org_audience(
                fresh.view, queries, self._rules, exclude_user_id=user_id,
                active_leader_ids=leaders, recipients=recipients, stale=fresh.recheck(),
            )
        except DirectoryAccessError:
            return OrgAudienceResolution("unavailable")

    def mint_directory_ref(
        self, principal: Principal, auth_session: AuthenticatedSessionContext, user_id: str,
    ) -> str:
        nonce = secrets.token_bytes(12)
        payload = json.dumps({"d": user_id, "e": int(time.time()) + 900}).encode()
        ciphertext = self._cipher.encrypt(nonce, payload, _aad(principal, auth_session))
        return base64.urlsafe_b64encode(nonce + ciphertext).decode("ascii")

    def verify_directory_ref(
        self, principal: Principal, auth_session: AuthenticatedSessionContext, token: str,
    ) -> str:
        try:
            raw = base64.b64decode(token, altchars=b"-_", validate=True)
            if not _valid(principal, auth_session):
                raise ValueError
            data = json.loads(self._cipher.decrypt(
                raw[:12], raw[12:], _aad(principal, auth_session),
            ))
            if (
                not isinstance(data, dict) or data.keys() != {"d", "e"}
                or type(data["e"]) is not int or not isinstance(data["d"], str)
                or not data["d"] or data["d"] == principal.org_ctx.directory_user_id
            ):
                raise ValueError
        except (InvalidTag, ValueError, TypeError, OverflowError):
            raise IMClientError(
                "EMOBILE_TARGET_UNVERIFIED", 409, "Legacy recipient is unverified.",
            ) from None
        if data["e"] <= time.time():
            raise IMClientError(
                "EMOBILE_DIRECTORY_REF_EXPIRED", 409, "Recipient reference expired.",
            )
        return str(data["d"])

    async def project_identities(
        self, principal: Principal, auth_session: AuthenticatedSessionContext,
        people: tuple[ResolvedOrgPerson, ...],
    ) -> tuple[dict[str, Any], ...]:
        projected: tuple[dict[str, Any], ...] = tuple({
            "key": uuid4().hex, "name": p.name, "department": p.department,
            "job_title": p.job_title, "matched_by": p.matched_by,
            "is_unit_leader": p.is_unit_leader, "identity_status": "mapping_unavailable",
        } for p in people)
        client = self._client
        if (
            self._candidates is None or client is None or not people
            or authenticated_session.get() != auth_session or not _valid(principal, auth_session)
        ):
            return projected
        try:
            candidates = await self._candidates([p.user_id for p in people])
        except IMClientError:
            _LOG.warning("im_broadcast stage=mapping status=unavailable")
            return projected
        bound: list[tuple[dict[str, Any], int]] = []
        for p, item in zip(people, projected, strict=True):
            if p.user_id in candidates:
                bound.append((item, candidates[p.user_id]))
            else:
                item.update(
                    identity_status="old_directory_ref",
                    directory_ref=self.mint_directory_ref(principal, auth_session, p.user_id),
                )
        if bound:
            try:
                lease = await client.acquire(principal)
            except IMClientError:
                return projected
            slots = asyncio.Semaphore(6)

            async def check_visible(im_id: int) -> bool:
                async with slots:
                    return await peer_visible(client, lease, im_id)

            visible = await asyncio.gather(
                *(check_visible(im_id) for _, im_id in bound), return_exceptions=True,
            )
            for (item, im_id), allowed in zip(bound, visible, strict=True):
                if allowed is True:
                    item.update(identity_status="zulip_verified", zulip_user_id=im_id)
                elif isinstance(allowed, BaseException) and not isinstance(allowed, IMClientError):
                    raise allowed
        return projected
