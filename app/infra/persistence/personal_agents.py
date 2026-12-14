"""Personal-agent grants, the atomic IM Inbox and the existing delivery Outbox."""

from __future__ import annotations

import hashlib
import hmac
import json
import secrets
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import fields
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from sqlalchemy import RowMapping, text
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.infra.jobs.queue_sql import GENERAL_QUEUE, QUEUE_SCHEMA, defer_job
from app.infra.persistence.im_deliveries import _record as delivery_record
from app.ports.auth import Principal
from app.ports.communication import DeliveryMessage, InboundEvent
from app.ports.im_deliveries import DeliveryBinding, DeliveryRecord
from app.ports.personal_agents import (
    AgentRecordRow,
    AgentView,
    AnswerMode,
    AuthorizedMaterial,
    AuthorizedQueryGrant,
    ChatMaterialGrant,
    DelegationContext,
    DelegationView,
    GranteeView,
    GrantLiveQuery,
    GrantMaterial,
    GrantView,
    InboxContext,
    MaterialView,
    OwnerNotificationContext,
    OwnerSourceBindingSnapshot,
    PersonalAgent,
    PersonalAgentError,
    PublishMaterial,
    QueryGrantStatus,
    QueryGrantView,
    ReceiveResult,
    ReplyView,
    RequestView,
)

_BINDING_COLUMNS = ", ".join(item.name for item in fields(DeliveryBinding))
_ACTOR_COLUMNS = ", ".join(
    f"b.{item.name} AS binding_{item.name}" for item in fields(DeliveryBinding)
)
_AGENT_FIELDS = tuple(item.name for item in fields(PersonalAgent))
_EVENT_KEY = (
    "tenant_id=:tenant_id AND provider=:provider AND im_instance_id=:im_instance_id "
    "AND realm_id=:realm_id AND target_bot_id=:target_bot_id "
    "AND source_message_id=:source_message_id AND trigger_kind=:trigger_kind"
)


_ORG_SUBQUERY = """
    LEFT JOIN (
        SELECT m.user_id, min(NULLIF(btrim(m.display_name), '')) AS display_name,
               min(NULLIF(btrim(m.job_title), '')) AS job_title,
               array_agg(d.department_id ORDER BY d.department_id)
                   FILTER (WHERE d.department_id IS NOT NULL) AS department_ids,
               array_agg(d.display_name ORDER BY d.department_id)
                   FILTER (WHERE d.department_id IS NOT NULL) AS department_names
        FROM public.organization_user_memberships m
        LEFT JOIN public.organization_departments d ON d.department_id=m.department_id
        GROUP BY m.user_id
    ) org
"""
_ORG_JOIN = _ORG_SUBQUERY + " ON org.user_id=b.directory_user_id"
_BINDING_REALM_SCOPE = (
    "b.tenant_id=:tenant AND b.provider=:provider AND b.im_instance_id=:instance "
    "AND b.realm_id=:realm"
)
_BINDING_SCOPE = f"{_BINDING_REALM_SCOPE} AND b.status='active'"
_GRANTEE_VIEW = (
    "b.ai_user_id AS grantee_ai_user_id, COALESCE(org.display_name,b.ai_user_id) "
    "AS grantee_display_name, org.department_names[1] AS grantee_department_name, "
    "b.im_user_id AS grantee_im_user_id"
)
_GRANT_VIEW = f"SELECT g.grant_id,g.material_version,g.expires_at,g.revoked_at,{_GRANTEE_VIEW}"
_QUERY_GRANT_VIEW = (
    "SELECT g.grant_id,g.source_system,g.allowed_capabilities,g.scope_constraints,"
    f"g.created_at,g.expires_at,g.revoked_at,g.grantee_binding_version,{_GRANTEE_VIEW},"
    f"clock_timestamp() AS as_of,{', '.join(f'b.{item.name}' for item in fields(DeliveryBinding))}"
)


class PersonalAgentQueryProofCipher:
    def __init__(self, credential_encryption_key: bytes) -> None:
        self._cipher = AESGCM(hmac.digest(
            credential_encryption_key, b"eternalai-personal-agent-query-proof-v1", "sha256",
        ))

    @staticmethod
    def _aad(owner: DeliveryBinding, agent_id: UUID, grant_id: UUID, version: str) -> bytes:
        return json.dumps([
            owner.tenant_id, str(agent_id), str(grant_id), owner.ai_user_id,
            owner.directory_user_id, version,
        ]).encode()

    def encrypt(
        self, proof: str, *, owner: DeliveryBinding, agent_id: UUID, grant_id: UUID, version: str,
    ) -> bytes:
        nonce = secrets.token_bytes(12)
        return nonce + self._cipher.encrypt(
            nonce, proof.encode(), self._aad(owner, agent_id, grant_id, version),
        )

    def decrypt(self, owner: DeliveryBinding, grant: AuthorizedQueryGrant) -> str | None:
        value = grant.owner_binding_proof_encrypted
        if value is None:
            return None
        return self._cipher.decrypt(
            value[:12], value[12:],
            self._aad(owner, grant.agent_id, grant.grant_id, grant.owner_source_binding_version),
        ).decode()


def _agent(row: RowMapping) -> PersonalAgent:
    values = {name: row[name] for name in _AGENT_FIELDS}
    values["owner_binding_version"] = bytes(values["owner_binding_version"])
    return PersonalAgent(**values)


def _actor(row: RowMapping) -> DeliveryBinding:
    return DeliveryBinding(**{
        item.name: row[f"binding_{item.name}"] for item in fields(DeliveryBinding)
    })


def _inbox_event(row: RowMapping, actor: DeliveryBinding) -> InboundEvent:
    return InboundEvent(
        **{name: row[name] for name in (
            "provider", "im_instance_id", "realm_id", "target_bot_id", "source_message_id",
            "trigger_kind", "conversation_ref", "conversation_kind",
        )}, sender_id=actor.im_user_id,
        payload_fingerprint=bytes(row["payload_fingerprint"]),
    )


def _material(row: RowMapping) -> MaterialView:
    return MaterialView(**{name: row[name] for name in MaterialView.model_fields
                           if name != "content_sha256"},
                        content_sha256=bytes(row["content_sha256"]).hex())


