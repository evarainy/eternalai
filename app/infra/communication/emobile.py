"""E-Mobile connector IPC confined to the deployment's private Unix socket."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from typing import Any

import httpx2

from app.ports.im_client import IMClientError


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

    @staticmethod
    def _result(response: httpx2.Response) -> dict[str, Any]:
        result: dict[str, Any] = response.json()
        if response.is_error:
            raise IMClientError(result["code"], 409, "E-Mobile request failed.")
        return result

    async def aclose(self) -> None:
        await self._http.aclose()
