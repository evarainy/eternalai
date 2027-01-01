"""Exact LLM destinations. Config entries use https://host:port/path|model."""

from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler

import httpx

from app.config import approved_llm_endpoints


class LLMEgressDeniedError(ValueError):
    """Symbolic denial. Never include the configured URL or request in errors."""


@dataclass(frozen=True, slots=True)
class ApprovedLLMEndpoint:
    scheme: str
    host: str
    port: int
    path_prefix: str
    model: str

    @classmethod
    def parse(cls, url: str, model: str) -> ApprovedLLMEndpoint:
        try:
            parsed = urlsplit(url)
            port = parsed.port
        except ValueError:
            raise LLMEgressDeniedError("invalid_llm_destination") from None
        if (
            not model
            or model.strip() != model
            or parsed.scheme not in ("http", "https")
            or not parsed.hostname
            or port == 0
            or parsed.username is not None
            or re.search(r"[\x00-\x20\\%?#]", url)
            or "//" in parsed.path
            or any(s in {".", ".."} for s in parsed.path.split("/"))
            or not parsed.hostname.isascii()
            or not parsed.path.isascii()
        ):
            raise LLMEgressDeniedError("invalid_llm_destination")
        return cls(
            parsed.scheme,
            parsed.hostname,
            port or (443 if parsed.scheme == "https" else 80),
            parsed.path.rstrip("/"),
            model,
        )


@dataclass(frozen=True, slots=True)
class LLMEgressPolicy:
    endpoints: tuple[ApprovedLLMEndpoint, ...] = ()

    @classmethod
    def from_config(cls, entries: tuple[str, ...]) -> LLMEgressPolicy:
        approved = []
        for item in entries:
            url, _, model = item.partition("|")
            approved.append(ApprovedLLMEndpoint.parse(url.strip(), model.strip()))
        return cls(tuple(approved))

    @classmethod
    def from_environment(cls) -> LLMEgressPolicy:
        return cls.from_config(approved_llm_endpoints(os.environ))


def validate_llm_egress(policy: LLMEgressPolicy, url: str, model: str) -> None:
    if not policy.endpoints:
        return
    target = ApprovedLLMEndpoint.parse(url, model)
    for entry in policy.endpoints:
        if (entry.scheme, entry.host, entry.port, entry.model) == (
            target.scheme,
            target.host,
            target.port,
            target.model,
        ) and (
            target.path_prefix == entry.path_prefix
            or target.path_prefix.startswith(entry.path_prefix + "/")
        ):
            return
    raise LLMEgressDeniedError("llm_destination_not_approved")


class RejectRedirects(HTTPRedirectHandler):
    # Also run before an existing default handler on a supplied urllib opener.
    handler_order = 100

    def http_error_302(self, *args: Any, **kwargs: Any) -> None:
        raise LLMEgressDeniedError("llm_redirect_denied")

    http_error_301 = http_error_303 = http_error_307 = http_error_308 = http_error_302


def guarded_http_client(policy: LLMEgressPolicy) -> httpx.AsyncClient:
    async def guard(request: httpx.Request) -> None:
        if policy.endpoints:
            body = json.loads(request.content)
            model = body.get("model") if isinstance(body, dict) else None
            if not isinstance(model, str) or request.headers["host"] != request.url.netloc.decode():
                raise LLMEgressDeniedError("invalid_llm_request")
            validate_llm_egress(policy, str(request.url), model)

    return httpx.AsyncClient(
        follow_redirects=False, trust_env=not policy.endpoints, event_hooks={"request": [guard]}
    )