class PostgreSQLPersonalAgentStore:
    def __init__(
        self, sessions: async_sessionmaker[AsyncSession], *,
        proof_cipher: PersonalAgentQueryProofCipher | None = None,
    ) -> None:
        self._sessions = sessions
        self._proof_cipher = proof_cipher

    @asynccontextmanager
    async def _session(self, *, write: bool = False) -> AsyncIterator[AsyncSession]:
        try:
            async with self._sessions() as session:
                yield session
                if write:
                    await session.commit()
        except SQLAlchemyError:
            raise PersonalAgentError("personal_agent_unavailable", 503) from None

    @staticmethod
    async def _binding(session: AsyncSession, binding_id: UUID) -> DeliveryBinding:
        row = (await session.execute(text(
            f"SELECT {_BINDING_COLUMNS} FROM public.im_account_bindings WHERE binding_id=:id"
        ), {"id": binding_id})).mappings().one()
        return DeliveryBinding(**dict(row))

    async def _owned(
        self, session: AsyncSession, principal: Principal, agent_id: UUID, *, lock: bool = False,
    ) -> PersonalAgent:
        row = (await session.execute(text(
            "SELECT a.* FROM public.personal_agents a JOIN public.im_account_bindings b "
            "ON b.binding_id=a.owner_binding_id WHERE a.agent_id=:id AND a.tenant_id=:tenant "
            "AND b.tenant_id=a.tenant_id AND b.ai_user_id=:user AND b.directory_user_id=:directory "
            "AND b.status='active'" + (" FOR UPDATE OF a" if lock else "")
        ), {"id": agent_id, "tenant": principal.org_ctx.tenant_id,
            "user": principal.ai_user_id, "directory": principal.org_ctx.directory_user_id}
        )).mappings().one_or_none()
        if row is None or principal.org_ctx.tenant_id != "default":
            raise PersonalAgentError("personal_agent_not_found", 404)
        agent = _agent(row)
        owner = await self._binding(session, agent.owner_binding_id)
        if (agent.status != "active" or owner.version != agent.owner_binding_version
                or (owner.provider, owner.im_instance_id, owner.realm_id)
                != (agent.provider, agent.im_instance_id, agent.realm_id)):
            raise PersonalAgentError("personal_agent_mapping_changed")
        return agent

    async def owned_agent(self, principal: Principal, agent_id: UUID) -> PersonalAgent:
        async with self._session() as session:
            return await self._owned(session, principal, agent_id)

    async def agents(self, principal: Principal) -> list[AgentView]:
        async with self._session() as session:
            ids = (await session.execute(text(
                "SELECT a.agent_id FROM public.personal_agents a JOIN public.im_account_bindings b "
                "ON b.binding_id=a.owner_binding_id WHERE a.tenant_id=:tenant "
                "AND b.tenant_id=a.tenant_id AND b.ai_user_id=:user "
                "AND b.directory_user_id=:directory ORDER BY a.display_name, a.agent_id"
            ), {"tenant": principal.org_ctx.tenant_id, "user": principal.ai_user_id,
                "directory": principal.org_ctx.directory_user_id})).scalars().all()
            result = []
            for agent_id in ids:
                agent = await self._owned(session, principal, agent_id)
                result.append(AgentView(**{name: getattr(agent, name)
                                           for name in AgentView.model_fields}))
            return result

    async def agent(self, agent_id: UUID) -> PersonalAgent:
        async with self._session() as session:
            row = (await session.execute(text(
                "SELECT * FROM public.personal_agents WHERE agent_id=:id "
                "AND tenant_id='default'"
            ), {"id": agent_id})).mappings().one_or_none()
            if row is None:
                raise PersonalAgentError("personal_agent_not_found", 404)
            return _agent(row)

    async def materials(self, principal: Principal, agent_id: UUID) -> list[MaterialView]:
        async with self._session() as session:
            await self._owned(session, principal, agent_id)
            rows = (await session.execute(text(
                "SELECT * FROM public.personal_agent_materials WHERE agent_id=:id "
                "ORDER BY version DESC"
            ), {"id": agent_id})).mappings().all()
            return [_material(row) for row in rows]

    async def chat_materials(
        self, principal: Principal, agent_id: UUID | None, *, with_body: bool,
        label: str | None = None, version: int | None = None, expired: bool = False,
    ) -> list[ChatMaterialGrant]:
        """Existing grants, current IM binding versions, no Inbox or sender identity."""

        org = principal.org_ctx
        if org.tenant_id != "default" or org.directory_user_id is None:
            return []
        body = "m.body" if with_body else "NULL AS body"
        agent_filter = " AND a.agent_id=:agent" if agent_id is not None else ""
        title_filter = (
            " AND (lower(btrim(a.display_name))=lower(:label) "
            "OR lower(btrim(m.title))=lower(:label))" if label is not None else ""
        )
        version_filter = " AND m.version=:version" if version is not None else ""
        expiration = (
            " AND LEAST(g.expires_at,m.expires_at)<=clock_timestamp()" if expired else
            " AND LEAST(g.expires_at,m.expires_at)>clock_timestamp()"
        )
        async with self._session() as session:
            rows = (await session.execute(text(
                "SELECT a.*, g.grant_id, g.grantee_binding_id, g.grantee_binding_version, "
                "m.title, m.version, m.content_sha256, LEAST(m.expires_at,g.expires_at) AS expiry, "
                + body +
                " FROM public.personal_agent_grants g "
                "JOIN public.personal_agents a ON a.agent_id=g.agent_id "
                "JOIN public.personal_agent_materials m ON m.agent_id=a.agent_id "
                "AND m.version=g.material_version "
                "JOIN public.im_account_bindings b ON b.binding_id=g.grantee_binding_id "
                "WHERE a.tenant_id=:tenant AND b.tenant_id=a.tenant_id AND a.status='active' "
                "AND b.status='active' AND b.ai_user_id=:user AND b.directory_user_id=:directory "
                "AND b.provider=a.provider AND b.im_instance_id=a.im_instance_id "
                "AND b.realm_id=a.realm_id AND g.revoked_at IS NULL AND m.withdrawn_at IS NULL "
                + expiration + agent_filter + title_filter + version_filter
                + " ORDER BY a.display_name, a.agent_id, m.version DESC LIMIT 31"
            ), {"tenant": org.tenant_id, "user": principal.ai_user_id,
                "directory": org.directory_user_id, "agent": agent_id,
                "label": label, "version": version})).mappings().all()
            permitted = []
            for row in rows:
                agent = _agent(row)
                try:
                    reader = await self._binding(session, row["grantee_binding_id"])
                    owner = await self._binding(session, agent.owner_binding_id)
                except PersonalAgentError:
                    continue
                if (
                    not self._agent_identity_valid(agent, owner)
                    or reader.status != "active" or reader.version != row["grantee_binding_version"]
                    or (reader.tenant_id, reader.ai_user_id, reader.directory_user_id)
                    != (org.tenant_id, principal.ai_user_id, org.directory_user_id)
                ):
                    continue
                permitted.append(ChatMaterialGrant(
                    agent_id=agent.agent_id, agent_display_name=agent.display_name,
                    grant_id=row["grant_id"], title=row["title"], version=row["version"],
                    expires_at=row["expiry"], digest=bytes(row["content_sha256"]), body=row["body"],
                ))
            return permitted

    async def publish(
        self, principal: Principal, agent_id: UUID, request: PublishMaterial,
    ) -> MaterialView:
        async with self._session(write=True) as session:
            await self._owned(session, principal, agent_id, lock=True)
            row = (await session.execute(text(
                "INSERT INTO public.personal_agent_materials "
                "(agent_id,version,title,body,content_sha256,published_at,expires_at) "
                "SELECT :id,COALESCE(max(version),0)+1,:title,:body,:hash,"
                "clock_timestamp(),:expiry "
                "FROM public.personal_agent_materials WHERE agent_id=:id "
                "HAVING :expiry > clock_timestamp() RETURNING *"
            ), {"id": agent_id, "title": request.title, "body": request.body,
                "hash": hashlib.sha256(request.body.encode()).digest(),
                "expiry": request.expires_at})).mappings().one_or_none()
            if row is None:
                raise PersonalAgentError("personal_agent_expiry_invalid", 422)
            return _material(row)

    @staticmethod
    async def _grant_view(session: AsyncSession, grant_id: UUID) -> GrantView:
        row = (await session.execute(text(
            _GRANT_VIEW + " FROM public.im_account_bindings b "
            "JOIN public.personal_agent_grants g ON g.grantee_binding_id=b.binding_id "
            + _ORG_JOIN + " WHERE g.grant_id=:id"
        ), {"id": grant_id})).mappings().one()
        return GrantView(**dict(row))

    @staticmethod
    def _scope_params(agent: PersonalAgent) -> dict[str, Any]:
        return {"tenant": agent.tenant_id, "provider": agent.provider,
                "instance": agent.im_instance_id, "realm": agent.realm_id}

    async def grants(self, principal: Principal, agent_id: UUID) -> list[GrantView]:
        async with self._session() as session:
            agent = await self._owned(session, principal, agent_id)
            rows = (await session.execute(text(
                _GRANT_VIEW + " FROM public.im_account_bindings b "
                "JOIN public.personal_agent_grants g ON g.grantee_binding_id=b.binding_id "
                + _ORG_JOIN + f" WHERE {_BINDING_REALM_SCOPE} AND g.agent_id=:id "
                "ORDER BY g.created_at DESC,g.grant_id"
            ), {**self._scope_params(agent), "id": agent_id})).mappings().all()
            return [GrantView(**dict(row)) for row in rows]

    async def recipients(
        self, principal: Principal, agent_id: UUID, *,
        query: str | None = None, department_id: str | None = None,
    ) -> list[GranteeView]:
        async with self._session() as session:
            agent = await self._owned(session, principal, agent_id)
            filters = ""
            params = self._scope_params(agent)
            if query and query.strip():
                filters += (
                    " AND strpos(lower(concat_ws(' ',b.ai_user_id,org.display_name,"
                    "org.job_title,array_to_string(org.department_names,' '))),lower(:query))>0"
                )
                params["query"] = query.strip()
            if department_id is not None:
                filters += (
                    " AND EXISTS (SELECT 1 FROM public.organization_user_memberships m "
                    "WHERE m.user_id=b.directory_user_id AND m.department_id=:department_id)"
                )
                params["department_id"] = department_id
            rows = (await session.execute(text(
                "SELECT b.ai_user_id,COALESCE(org.display_name,b.ai_user_id) AS display_name,"
                "b.im_user_id,COALESCE(org.department_ids,ARRAY[]::text[]) AS department_ids,"
                "COALESCE(org.department_names,ARRAY[]::text[]) AS department_names,"
                "org.department_names[1] AS department_name,org.job_title "
                "FROM public.im_account_bindings b " + _ORG_JOIN
                + f" WHERE {_BINDING_SCOPE}" + filters + " ORDER BY display_name,b.ai_user_id"
            ), params)).mappings().all()
            return [GranteeView(**dict(row)) for row in rows]

    async def _grantee(
        self, session: AsyncSession, agent: PersonalAgent, ai_user_id: str,
    ) -> DeliveryBinding:
        row = (await session.execute(text(
            f"SELECT {_BINDING_COLUMNS} FROM public.im_account_bindings b "
            f"WHERE {_BINDING_SCOPE} AND b.ai_user_id=:user"
        ), {**self._scope_params(agent), "user": ai_user_id})).mappings().one_or_none()
        if row is None:
            raise PersonalAgentError("personal_agent_grantee_unavailable", 422)
        return DeliveryBinding(**dict(row))

    @staticmethod
    def _query_grant_view(row: RowMapping) -> QueryGrantView:
        grantee = DeliveryBinding(**{item.name: row[item.name] for item in fields(DeliveryBinding)})
        status: QueryGrantStatus = (
            "revoked" if row["revoked_at"] is not None
            else "expired" if row["expires_at"] <= row["as_of"]
            else "binding_changed" if grantee.status != "active"
            or grantee.version != bytes(row["grantee_binding_version"])
            else "active"
        )
        return QueryGrantView(
            **{name: row[name] for name in QueryGrantView.model_fields if name != "status"},
            status=status,
        )

    async def _query_grant_by_id(
        self, session: AsyncSession, grant_id: UUID,
    ) -> QueryGrantView:
        row = (await session.execute(text(
            _QUERY_GRANT_VIEW + " FROM public.im_account_bindings b "
            "JOIN public.personal_agent_query_grants g ON g.grantee_binding_id=b.binding_id "
            + _ORG_JOIN + " WHERE g.grant_id=:id"
        ), {"id": grant_id})).mappings().one()
        return self._query_grant_view(row)

    async def list_query_grants(
        self, principal: Principal, agent_id: UUID,
    ) -> list[QueryGrantView]:
        async with self._session() as session:
            agent = await self._owned(session, principal, agent_id)
            rows = (await session.execute(text(
                _QUERY_GRANT_VIEW + " FROM public.im_account_bindings b "
                "JOIN public.personal_agent_query_grants g ON g.grantee_binding_id=b.binding_id "
                + _ORG_JOIN + f" WHERE {_BINDING_REALM_SCOPE} AND g.agent_id=:id "
                "ORDER BY g.created_at DESC,g.grant_id"
            ), {**self._scope_params(agent), "id": agent_id})).mappings().all()
            return [self._query_grant_view(row) for row in rows]

    async def grant_live_query(
        self, principal: Principal, agent_id: UUID, request: GrantLiveQuery,
        owner_binding: OwnerSourceBindingSnapshot,
    ) -> QueryGrantView:
        async with self._session(write=True) as session:
            agent = await self._owned(session, principal, agent_id, lock=True)
            grantee = await self._grantee(session, agent, request.grantee_ai_user_id)
            now = (await session.execute(text("SELECT clock_timestamp()"))).scalar_one()
            if request.expires_at <= now:
                raise PersonalAgentError("personal_agent_expiry_invalid", 422)
            grant_id = uuid4()
            proof = None
            version = owner_binding.owner_source_binding_version
            if request.source_system == "zhyw":
                if self._proof_cipher is None or owner_binding.oa_login_id_proof is None:
                    raise PersonalAgentError("personal_agent_query_binding_unavailable")
                owner = await self._binding(session, agent.owner_binding_id)
                proof = self._proof_cipher.encrypt(
                    owner_binding.oa_login_id_proof, owner=owner, agent_id=agent_id,
                    grant_id=grant_id, version=version,
                )
            await session.execute(text(
                "UPDATE public.personal_agent_query_grants SET revoked_at=:now "
                "WHERE agent_id=:agent AND grantee_binding_id=:binding "
                "AND source_system=:source AND revoked_at IS NULL"
            ), {"now": now, "agent": agent_id, "binding": grantee.binding_id,
                "source": request.source_system})
            await session.execute(text(
                "INSERT INTO public.personal_agent_query_grants "
                "(grant_id,agent_id,grantee_binding_id,grantee_binding_version,source_system,"
                "allowed_capabilities,scope_constraints,owner_source_binding_version,"
                "owner_binding_proof_encrypted,created_at,expires_at) "
                "VALUES (:id,:agent,:binding,:hash,:source,CAST(:capabilities AS jsonb),"
                "CAST(:constraints AS jsonb),:version,:proof,:now,:expiry)"
            ), {"id": grant_id, "agent": agent_id, "binding": grantee.binding_id,
                "hash": grantee.version, "source": request.source_system,
                "capabilities": json.dumps(request.allowed_capabilities),
                "constraints": json.dumps(request.scope_constraints),
                "version": version, "proof": proof, "now": now, "expiry": request.expires_at})
            return await self._query_grant_by_id(session, grant_id)

    async def revoke_query_grant(
        self, principal: Principal, agent_id: UUID, grant_id: UUID,
    ) -> QueryGrantView:
        async with self._session(write=True) as session:
            await self._owned(session, principal, agent_id, lock=True)
            revoked = (await session.execute(text(
                "UPDATE public.personal_agent_query_grants SET revoked_at="
                "COALESCE(revoked_at,clock_timestamp()) WHERE agent_id=:agent AND grant_id=:id "
                "RETURNING grant_id"
            ), {"agent": agent_id, "id": grant_id})).scalar_one_or_none()
            if revoked is None:
                raise PersonalAgentError("personal_agent_query_grant_not_found", 404)
            return await self._query_grant_by_id(session, grant_id)

    async def grant(
        self, principal: Principal, agent_id: UUID, request: GrantMaterial,
    ) -> GrantView:
        async with self._session(write=True) as session:
            agent = await self._owned(session, principal, agent_id, lock=True)
            material = (await session.execute(text(
                "SELECT version,expires_at,withdrawn_at FROM public.personal_agent_materials "
                "WHERE agent_id=:id AND version=:version FOR UPDATE"
            ), {"id": agent_id, "version": request.material_version})).mappings().one_or_none()
            now = (await session.execute(text("SELECT clock_timestamp()"))).scalar_one()
            if (material is None or material["withdrawn_at"] is not None
                    or not now < request.expires_at <= material["expires_at"]):
                raise PersonalAgentError("personal_agent_expiry_invalid", 422)
            grantee = await self._grantee(session, agent, request.grantee_ai_user_id)
            await session.execute(text(
                "UPDATE public.personal_agent_grants SET revoked_at=clock_timestamp() "
                "WHERE agent_id=:id AND grantee_binding_id=:binding AND revoked_at IS NULL"
            ), {"id": agent_id, "binding": grantee.binding_id})
            grant_id = uuid4()
            await session.execute(text(
                "INSERT INTO public.personal_agent_grants (grant_id,agent_id,material_version,"
                "grantee_binding_id,grantee_binding_version,created_at,expires_at) "
                "VALUES (:grant,:agent,:version,:binding,:hash,clock_timestamp(),:expiry)"
            ), {"grant": grant_id, "agent": agent_id, "version": request.material_version,
                "binding": grantee.binding_id, "hash": grantee.version,
                "expiry": request.expires_at})
            return await self._grant_view(session, grant_id)

    async def revoke(
        self, principal: Principal, agent_id: UUID, grant_id: UUID,
    ) -> GrantView:
        async with self._session(write=True) as session:
            await self._owned(session, principal, agent_id, lock=True)
            grant = (await session.execute(text(
                "SELECT material_version FROM public.personal_agent_grants "
                "WHERE agent_id=:agent AND grant_id=:id"
            ), {"agent": agent_id, "id": grant_id})).mappings().one_or_none()
            if grant is None:
                raise PersonalAgentError("personal_agent_grant_not_found", 404)
            await session.execute(text(
                "SELECT version FROM public.personal_agent_materials WHERE agent_id=:agent "
                "AND version=:version FOR UPDATE"
            ), {"agent": agent_id, "version": grant["material_version"]})
            await session.execute(text(
                "UPDATE public.personal_agent_grants SET revoked_at="
                "COALESCE(revoked_at,clock_timestamp()) WHERE grant_id=:id"
            ), {"id": grant_id})
            return await self._grant_view(session, grant_id)

    async def withdraw(
        self, principal: Principal, agent_id: UUID, version: int,
    ) -> MaterialView:
        async with self._session(write=True) as session:
            await self._owned(session, principal, agent_id, lock=True)
            row = (await session.execute(text(
                "UPDATE public.personal_agent_materials SET withdrawn_at="
                "COALESCE(withdrawn_at,clock_timestamp()) WHERE agent_id=:id AND version=:version "
                "RETURNING *"
            ), {"id": agent_id, "version": version})).mappings().one_or_none()
            if row is None:
                raise PersonalAgentError("personal_agent_material_not_found", 404)
            return _material(row)

    @staticmethod
    def _event_params(agent: PersonalAgent, event: InboundEvent) -> dict[str, Any]:
        return {"tenant_id": agent.tenant_id,
                **{item.name: getattr(event, item.name) for item in fields(event)}}

    async def _existing(
        self, session: AsyncSession, params: dict[str, Any],
    ) -> ReceiveResult | None:
        row = (await session.execute(text(
            "SELECT inbox_id,payload_fingerprint FROM public.im_inbox "
            f"WHERE {_EVENT_KEY}"
        ), params)).mappings().one_or_none()
        if row is None:
            return None
        return ReceiveResult(row["inbox_id"], "duplicate" if bytes(row["payload_fingerprint"])
                             == params["payload_fingerprint"] else "conflict")

    async def existing(
        self, agent: PersonalAgent, event: InboundEvent,
    ) -> ReceiveResult | None:
        async with self._session() as session:
            return await self._existing(session, self._event_params(agent, event))

    async def _inbound_actor(
        self, session: AsyncSession, agent: PersonalAgent, event: InboundEvent,
    ) -> DeliveryBinding | None:
        row = (await session.execute(text(
            f"SELECT {_BINDING_COLUMNS} FROM public.im_account_bindings "
            "WHERE tenant_id=:tenant_id AND provider=:provider "
            "AND im_instance_id=:im_instance_id AND realm_id=:realm_id "
            "AND im_user_id=:sender_id AND status='active'"
        ), self._event_params(agent, event))).mappings().one_or_none()
        return None if row is None else DeliveryBinding(**dict(row))

    async def inbound_actor(
        self, agent: PersonalAgent, event: InboundEvent,
    ) -> DeliveryBinding | None:
        async with self._session() as session:
            return await self._inbound_actor(session, agent, event)

    async def delegation_agents(
        self, actor: DeliveryBinding, bot_ids: frozenset[str],
    ) -> tuple[PersonalAgent, PersonalAgent] | None:
        async with self._session() as session:
            rows = (await session.execute(text(
                "SELECT * FROM public.personal_agents WHERE tenant_id=:tenant "
                "AND provider=:provider AND im_instance_id=:instance AND realm_id=:realm "
                "AND status='active' AND bot_user_id=ANY(:bots)"
            ), {"tenant": actor.tenant_id, "provider": actor.provider,
                "instance": actor.im_instance_id, "realm": actor.realm_id,
                "bots": list(bot_ids)})).mappings().all()
            if len(rows) != 2:
                return None
            agents = [_agent(row) for row in rows]
            own = [agent for agent in agents if agent.owner_binding_id == actor.binding_id]
            if len(own) != 1:
                return None
            for agent in agents:
                owner = await self._binding(session, agent.owner_binding_id)
                if not self._agent_identity_valid(agent, owner):
                    return None
            return own[0], next(agent for agent in agents if agent.agent_id != own[0].agent_id)

    async def accept(
        self, agent_id: UUID, event: InboundEvent, *, delegate_agent_id: UUID | None = None,
    ) -> ReceiveResult:
        agent = await self.agent(agent_id)
        params = self._event_params(agent, event)
        if (event.provider, event.im_instance_id, event.realm_id, event.target_bot_id) != (
            agent.provider, agent.im_instance_id, agent.realm_id, agent.bot_user_id,
        ):
            return ReceiveResult(None, "target_unavailable")
        try:
            async with self._sessions() as session:
                existing = await self._existing(session, params)
                if existing is not None:
                    await session.commit()
                    return existing
                # Agent is the common serialization point with grants and revocation.
                active = (await session.execute(text(
                    "SELECT agent_id FROM public.personal_agents WHERE agent_id=:id "
                    "AND status='active' FOR UPDATE"
                ), {"id": delegate_agent_id or agent_id})).scalar_one_or_none()
                if active is None:
                    return ReceiveResult(None, "target_unavailable")
                existing = await self._existing(session, params)
                if existing is not None:
                    await session.commit()
                    return existing
                actor = await self._inbound_actor(session, agent, event)
                if actor is None:
                    return ReceiveResult(None, "actor_unavailable")
                if delegate_agent_id is not None:
                    target_row = (await session.execute(text(
                        "SELECT * FROM public.personal_agents WHERE agent_id=:id"
                    ), {"id": delegate_agent_id})).mappings().one()
                    target = _agent(target_row)
                    owner = await self._binding(session, agent.owner_binding_id)
                    target_owner = await self._binding(session, target.owner_binding_id)
                    if (agent.owner_binding_id != actor.binding_id
                            or target.agent_id == agent.agent_id
                            or not self._agent_identity_valid(agent, owner)
                            or not self._agent_identity_valid(target, target_owner)
                            or (target.tenant_id, target.provider, target.im_instance_id,
                                target.realm_id) != (actor.tenant_id, actor.provider,
                                                     actor.im_instance_id, actor.realm_id)):
                        return ReceiveResult(None, "target_unavailable")
                grant_id = (await session.execute(text(
                    "SELECT g.grant_id FROM public.personal_agent_grants g "
                    "JOIN public.personal_agent_materials m ON m.agent_id=g.agent_id "
                    "AND m.version=g.material_version WHERE g.agent_id=:agent "
                    "AND g.grantee_binding_id=:binding AND g.grantee_binding_version=:hash "
                    "AND g.revoked_at IS NULL AND m.withdrawn_at IS NULL "
                    "AND g.expires_at>clock_timestamp() AND m.expires_at>clock_timestamp()"
                ), {"agent": delegate_agent_id or agent_id, "binding": actor.binding_id,
                    "hash": actor.version})).scalar_one_or_none()
                query_grant_ids = None
                if delegate_agent_id is None:
                    query_grant_ids = list((await session.execute(text(
                        "SELECT grant_id FROM public.personal_agent_query_grants "
                        "WHERE agent_id=:agent AND grantee_binding_id=:binding "
                        "AND grantee_binding_version=:hash AND revoked_at IS NULL "
                        "AND expires_at>clock_timestamp() ORDER BY grant_id FOR UPDATE"
                    ), {"agent": agent_id, "binding": actor.binding_id,
                        "hash": actor.version})).scalars()) or None
                inbox_id = uuid4()
                queue_id = await defer_job(session, queue_name=GENERAL_QUEUE,
                                           task_name="personal_agents.answer",
                                           args={"inbox_id": str(inbox_id)})
                await session.execute(text(
                    "INSERT INTO public.im_inbox "
                    "(inbox_id,tenant_id,provider,im_instance_id,realm_id,"
                    "target_bot_id,agent_id,source_message_id,trigger_kind,payload_fingerprint,"
                    "actor_binding_id,actor_binding_version,conversation_ref,conversation_kind,"
                    "received_at,queue_job_id,grant_id,query_grant_ids,delegate_agent_id,"
                    "state,updated_at) VALUES "
                    "(:id,:tenant_id,:provider,:im_instance_id,:realm_id,:target_bot_id,:agent,"
                    ":source_message_id,:trigger_kind,:payload_fingerprint,:actor,:hash,"
                    ":conversation_ref,:conversation_kind,clock_timestamp(),:queue,:grant,"
                    "CAST(:query_grants AS uuid[]),:delegate,'queued',clock_timestamp())"
                ), {**params, "id": inbox_id, "agent": agent_id, "actor": actor.binding_id,
                    "hash": actor.version, "queue": queue_id, "grant": grant_id,
                    "delegate": delegate_agent_id, "query_grants": query_grant_ids})
                await session.commit()
                return ReceiveResult(inbox_id, "queued")
        except (IntegrityError, SQLAlchemyError):
            # Includes an uncertain COMMIT: acknowledge only a confirmed durable row.
            async with self._session() as session:
                existing = await self._existing(session, params)
                if existing is not None:
                    return existing
            raise PersonalAgentError("personal_agent_receive_unavailable", 503) from None

    async def _context(self, session: AsyncSession, inbox_id: UUID) -> InboxContext:
        row = (await session.execute(text(
            "SELECT * FROM public.im_inbox WHERE inbox_id=:id"
        ), {"id": inbox_id})).mappings().one()
        agent_row = (await session.execute(text(
            "SELECT * FROM public.personal_agents WHERE agent_id=:id"
        ), {"id": row["agent_id"]})).mappings().one()
        agent = _agent(agent_row)
        actor = await self._binding(session, row["actor_binding_id"])
        owner = await self._binding(session, agent.owner_binding_id)
        delegation = None
        if row["delegate_agent_id"] is not None:
            target_row = (await session.execute(text(
                "SELECT * FROM public.personal_agents WHERE agent_id=:id"
            ), {"id": row["delegate_agent_id"]})).mappings().one()
            target = _agent(target_row)
            delegation = DelegationContext(
                target, await self._binding(session, target.owner_binding_id),
            )
        event = _inbox_event(row, actor)
        return InboxContext(
            inbox_id, agent, actor, owner, bytes(row["actor_binding_version"]), event,
            row["grant_id"], row["state"], delegation,
            query_grant_ids=tuple(row["query_grant_ids"] or ()),
            used_material_grant_id=row["used_material_grant_id"],
            used_query_grant_ids=tuple(row["used_query_grant_ids"] or ()),
            answer_mode=row["answer_mode"],
        )

    @staticmethod
    def _agent_identity_valid(agent: PersonalAgent, owner: DeliveryBinding) -> bool:
        return (
            agent.tenant_id == owner.tenant_id == "default"
            and agent.status == owner.status == "active"
            and owner.version == agent.owner_binding_version
            and (agent.provider, agent.im_instance_id, agent.realm_id)
            == (owner.provider, owner.im_instance_id, owner.realm_id)
        )

    @staticmethod
    def _identities_valid(context: InboxContext) -> bool:
        agent, actor, owner = context.agent, context.actor, context.owner
        return (
            agent.tenant_id == actor.tenant_id == owner.tenant_id == "default"
            and agent.status == actor.status == owner.status == "active"
            and actor.version == context.actor_binding_version
            and owner.version == agent.owner_binding_version
            and (agent.provider, agent.im_instance_id, agent.realm_id)
            == (actor.provider, actor.im_instance_id, actor.realm_id)
            == (owner.provider, owner.im_instance_id, owner.realm_id)
            and (context.event.provider, context.event.im_instance_id,
                 context.event.realm_id, context.event.target_bot_id)
            == (agent.provider, agent.im_instance_id, agent.realm_id, agent.bot_user_id)
            and (context.delegation is None or (
                agent.owner_binding_id == actor.binding_id
                and context.execution_agent.agent_id != agent.agent_id
                and PostgreSQLPersonalAgentStore._agent_identity_valid(
                    context.execution_agent, context.execution_owner,
                )
                and (context.execution_agent.provider, context.execution_agent.im_instance_id,
                     context.execution_agent.realm_id)
                == (agent.provider, agent.im_instance_id, agent.realm_id)
            ))
        )

    async def claim_inbox(self, inbox_id: UUID) -> InboxContext | None:
        async with self._session(write=True) as session:
            changed = (await session.execute(text(
                "UPDATE public.im_inbox SET state='running',updated_at=clock_timestamp() "
                "WHERE inbox_id=:id AND state='queued' RETURNING inbox_id"
            ), {"id": inbox_id})).scalar_one_or_none()
            if changed is None:
                return None
            context = await self._context(session, inbox_id)
            if not self._identities_valid(context):
                await session.execute(text(
                    "UPDATE public.im_inbox SET state='failed',result_code='mapping_changed',"
                    "updated_at=clock_timestamp() WHERE inbox_id=:id"
                ), {"id": inbox_id})
                return None
            return context

    async def _locked(
        self, session: AsyncSession, context: InboxContext,
    ) -> tuple[InboxContext, RowMapping | None, dict[UUID, RowMapping]]:
        await session.execute(text(
            "SELECT agent_id FROM public.personal_agents WHERE agent_id=:id FOR UPDATE"
        ), {"id": context.execution_agent.agent_id})
        grant = None
        if context.grant_id is not None:
            version = (await session.execute(text(
                "SELECT material_version FROM public.personal_agent_grants WHERE grant_id=:id"
            ), {"id": context.grant_id})).scalar_one()
            await session.execute(text(
                "SELECT version FROM public.personal_agent_materials WHERE agent_id=:id "
                "AND version=:version FOR UPDATE"
            ), {"id": context.execution_agent.agent_id, "version": version})
            grant = (await session.execute(text(
                "SELECT * FROM public.personal_agent_grants WHERE grant_id=:id FOR UPDATE"
            ), {"id": context.grant_id})).mappings().one()
        query_grants: dict[UUID, RowMapping] = {}
        if context.query_grant_ids:
            rows = (await session.execute(text(
                "SELECT * FROM public.personal_agent_query_grants WHERE agent_id=:agent "
                "AND grant_id=ANY(CAST(:ids AS uuid[])) ORDER BY grant_id FOR UPDATE"
            ), {"agent": context.execution_agent.agent_id,
                "ids": list(context.query_grant_ids)})).mappings()
            query_grants = {row["grant_id"]: row for row in rows}
        await session.execute(text(
            "SELECT inbox_id FROM public.im_inbox WHERE inbox_id=:id FOR UPDATE"
        ), {"id": context.inbox_id})
        return await self._context(session, context.inbox_id), grant, query_grants

    async def _authorized(
        self, session: AsyncSession, context: InboxContext, grant: RowMapping | None,
        now: datetime,
    ) -> AuthorizedMaterial | None:
        if not self._identities_valid(context) or grant is None:
            return None
        if (grant["agent_id"] != context.execution_agent.agent_id
                or grant["grantee_binding_id"] != context.actor.binding_id
                or bytes(grant["grantee_binding_version"]) != context.actor.version
                or grant["revoked_at"] is not None):
            return None
        if grant["expires_at"] <= now:
            return None
        row = (await session.execute(text(
            "SELECT * FROM public.personal_agent_materials WHERE agent_id=:agent "
            "AND version=:version AND withdrawn_at IS NULL AND expires_at>:now"
        ), {"agent": context.execution_agent.agent_id, "version": grant["material_version"],
            "now": now})).mappings().one_or_none()
        return None if row is None else AuthorizedMaterial(grant["grant_id"], _material(row))

    @staticmethod
    async def _check_deadline(
        session: AsyncSession, context: InboxContext, now: datetime,
    ) -> None:
        if context.delegation is not None:
            received_at = (await session.execute(text(
                "SELECT received_at FROM public.im_inbox WHERE inbox_id=:id"
            ), {"id": context.inbox_id})).scalar_one()
            if now >= received_at + timedelta(seconds=300):
                raise PersonalAgentError("delegation_expired")

    async def material(self, context: InboxContext) -> AuthorizedMaterial | None:
        async with self._session() as session:
            current, grant, _ = await self._locked(session, context)
            if current.state != "running":
                return None
            now = (await session.execute(text("SELECT clock_timestamp()"))).scalar_one()
            await self._check_deadline(session, current, now)
            return await self._authorized(session, current, grant, now)

    @staticmethod
    def _query_authorized(context: InboxContext, row: RowMapping, now: datetime) -> bool:
        return (
            context.delegation is None
            and row["grant_id"] in context.query_grant_ids
            and row["agent_id"] == context.agent.agent_id
            and row["grantee_binding_id"] == context.actor.binding_id
            and bytes(row["grantee_binding_version"]) == context.actor.version
            and row["revoked_at"] is None
            and row["expires_at"] > now
        )

    async def authorized_query_grants(
        self, context: InboxContext,
    ) -> tuple[AuthorizedQueryGrant, ...]:
        if not context.query_grant_ids:
            return ()
        async with self._session() as session:
            current, _, rows = await self._locked(session, context)
            if current.state != "running" or not self._identities_valid(current):
                return ()
            now = (await session.execute(text("SELECT clock_timestamp()"))).scalar_one()
            return tuple(AuthorizedQueryGrant(
                grant_id=row["grant_id"], agent_id=row["agent_id"],
                source_system=row["source_system"],
                allowed_capabilities=tuple(row["allowed_capabilities"]),
                scope_constraints=row["scope_constraints"],
                owner_source_binding_version=row["owner_source_binding_version"],
                owner_binding_proof_encrypted=row["owner_binding_proof_encrypted"],
            ) for row in rows.values() if self._query_authorized(current, row, now))

    async def is_query_grant_active(self, context: InboxContext, grant_id: UUID) -> bool:
        if grant_id not in context.query_grant_ids:
            return False
        async with self._session() as session:
            current, _, rows = await self._locked(session, context)
            row = rows.get(grant_id)
            if row is None or current.state != "running" or not self._identities_valid(current):
                return False
            now = (await session.execute(text("SELECT clock_timestamp()"))).scalar_one()
            return self._query_authorized(current, row, now)

    @staticmethod
    async def _u8_binding_version(session: AsyncSession, owner: DeliveryBinding) -> str | None:
        row = (await session.execute(text(
            "SELECT binding_id, binding_revision FROM public.oa_session_credentials "
            "WHERE tenant_id=:tenant AND ai_user_id=:user AND target_system='u8' "
            "AND encrypted_password_payload IS NOT NULL FOR SHARE"
        ), {"tenant": owner.tenant_id, "user": owner.ai_user_id})).mappings().one_or_none()
        return None if row is None else f"{row['binding_id']}:{row['binding_revision']}"

    async def _used_authorized(
        self, session: AsyncSession, context: InboxContext, material: RowMapping | None,
        queries: dict[UUID, RowMapping], now: datetime,
        used_material: UUID | None, used_queries: tuple[UUID, ...],
    ) -> bool:
        if used_material is not None and (
            used_material != context.grant_id
            or await self._authorized(session, context, material, now) is None
        ):
            return False
        if not (used_material is not None or bool(used_queries)):
            return False
        if not all(
            grant_id in queries and self._query_authorized(context, queries[grant_id], now)
            for grant_id in used_queries
        ):
            return False
        u8_grants = [
            queries[grant_id] for grant_id in used_queries
            if queries[grant_id]["source_system"] == "u8"
        ]
        if u8_grants:
            current_u8_version = await self._u8_binding_version(session, context.owner)
            if current_u8_version is None or any(
                row["owner_source_binding_version"] != current_u8_version for row in u8_grants
            ):
                return False
        return True

    @staticmethod
    async def _enqueue(
        session: AsyncSession, context: InboxContext, delivery_id: UUID,
        message: DeliveryMessage, slot: str,
    ) -> None:
        queue_id = await defer_job(
            session, queue_name=GENERAL_QUEUE, task_name="im_deliveries.send",
            args={"delivery_id": str(delivery_id)},
        )
        private = slot == "private"
        await session.execute(text(
            "INSERT INTO public.im_deliveries (delivery_id,tenant_id,initiator_ai_user_id,"
            "recipient_ai_user_id,recipient_binding_id,recipient_mapping_version,provider,"
            "im_instance_id,realm_id,sender_bot_id,target_conversation_ref,card_content,note,"
            "idempotency_key,state,created_at,queue_job_id,updated_at,origin_inbox_id,reply_slot) "
            "VALUES (:id,:tenant,:actor,:recipient,:binding,:hash,:provider,:instance,:realm,"
            ":bot,:conversation,:content,'',:key,'ready',clock_timestamp(),:queue,"
            "clock_timestamp(),:inbox,:slot)"
        ), {"id": delivery_id, "tenant": context.agent.tenant_id,
            "actor": context.actor.ai_user_id,
            "recipient": context.actor.ai_user_id if private else None,
            "binding": context.actor.binding_id if private else None,
            "hash": context.actor.version if private else None,
            "provider": message.provider, "instance": message.im_instance_id,
            "realm": message.realm_id, "bot": message.sender_bot_id,
            "conversation": message.target_conversation_ref, "content": message.card_content,
            "key": uuid4(), "queue": queue_id, "inbox": context.inbox_id, "slot": slot})

    async def enqueue_status(
        self, context: InboxContext, delivery_id: UUID, message: DeliveryMessage,
    ) -> None:
        async with self._session(write=True) as session:
            current, _, _ = await self._locked(session, context)
            if current.state == "running" and self._identities_valid(current):
                await self._enqueue(session, current, delivery_id, message, "group_status")

    async def complete(
        self, context: InboxContext, delivery_id: UUID, answer: DeliveryMessage | None,
        refusal: DeliveryMessage, result_code: str, *,
        used_material_grant_id: UUID | None = None,
        used_query_grant_ids: tuple[UUID, ...] = (),
        answer_mode: AnswerMode | None = None,
    ) -> None:
        async with self._session(write=True) as session:
            current, grant, query_grants = await self._locked(session, context)
            if current.state != "running":
                return
            if not self._identities_valid(current):
                await session.execute(text(
                    "UPDATE public.im_inbox SET state='failed',result_code='mapping_changed',"
                    "updated_at=clock_timestamp() WHERE inbox_id=:id AND state='running'"
                ), {"id": current.inbox_id})
                return
            now = (await session.execute(text("SELECT clock_timestamp()"))).scalar_one()
            await self._check_deadline(session, current, now)
            allowed = answer is not None and await self._used_authorized(
                session, current, grant, query_grants, now,
                used_material_grant_id, used_query_grant_ids,
            )
            mode: AnswerMode | None = answer_mode if allowed else None
            state = (
                "completed" if allowed and mode is not None
                else "failed" if allowed
                else "refused"
            )
            await self._enqueue(session, current, delivery_id,
                                answer if allowed and answer is not None else refusal, "private")
            await session.execute(text(
                "UPDATE public.im_inbox SET state=:state,result_code=:code,"
                "used_material_grant_id=:material,used_query_grant_ids=CAST(:queries AS uuid[]),"
                "answer_mode=:mode,updated_at=clock_timestamp() "
                "WHERE inbox_id=:id AND state='running'"
            ), {"id": current.inbox_id, "state": state,
                "code": result_code if allowed or answer is None else "authorization_unavailable",
                "material": used_material_grant_id if allowed else None,
                "queries": list(used_query_grant_ids) if allowed and used_query_grant_ids else None,
                "mode": mode})

    async def fail(self, inbox_id: UUID, code: str) -> None:
        async with self._session(write=True) as session:
            await session.execute(text(
                "UPDATE public.im_inbox SET state='failed',result_code=:code,"
                "updated_at=clock_timestamp() WHERE inbox_id=:id AND state IN ('queued','running')"
            ), {"id": inbox_id, "code": code})

    async def reply_context(self, delivery_id: UUID) -> InboxContext | None:
        async with self._session() as session:
            inbox_id = (await session.execute(text(
                "SELECT origin_inbox_id FROM public.im_deliveries WHERE delivery_id=:id "
                "AND state='ready' AND origin_inbox_id IS NOT NULL"
            ), {"id": delivery_id})).scalar_one_or_none()
            return None if inbox_id is None else await self._context(session, inbox_id)

    async def claim_reply(
        self, context: InboxContext, delivery_id: UUID, *, source_valid: bool,
        refusal: DeliveryMessage,
    ) -> tuple[DeliveryRecord, DeliveryMessage] | None:
        async with self._session(write=True) as session:
            current, grant, query_grants = await self._locked(session, context)
            row = (await session.execute(text(
                "SELECT * FROM public.im_deliveries WHERE delivery_id=:id "
                "AND origin_inbox_id=:inbox AND state='ready' FOR UPDATE"
            ), {"id": delivery_id, "inbox": context.inbox_id})).mappings().one_or_none()
            if row is None:
                return None
            if not source_valid or not self._identities_valid(current):
                await session.execute(text(
                    "UPDATE public.im_deliveries SET state='cancelled',"
                    "result_code='source_unavailable',updated_at=clock_timestamp() "
                    "WHERE delivery_id=:id"
                ), {"id": delivery_id})
                return None
            private = row["reply_slot"] == "private"
            sender = current.execution_agent if private else current.agent
            conversation = (refusal.target_conversation_ref if private
                            else current.event.conversation_ref)
            if ((row["provider"], row["im_instance_id"], row["realm_id"], row["sender_bot_id"],
                 row["target_conversation_ref"])
                    != (sender.provider, sender.im_instance_id, sender.realm_id,
                        sender.bot_user_id, conversation)
                    or (private and (
                        row["recipient_binding_id"] != current.actor.binding_id
                        or row["recipient_ai_user_id"] != current.actor.ai_user_id
                        or bytes(row["recipient_mapping_version"]) != current.actor.version))):
                await session.execute(text(
                    "UPDATE public.im_deliveries SET state='cancelled',"
                    "result_code='source_unavailable',updated_at=clock_timestamp() "
                    "WHERE delivery_id=:id"
                ), {"id": delivery_id})
                return None
            if private and current.state in {"completed", "failed"}:
                now = (await session.execute(text("SELECT clock_timestamp()"))).scalar_one()
                # Already completed material replies predate the usage columns.
                used_material = (
                    current.grant_id
                    if current.state == "completed" and current.answer_mode is None
                    and not current.query_grant_ids
                    else current.used_material_grant_id
                )
                if not await self._used_authorized(
                    session, current, grant, query_grants, now,
                    used_material, current.used_query_grant_ids,
                ):
                    await session.execute(text(
                        "UPDATE public.im_inbox SET state='refused',answer_mode=NULL,"
                        "result_code='authorization_unavailable',updated_at=clock_timestamp() "
                        "WHERE inbox_id=:id AND state IN ('completed','failed')"
                    ), {"id": context.inbox_id})
                    await session.execute(text(
                        "UPDATE public.im_deliveries SET card_content=:content "
                        "WHERE delivery_id=:id AND state='ready'"
                    ), {"id": delivery_id, "content": refusal.card_content})
            elif private and current.state != "refused":
                return None
            row = (await session.execute(text(
                "UPDATE public.im_deliveries SET state='sending',send_attempt_id=:attempt,"
                "attempt_started_at=clock_timestamp(),updated_at=clock_timestamp() "
                "WHERE delivery_id=:id AND state='ready' RETURNING *"
            ), {"id": delivery_id, "attempt": uuid4()})).mappings().one()
            record = delivery_record(row)
            message = DeliveryMessage(
                record.provider, record.im_instance_id, record.realm_id, record.sender_bot_id,
                record.target_conversation_ref, record.card_content,
                kind="private" if private else "group_status",
            )
            return record, message

    async def owner_notification(
        self, inbox_id: UUID, delivery_id: UUID,
    ) -> OwnerNotificationContext | None:
        async with self._session() as session:
            ctx = await self._context(session, inbox_id)
            if not self._identities_valid(ctx):
                return None
            row = (await session.execute(text(
                "SELECT d.state,d.card_content,d.accepted_at,d.attempt_started_at,d.updated_at,"
                "org.display_name AS actor_display_name,"
                "org.department_names[1] AS actor_department_name "
                "FROM public.im_deliveries d "
                f"{_ORG_SUBQUERY} ON org.user_id=:directory "
                "WHERE d.delivery_id=:delivery_id AND d.origin_inbox_id=:inbox_id "
                "AND d.reply_slot='private'"
            ), {
                "directory": ctx.actor.directory_user_id,
                "delivery_id": delivery_id, "inbox_id": inbox_id,
            })).mappings().one_or_none()
            if row is None:
                return None
            return OwnerNotificationContext(
                inbox=ctx, actor_display_name=row["actor_display_name"] or ctx.actor.ai_user_id,
                actor_department_name=row["actor_department_name"],
                delegated_from_agent_display_name=(
                    ctx.agent.display_name if ctx.delegation is not None else None
                ),
                delivery_state=row["state"],
                card_content=row["card_content"],
                sent_at=row["accepted_at"] or row["attempt_started_at"] or row["updated_at"],
            )

    async def records(
        self, principal: Principal, agent_id: UUID, *,
        requester_ai_user_id: str | None = None, exclude_owner_self: bool = False,
        before_received_at: datetime | None = None, before_inbox_id: UUID | None = None,
        limit: int = 50,
    ) -> tuple[str, list[AgentRecordRow], bool]:
        if (before_received_at is None) != (before_inbox_id is None):
            raise PersonalAgentError("personal_agent_request_invalid", 422)
        async with self._session() as session:
            agent = await self._owned(session, principal, agent_id)
            requester = (requester_ai_user_id or "").strip()
            params = self._scope_params(agent)
            params.update(agent_id=agent_id, window=limit + 1)
            query = (
                f"SELECT i.*,{_ACTOR_COLUMNS},"
                "COALESCE(org.display_name,b.ai_user_id) AS requester_display_name,"
                "org.department_names[1] AS requester_department_name,"
                "d.delivery_id,d.state AS delivery_state,d.card_content,"
                "src.display_name AS delegated_from_agent_display_name "
                "FROM public.im_inbox i "
                "JOIN public.im_account_bindings b ON b.binding_id=i.actor_binding_id "
                f"{_ORG_JOIN} "
                "LEFT JOIN public.im_deliveries d ON d.origin_inbox_id=i.inbox_id "
                "AND d.reply_slot='private' "
                "LEFT JOIN public.personal_agents src ON src.agent_id=i.agent_id "
                "AND i.delegate_agent_id IS NOT NULL "
                "WHERE i.tenant_id=:tenant AND i.provider=:provider "
                "AND i.im_instance_id=:instance AND i.realm_id=:realm "
                "AND COALESCE(i.delegate_agent_id,i.agent_id)=:agent_id"
            )
            if exclude_owner_self:
                query += " AND i.actor_binding_id <> :owner_binding_id"
                params["owner_binding_id"] = agent.owner_binding_id
            if requester:
                query += " AND b.ai_user_id=:requester"
                params["requester"] = requester

            records: list[AgentRecordRow] = []
            while True:
                cursor = ""
                if before_received_at is not None:
                    cursor = (
                        " AND (i.received_at,i.inbox_id) < (:before_received_at,:before_inbox_id)"
                    )
                    params.update(
                        before_received_at=before_received_at, before_inbox_id=before_inbox_id,
                    )
                rows = (await session.execute(text(
                    query + cursor + " ORDER BY i.received_at DESC,i.inbox_id DESC LIMIT :window"
                ), params)).mappings().all()
                for row in rows:
                    actor = _actor(row)
                    actor_valid = (
                        (actor.tenant_id, actor.provider, actor.im_instance_id, actor.realm_id)
                        == (agent.tenant_id, agent.provider, agent.im_instance_id, agent.realm_id)
                        and actor.version == bytes(row["actor_binding_version"])
                    )
                    if requester and not actor_valid:
                        continue
                    if len(records) == limit:
                        return agent.bot_user_id, records, True
                    records.append(AgentRecordRow(
                        inbox_id=row["inbox_id"], inbound_event=_inbox_event(row, actor),
                        requester_ai_user_id=actor.ai_user_id if actor_valid else None,
                        requester_display_name=(
                            row["requester_display_name"] if actor_valid else "原提问账号已变更"
                        ),
                        requester_department_name=(
                            row["requester_department_name"] if actor_valid else None
                        ),
                        requester_im_user_id=actor.im_user_id if actor_valid else None,
                        requester_binding_changed=not actor_valid,
                        is_owner_self=actor.binding_id == agent.owner_binding_id,
                        delegated_from_agent_display_name=row["delegated_from_agent_display_name"],
                        state=row["state"], answer_mode=row["answer_mode"],
                        result_code=row["result_code"], received_at=row["received_at"],
                        updated_at=row["updated_at"], delivery_state=row["delivery_state"],
                        delivery_id=row["delivery_id"], raw_card_content=row["card_content"],
                    ))
                if len(rows) < limit + 1:
                    return agent.bot_user_id, records, False
                # Filtered rows count towards the SQL window, but not the caller's page.
                before_received_at = rows[-1]["received_at"]
                before_inbox_id = rows[-1]["inbox_id"]

    async def requests(self, principal: Principal) -> list[RequestView]:
        async with self._session() as session:
            rows = (await session.execute(text(
                f"SELECT i.*,a.display_name AS agent_display_name,{_ACTOR_COLUMNS},"
                "d.display_name AS delegate_display_name "
                "FROM public.im_inbox i "
                "JOIN public.personal_agents a ON a.agent_id=i.agent_id "
                "LEFT JOIN public.personal_agents d ON d.agent_id=i.delegate_agent_id "
                "JOIN public.im_account_bindings b ON b.binding_id=i.actor_binding_id "
                "WHERE i.tenant_id=:tenant AND b.tenant_id=i.tenant_id "
                "AND b.ai_user_id=:user AND b.directory_user_id=:directory AND b.status='active' "
                "ORDER BY i.received_at DESC,i.inbox_id"
            ), {"tenant": principal.org_ctx.tenant_id, "user": principal.ai_user_id,
                "directory": principal.org_ctx.directory_user_id})).mappings().all()
            result = []
            for row in rows:
                actor = _actor(row)
                if actor.version != bytes(row["actor_binding_version"]):
                    continue
                replies = (await session.execute(text(
                    "SELECT delivery_id,reply_slot,state,result_code,remote_message_id "
                    "FROM public.im_deliveries WHERE origin_inbox_id=:id ORDER BY created_at"
                ), {"id": row["inbox_id"]})).mappings().all()
                # Status-only surface deliberately returns no cached answer body.
                result.append(RequestView(
                    **{name: row[name] for name in RequestView.model_fields
                       if name not in ("deliveries", "delegation")},
                    deliveries=[ReplyView(**dict(reply)) for reply in replies],
                    delegation=(DelegationView(
                        target_agent_id=row["delegate_agent_id"],
                        target_agent_display_name=row["delegate_display_name"],
                    ) if row["delegate_agent_id"] is not None else None),
                ))
            return result

    async def maintain_inbox(self) -> None:
        async with self._session(write=True) as session:
            # Pinned Procrastinate 3.10.0 worker ownership and heartbeat semantics.
            # A doing job is interrupted only if its worker is absent/stalled.
            await session.execute(text(
                "UPDATE public.im_inbox i SET state='failed',result_code='worker_interrupted',"
                "updated_at=clock_timestamp() WHERE i.state IN ('queued','running') AND ("
                f"NOT EXISTS (SELECT 1 FROM {QUEUE_SCHEMA}.procrastinate_jobs j "
                "WHERE j.id=i.queue_job_id) OR EXISTS ("
                f"SELECT 1 FROM {QUEUE_SCHEMA}.procrastinate_jobs j "
                f"LEFT JOIN {QUEUE_SCHEMA}.procrastinate_workers w ON w.id=j.worker_id "
                "WHERE j.id=i.queue_job_id AND j.task_name='personal_agents.answer' AND ("
                "j.status NOT IN ('todo','doing') OR (j.status='doing' AND (w.id IS NULL "
                "OR w.last_heartbeat < clock_timestamp() - interval '30 seconds')))))"
            ))
