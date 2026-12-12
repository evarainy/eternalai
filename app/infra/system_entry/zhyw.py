"""Account-only browser SSO using an authenticated user's verified OA binding."""

from __future__ import annotations

import base64
import hmac
import json
import logging
import secrets
import time
from hashlib import sha256
from urllib.parse import urlencode

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from redis.asyncio import Redis
from redis.exceptions import RedisError

from app.infra.auth.crypto import exact_oa_login_proof
from app.ports.auth import Principal
from app.ports.system_entry import SystemEntryError

_JWT_TTL_SECONDS = 60
_log = logging.getLogger(__name__)


def _b64url(value: bytes) -> bytes:
    return base64.urlsafe_b64encode(value).rstrip(b"=")


class ZhywEntry:
    def __init__(
        self, *, redis: Redis, base_url: str, signing_key: bytes,
        identity_key: bytes, encryption_key: bytes,
    ) -> None:
        self._redis = redis
        self._base_url = base_url
        self._signing_key = signing_key
        self._identity_key = identity_key
        key = hmac.digest(encryption_key, b"eternalai-zhyw-binding-v1", "sha256")
        self._cipher = AESGCM(key)

    @staticmethod
    def _binding_key(principal: Principal) -> bytes:
        owner = json.dumps([
            principal.org_ctx.tenant_id, principal.ai_user_id, principal.org_ctx.directory_user_id,
        ]).encode()
        return b"eternalai:system-entry:zhyw:v1:" + sha256(owner).hexdigest().encode()

    @staticmethod
    def _require_oa_proof(principal: Principal) -> str:
        proof = principal.org_ctx.oa_login_id_proof
        if proof is None:
            raise SystemEntryError("entry_oa_login_required")
        return proof

    def _matches_oa_account(self, proof: str | None, account: str) -> bool:
        return proof is not None and hmac.compare_digest(
            proof, exact_oa_login_proof(account, key=self._identity_key),
        )

    @staticmethod
    def _verified_binding_aad(key: bytes, owner_proof: str) -> bytes:
        return b"eternalai-zhyw-verified-binding-v1\0" + key + b"\0" + owner_proof.encode()

    def binding_scope(self, principal: Principal) -> str | None:
        proof = principal.org_ctx.oa_login_id_proof
        if proof is None:
            return None
        owner_context = self._verified_binding_aad(self._binding_key(principal), proof)
        return hmac.digest(
            self._identity_key, b"eternalai-zhyw-binding-scope-v1\0" + owner_context, "sha256",
        ).hex()

    async def is_bound(self, principal: Principal) -> bool:
        try:
            return bool(await self._redis.exists(self._binding_key(principal)))
        except RedisError:
            _log.warning("system_entry target=zhyw stage=binding_read result=unavailable")
            raise SystemEntryError("entry_unavailable") from None

    async def bind(
        self, principal: Principal, login_id: str, *, verified_target: Principal | None = None,
    ) -> None:
        account = login_id.strip()
        if not account:
            raise SystemEntryError("entry_account_required")
        owner_proof = self._require_oa_proof(principal)
        key = self._binding_key(principal)
        aad = key
        if verified_target is None:
            if not self._matches_oa_account(owner_proof, account):
                raise SystemEntryError("entry_account_mismatch")
        else:
            target = verified_target.org_ctx
            if (target.tenant_id != principal.org_ctx.tenant_id
                    or not self._matches_oa_account(target.oa_login_id_proof, account)):
                raise SystemEntryError("entry_credentials_rejected")
            aad = self._verified_binding_aad(key, owner_proof)
        nonce = secrets.token_bytes(12)
        try:
            await self._redis.set(key, nonce + self._cipher.encrypt(nonce, account.encode(), aad))
        except RedisError:
            _log.warning("system_entry target=zhyw stage=binding_save result=unavailable")
            raise SystemEntryError("entry_unavailable") from None

    @property
    def base_url(self) -> str:
        return self._base_url

    def _read_account(self, principal: Principal, key: bytes, binding: bytes) -> str:
        proof = self._require_oa_proof(principal)
        nonce, encrypted = binding[:12], binding[12:]
        try:
            aad = self._verified_binding_aad(key, proof)
            return self._cipher.decrypt(nonce, encrypted, aad).decode()
        except InvalidTag:
            # A historical binding needs both its own authentication tag and the exact OA proof.
            account = self._cipher.decrypt(nonce, encrypted, key).decode()
        if not self._matches_oa_account(proof, account):
            raise SystemEntryError("entry_account_mismatch")
        return account

    async def verify_and_digest_binding(self, principal: Principal) -> tuple[str, str]:
        key = self._binding_key(principal)
        binding = await self._redis.get(key)
        if binding is None:
            raise SystemEntryError("entry_zhyw_not_bound")
        account = self._read_account(principal, key, binding)
        return account, sha256(binding).hexdigest()

    def _issue_sso_jwt_for_account(self, account: str) -> str:
        claims = json.dumps({
            "LoginId": account, "iss": "OA", "aud": "Zhyw",
            "exp": int(time.time()) + _JWT_TTL_SECONDS,
        }).encode()
        signed = _b64url(b'{"typ":"JWT","alg":"HS256"}') + b"." + _b64url(claims)
        signature = _b64url(hmac.digest(self._signing_key, signed, "sha256"))
        return (signed + b"." + signature).decode("ascii")

    async def issue_sso_jwt(
        self, principal: Principal, *, expected_binding_digest: str | None = None,
    ) -> tuple[str, str]:
        account, binding_digest = await self.verify_and_digest_binding(principal)
        if expected_binding_digest is not None and binding_digest != expected_binding_digest:
            raise SystemEntryError("entry_account_mismatch")
        return self._issue_sso_jwt_for_account(account), binding_digest

    async def enter(self, principal: Principal) -> str:
        try:
            token, _ = await self.issue_sso_jwt(principal)
        except (RedisError, InvalidTag, ValueError):
            _log.warning("system_entry target=zhyw stage=binding_read result=unavailable")
            raise SystemEntryError("entry_unavailable") from None
        return self._base_url + "/login?" + urlencode({"arg0": token})
