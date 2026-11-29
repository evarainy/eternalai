"""Read the verified mapping only; this adapter never provisions or rebinds accounts."""

from collections.abc import Awaitable, Callable

from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.ports.auth import Principal
from app.ports.communication import IMAccountBinding
from app.ports.im_client import IMClientBindingSnapshot, IMClientError
from app.ports.im_context import IMContextError


class PostgreSQLIMAccountBindingStore:
    def __init__(self, session_factory: async_sessionmaker[AsyncSession]) -> None:
        self._sessions = session_factory

    def visible_peer_candidates(
        self, *, tenant_id: str, im_instance_id: str, realm_id: str,
    ) -> Callable[[list[str]], Awaitable[dict[str, int]]]:
        async def lookup(directory_ids: list[str]) -> dict[str, int]:
            try:
                async with self._sessions() as session:
                    result = await session.execute(text(
                        "SELECT directory_user_id, min(im_user_id) AS im_user_id "
                        "FROM public.im_account_bindings "
                        "WHERE tenant_id=:tenant AND provider='zulip' AND status='active' "
                        "AND im_instance_id=:instance AND realm_id=:realm "
                        "AND directory_user_id=ANY(:directory_ids) "
                        "GROUP BY directory_user_id HAVING count(*)=1"
                    ), {"tenant": tenant_id, "instance": im_instance_id, "realm": realm_id,
                        "directory_ids": directory_ids})
                    return {row.directory_user_id: int(row.im_user_id) for row in result}
            except SQLAlchemyError:
                raise IMClientError(
                    "im_mapping_unavailable", 503, "IM mapping is unavailable.",
                ) from None

        return lookup

    def directory_key_for_peer(
        self, *, tenant_id: str, im_instance_id: str, realm_id: str,
    ) -> Callable[[int], Awaitable[str | None]]:
        async def lookup(im_user_id: int) -> str | None:
            try:
                async with self._sessions() as session:
                    value = (await session.execute(text(
                        "SELECT min(directory_user_id) FROM public.im_account_bindings "
                        "WHERE tenant_id=:tenant AND provider='zulip' AND status='active' "
                        "AND im_instance_id=:instance AND realm_id=:realm "
                        "AND im_user_id=:im_user_id "
                        "HAVING count(*)=1"
                    ), {"tenant": tenant_id, "instance": im_instance_id, "realm": realm_id,
                        "im_user_id": str(im_user_id)})).scalar_one_or_none()
                    return str(value) if value is not None else None
            except SQLAlchemyError:
                raise IMClientError(
                    "im_mapping_unavailable", 503, "IM mapping is unavailable.",
                ) from None

        return lookup

    async def current(
        self,
        principal: Principal,
        *,
        provider: str,
        im_instance_id: str,
        realm_id: str,
    ) -> IMAccountBinding | None:
        if principal.org_ctx.tenant_id != "default" or not principal.org_ctx.directory_user_id:
            return None
        try:
            async with self._sessions() as session:
                result = await session.execute(
                    text(
                        "SELECT tenant_id, ai_user_id, directory_user_id, "
                        "provider, im_instance_id, realm_id, im_user_id, login_subject, "
                        "status FROM public.im_account_bindings "
                        "WHERE tenant_id=:tenant AND ai_user_id=:user "
                        "AND directory_user_id=:directory "
                        "AND provider=:provider AND im_instance_id=:instance AND realm_id=:realm"
                    ),
                    {
                        "tenant": principal.org_ctx.tenant_id,
                        "user": principal.ai_user_id,
                        "directory": principal.org_ctx.directory_user_id,
                        "provider": provider,
                        "instance": im_instance_id,
                        "realm": realm_id,
                    },
                )
                row = result.mappings().one_or_none()
                return IMAccountBinding(**dict(row)) if row is not None else None
        except SQLAlchemyError:
            raise IMContextError("im_mapping_unavailable", 503) from None

    async def current_client(
        self, principal: Principal, *, provider: str, im_instance_id: str, realm_id: str,
    ) -> IMClientBindingSnapshot | None:
        if principal.org_ctx.tenant_id != "default" or not principal.org_ctx.directory_user_id:
            return None
        try:
            # A fresh transaction is intentional: no snapshot survives a long poll.
            async with self._sessions() as session:
                result = await session.execute(
                    text(
                        "SELECT binding_id::text, xmin::text AS binding_version, "
                        "tenant_id, ai_user_id, directory_user_id, provider, im_instance_id, "
                        "realm_id, im_user_id, login_subject, status "
                        "FROM public.im_account_bindings "
                        "WHERE tenant_id=:tenant AND ai_user_id=:user "
                        "AND directory_user_id=:directory "
                        "AND provider=:provider AND im_instance_id=:instance AND realm_id=:realm"
                    ),
                    {
                        "tenant": principal.org_ctx.tenant_id, "user": principal.ai_user_id,
                        "directory": principal.org_ctx.directory_user_id, "provider": provider,
                        "instance": im_instance_id, "realm": realm_id,
                    },
                )
                row = result.mappings().one_or_none()
                if row is None:
                    return None
                fields = dict(row)
                binding_id, version = fields.pop("binding_id"), fields.pop("binding_version")
                return IMClientBindingSnapshot(IMAccountBinding(**fields), binding_id, version)
        except SQLAlchemyError:
            raise IMClientError(
                "im_mapping_unavailable", 503, "IM account mapping is unavailable.",
            ) from None
