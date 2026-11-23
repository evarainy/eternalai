"""E-Mobile connector IPC confined to the deployment's private Unix socket."""

from __future__ import annotations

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
            code = "EMOBILE_SEND_UNCONFIRMED" if operation == "send" else "EMOBILE_UNAVAILABLE"
            raise IMClientError(code, 503, "E-Mobile connector is unavailable.") from None
        result: dict[str, Any] = response.json()
        if response.is_error:
            raise IMClientError(result["code"], 409, "E-Mobile request failed.")
        return result

    async def aclose(self) -> None:
        await self._http.aclose()
