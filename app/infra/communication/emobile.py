"""E-Mobile connector IPC confined to the deployment's private Unix socket."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

import httpx2

from app.ports.im_client import IMClientError, IMClientResponse


class EMobileConnector:
    def __init__(self, socket_path: str) -> None:
        self._http = httpx2.AsyncClient(
            base_url="http://emobile", transport=httpx2.AsyncHTTPTransport(uds=socket_path),
            timeout=90, trust_env=False,
        )

    async def call(self, scope: str, operation: str, **data: Any) -> dict[str, Any]:
        try:
            response = await self._http.post("/", json={"scope": scope, "op": operation, **data})
        except httpx2.RequestError:
            code = {
                "send": "EMOBILE_SEND_UNCONFIRMED",
                "submitMediaFile": "EMOBILE_MEDIA_UNCONFIRMED",
                "submitMediaText": "EMOBILE_MEDIA_UNCONFIRMED",
            }.get(operation, "EMOBILE_UNAVAILABLE")
            raise IMClientError(code, 503, "E-Mobile connector is unavailable.") from None
        return self._result(response)

    async def upload(self, scope: str, body: AsyncIterator[bytes], **data: Any) -> str:
        try:
            response = await self._http.post(
                "/media", content=body,
                headers={"X-EMobile-Request": json.dumps({"scope": scope, **data})},
            )
        except httpx2.RequestError:
            raise IMClientError(
                "EMOBILE_MEDIA_UNCONFIRMED", 503, "E-Mobile upload is unconfirmed.",
            ) from None
        reference: str = self._result(response)["commitRef"]
        return reference

    @asynccontextmanager
    async def attachment(self, scope: str, **data: Any) -> AsyncIterator[IMClientResponse]:
        try:
            async with self._http.stream(
                "POST", "/attachment", json={"scope": scope, **data},
            ) as response:
                if response.is_error:
                    await response.aread()
                    self._result(response)

                async def body() -> AsyncIterator[bytes]:
                    try:
                        async for chunk in response.aiter_bytes():
                            yield chunk
                    except httpx2.RequestError:
                        raise IMClientError(
                            "EMOBILE_ATTACHMENT_INTERRUPTED", 502, "Attachment stream ended.",
                        ) from None

                yield IMClientResponse(response.status_code, response.headers, body())
        except httpx2.RequestError:
            raise IMClientError(
                "EMOBILE_UNAVAILABLE", 503, "E-Mobile connector is unavailable.",
            ) from None

    @staticmethod
    def _result(response: httpx2.Response) -> dict[str, Any]:
        result: dict[str, Any] = response.json()
        if response.is_error:
            raise IMClientError(result["code"], 409, "E-Mobile request failed.")
        return result

    async def aclose(self) -> None:
        await self._http.aclose()
