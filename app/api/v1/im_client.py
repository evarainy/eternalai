"""Same-origin current-user API and file streams, with host auth and CSRF."""

from __future__ import annotations

import logging
from base64 import b64decode
from collections.abc import AsyncIterator, Awaitable, Callable, Coroutine
from contextlib import AsyncExitStack
from typing import Annotated, Any, Literal
from urllib.parse import quote, unquote

import anyio
from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from fastapi.responses import JSONResponse, StreamingResponse
from fastapi.routing import APIRoute
from pydantic import BaseModel, ConfigDict, Field, SecretStr, TypeAdapter, ValidationError
from starlette.requests import ClientDisconnect
from starlette.routing import Match
from starlette.types import Receive, Scope, Send

from app.api.v1.csrf import PrincipalDependency
from app.emobile import MAX_MEDIA_BYTES, MAX_MEDIA_THUMBNAIL_BYTES, EMobileService
from app.im_client import IMClientService
from app.ports.auth import Principal
from app.ports.im_client import IMClientError, IMClientRequest, IMClientResponse

_LOG = logging.getLogger("uvicorn.error.im_client")
_NO_STORE = {"Cache-Control": "private, no-store"}
_METHODS = ["GET", "POST", "PATCH", "DELETE", "PUT", "HEAD", "OPTIONS"]
_RASTER_MEDIA = {"image/png", "image/jpeg", "image/gif", "image/webp"}
_MEDIA_PREVIEW_TYPES = {*_RASTER_MEDIA, "application/pdf"}


def _error_response(error: IMClientError) -> JSONResponse:
    headers = {**error.headers, **_NO_STORE}
    if error.http_status == 401:
        headers["WWW-Authenticate"] = "Session"
    return JSONResponse(
        {"detail": {"code": error.code, "message": error.message}},
        status_code=error.http_status, headers=headers,
    )


def _denied() -> IMClientError:
    return IMClientError("im_endpoint_not_allowed", 404, "IM endpoint is not allowed.")


class _EMobileRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    op: Literal["start", "restart", "captcha", "reconnect"]
    connection: str | None = Field(default=None, max_length=64)


class _EMobileLogin(BaseModel):
    model_config = ConfigDict(extra="forbid")
    op: Literal["login"]
    connection: str = Field(min_length=1, max_length=64)
    challenge: str = Field(min_length=1, max_length=64)
    answer: SecretStr = Field(min_length=1, max_length=128)


_CursorDigits = Annotated[str, Field(pattern="^[0-9]+$")]
_Cursor = Annotated[int, Field(strict=True, ge=0)] | _CursorDigits
_HistoryCursor = (
    Annotated[int, Field(strict=True)]
    | Annotated[float, Field(strict=True, allow_inf_nan=False)]
    | _CursorDigits
)


class _EMobileConversations(BaseModel):
    model_config = ConfigDict(extra="forbid")
    op: Literal["conversations"]
    connection: str = Field(min_length=1, max_length=64)
    cursor: _Cursor | None = None


class _EMobileTarget(BaseModel):
    model_config = ConfigDict(extra="forbid")
    targetId: str = Field(min_length=1, max_length=256)
    connection: str = Field(min_length=1, max_length=64)
    isGroup: bool


class _EMobileHistory(_EMobileTarget):
    op: Literal["history"]
    cursor: _HistoryCursor | None = None


class _EMobileResolve(_EMobileTarget):
    op: Literal["resolve"]


class _EMobileMarkRead(_EMobileTarget):
    op: Literal["markRead"]
    generation: str = Field(min_length=1, max_length=64)
    sequence: int = Field(strict=True, ge=0)


class _EMobileSend(_EMobileTarget):
    op: Literal["send"]
    generation: str = Field(min_length=1, max_length=64)
    text: str = Field(min_length=1, max_length=10000, repr=False)
    replyKey: str | None = Field(default=None, max_length=128)
    messageId: str | None = Field(default=None, pattern=r"^[0-9a-f]{32}$")


_MediaIdentifier = Annotated[str, Field(pattern=r"^[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$")]
_MediaIndex = Annotated[int, Field(ge=0, lt=10)]
_MediaDigest = Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]


class _MediaThumbnail(BaseModel):
    model_config = ConfigDict(extra="forbid")
    size: int = Field(strict=True, gt=0, le=MAX_MEDIA_THUMBNAIL_BYTES)
    digest: _MediaDigest = Field(repr=False)


class _MediaManifestItem(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(min_length=1, max_length=255, pattern=r"^[^/\\\x00-\x1f\x7f]+$", repr=False)
    contentType: str = Field(
        max_length=128, pattern=r"^[a-z0-9][a-z0-9.+_-]*/[a-z0-9][a-z0-9.+_-]*$",
    )
    size: int = Field(strict=True, gt=0, le=MAX_MEDIA_BYTES)
    digest: _MediaDigest = Field(repr=False)
    inlineThumbnail: _MediaThumbnail | None = Field(default=None, repr=False)


class _EMobilePrepareMedia(_EMobileTarget):
    op: Literal["prepareMedia"]
    generation: _MediaIdentifier
    text: str | None = Field(default=None, min_length=1, max_length=10000, repr=False)
    replyKey: str | None = Field(default=None, max_length=128)
    files: list[_MediaManifestItem] = Field(min_length=1, max_length=10, repr=False)


class _EMobileMediaOperation(BaseModel):
    model_config = ConfigDict(extra="forbid")
    connection: _MediaIdentifier
    generation: _MediaIdentifier
    actionId: _MediaIdentifier


class _EMobileMediaText(_EMobileMediaOperation):
    op: Literal["submitMediaText"]
    text: str = Field(min_length=1, max_length=10000, repr=False)


class _EMobileMediaFile(_EMobileMediaOperation):
    index: _MediaIndex


class _EMobileEvents(BaseModel):
    model_config = ConfigDict(extra="forbid")
    op: Literal["events"]
    connection: str = Field(min_length=1, max_length=64)
    generation: str = Field(min_length=1, max_length=64)
    sequence: int = Field(ge=0)
    unreadVersion: int | None = Field(default=None, strict=True, ge=0)


class _EMobileSearch(BaseModel):
    model_config = ConfigDict(extra="forbid")
    op: Literal["search"]
    connection: str = Field(min_length=1, max_length=64)
    query: str = Field(min_length=1, max_length=128)


class _EMobilePeer(BaseModel):
    model_config = ConfigDict(extra="forbid")
    op: Literal["peer"]
    connection: str = Field(min_length=1, max_length=64)
    zulipUserId: int = Field(strict=True, gt=0)


class _EMobileDirectoryPeer(BaseModel):
    model_config = ConfigDict(extra="forbid")
    op: Literal["directoryPeer"]
    connection: str = Field(min_length=1, max_length=64)
    directoryRef: str = Field(min_length=1, max_length=512, repr=False)


_EMOBILE_INPUT: TypeAdapter[
    _EMobileRequest | _EMobileLogin | _EMobileConversations | _EMobileHistory
    | _EMobileSend | _EMobileEvents | _EMobileSearch | _EMobileResolve | _EMobilePeer
    | _EMobilePrepareMedia | _EMobileMediaText | _EMobileMarkRead | _EMobileDirectoryPeer
] = TypeAdapter(Annotated[
    _EMobileRequest | _EMobileLogin | _EMobileConversations | _EMobileHistory
    | _EMobileSend | _EMobileEvents | _EMobileSearch | _EMobileResolve | _EMobilePeer
    | _EMobilePrepareMedia | _EMobileMediaText | _EMobileMarkRead | _EMobileDirectoryPeer,
    Field(discriminator="op"),
])


class IMClientRoute(APIRoute):
    def matches(self, scope: Scope) -> tuple[Match, Scope]:
        match, child_scope = super().matches(scope)
        return (Match.FULL if match == Match.PARTIAL else match), child_scope

    async def handle(self, scope: Scope, receive: Receive, send: Send) -> None:
        # Keep the original method and FastAPI dependency solving for all methods.
        await self.app(scope, receive, send)

    def get_route_handler(self) -> Callable[[Request], Coroutine[Any, Any, Response]]:
        original = super().get_route_handler()

        async def handler(request: Request) -> Response:
            try:
                response = await original(request)
            except IMClientError as error:
                response = _error_response(error)
            except HTTPException as error:
                response = JSONResponse(
                    {"detail": error.detail}, status_code=error.status_code,
                    headers=error.headers,
                )
            response.headers.update(_NO_STORE)
            return response

        return handler


class IMClientStreamingResponse(StreamingResponse):
    def __init__(
        self, response: IMClientResponse, stack: AsyncExitStack, *,
        revalidate: Callable[[], Awaitable[None]],
    ) -> None:
        super().__init__(response.body, status_code=response.status, headers=response.headers)
        self._stack, self._revalidate = stack, revalidate
        self._sent = 0
        self._result = "cancelled"

    async def stream_response(self, send: Send) -> None:
        # This runs before http.response.start, not in an iterator's first yield.
        try:
            await self._revalidate()
        except IMClientError as error:
            self._result = "denied"
            response = _error_response(error)
            await send({"type": "http.response.start", "status": response.status_code,
                        "headers": response.raw_headers})
            await send({"type": "http.response.body", "body": response.body})
            return
        await send({"type": "http.response.start", "status": self.status_code,
                    "headers": self.raw_headers})
        try:
            async for chunk in self.body_iterator:
                await self._revalidate()
                await send({"type": "http.response.body", "body": chunk, "more_body": True})
                self._sent += len(chunk)
        except IMClientError as error:
            self._result = "denied" if error.http_status in (401, 409, 503) else "upstream_failed"
            # No final body: the ASGI server closes an incomplete response. Headers
            # already sent cannot be replaced, and JSON must not enter a file stream.
            return
        await send({"type": "http.response.body", "body": b"", "more_body": False})
        self._result = "complete"

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        try:
            await super().__call__(scope, receive, send)
        except ClientDisconnect:
            self._result = "cancelled"
        finally:
            with anyio.CancelScope(shield=True):
                await self._stack.aclose()
            _LOG.info(
                "im_client stage=stream result=%s bytes_sent=%s range_result=%s",
                self._result, self._sent, self.status_code,
            )


def make_router(
    service: IMClientService | None, require_principal: PrincipalDependency,
    *, emobile: EMobileService | None = None,
) -> APIRouter:
    router = APIRouter(route_class=IMClientRoute)

    def available() -> IMClientService:
        if service is None:
            raise IMClientError("im_disabled", 503, "IM is not configured.")
        return service

    @router.api_route("/identity", methods=_METHODS, response_model=None)
    async def identity(
        request: Request, principal: Principal = Depends(require_principal),
    ) -> Response:
        if (request.method != "GET" or request.scope.get("raw_path")
                != b"/api/v1/im-client/identity"):
            raise _denied()
        return JSONResponse(await available().identity(principal))

    async def exchange(
        request: Request, principal: Principal, kind: str, body_done: anyio.Event,
    ) -> Response:
        current = available()
        if kind == "api" and len(request.headers.getlist("content-type")) > 1:
            raise _denied()
        prefix = b"/api/v1/im-client/" + (b"zulip" if kind == "api" else b"files")
        raw_path = request.scope.get("raw_path", b"")
        if not raw_path.startswith(prefix + b"/"):
            raise _denied()
        try:
            path = raw_path[len(prefix):].decode("ascii")
        except UnicodeDecodeError:
            raise _denied() from None
        headers = {name: request.headers[name]
                   for name in ("content-type", "range", "accept") if name in request.headers}
        lengths = request.headers.getlist("content-length")
        if len(lengths) == 1 and lengths[0].isascii() and lengths[0].isdecimal():
            headers["content-length"] = lengths[0]
        buffered_body = None
        if (kind == "api" and headers.get("content-type", "").split(";", 1)[0].strip().lower()
                != "multipart/form-data"):
            buffered_body = await request.body()
            body_done.set()
        lease = await current.acquire(principal)
        expected_im_users = request.headers.getlist("x-eternalai-expected-im-user")
        if expected_im_users:
            if (
                len(expected_im_users) != 1
                or expected_im_users[0] != lease.snapshot.binding.im_user_id
            ):
                raise IMClientError(
                    "im_identity_mismatch", 409, "IM identity does not match.",
                )

        async def request_body() -> AsyncIterator[bytes]:
            if buffered_body is not None:
                yield buffered_body
            else:
                async for chunk in request.stream():
                    yield chunk
                body_done.set()

        upstream = IMClientRequest(
            kind="api" if kind == "api" else "file", method=request.method, path=path,
            query=request.scope["query_string"], headers=headers,
            body=request_body(), session_scope=lease.scope,
        )
        stack = AsyncExitStack()
        try:
            response = await stack.enter_async_context(current.request(lease, upstream))
            if kind == "file":
                async def revalidate() -> None:
                    await current.revalidate(lease)

                return IMClientStreamingResponse(response, stack, revalidate=revalidate)
            body = b"".join([chunk async for chunk in response.body])
            await current.revalidate(lease)
            return Response(body, status_code=response.status, headers=response.headers)
        except BaseException:
            with anyio.CancelScope(shield=True):
                await stack.aclose()
            raise
        finally:
            if kind != "file":
                with anyio.CancelScope(shield=True):
                    await stack.aclose()

    async def proxy(request: Request, principal: Principal, kind: str) -> Response:
        # API/upload bodies have one reader; the listener waits for it to finish.
        # Files forward no body, so listen while identity and upstream headers wait.
        body_done = anyio.Event()
        if kind == "file":
            body_done.set()
        response: Response | None = None
        async with anyio.create_task_group() as tasks:
            async def disconnect() -> None:
                await body_done.wait()
                while True:
                    if (await request.receive())["type"] == "http.disconnect":
                        tasks.cancel_scope.cancel()
                        return

            tasks.start_soon(disconnect)
            try:
                response = await exchange(request, principal, kind, body_done)
            except IMClientError as error:
                response = _error_response(error)
            finally:
                tasks.cancel_scope.cancel()
        return response if response is not None else Response(status_code=499, headers=_NO_STORE)

    @router.api_route("/zulip/{path:path}", methods=_METHODS, response_model=None)
    async def api(
        request: Request, path: str, principal: Principal = Depends(require_principal),
    ) -> Response:
        return await proxy(request, principal, "api")

    @router.api_route("/files/{path:path}", methods=_METHODS, response_model=None)
    async def files(
        request: Request, path: str, principal: Principal = Depends(require_principal),
    ) -> Response:
        return await proxy(request, principal, "file")

    if emobile is not None:
        async def emobile_until_disconnect(
            request: Request, run: Callable[[], Awaitable[Response]], *,
            body_done: anyio.Event | None = None,
        ) -> Response:
            response: Response = Response(status_code=499)
            async with anyio.create_task_group() as tasks:
                async def disconnect() -> None:
                    if body_done is not None:
                        await body_done.wait()
                    while (await request.receive())["type"] != "http.disconnect":
                        pass
                    tasks.cancel_scope.cancel()

                tasks.start_soon(disconnect)
                try:
                    response = await run()
                except IMClientError as error:
                    response = _error_response(error)
                finally:
                    tasks.cancel_scope.cancel()
            return response

        @router.post("/emobile/upload", response_model=None, include_in_schema=False)
        async def emobile_upload(
            request: Request, principal: Principal = Depends(require_principal),
        ) -> Response:
            if (request.method != "POST"
                    or request.scope.get("raw_path") != b"/api/v1/im-client/emobile/upload"):
                raise _denied()
            if request.headers.getlist("content-type") != ["application/octet-stream"]:
                raise IMClientError("EMOBILE_INPUT_INVALID", 422, "Invalid E-Mobile upload.")
            try:
                payload = _EMobileMediaFile.model_validate({
                    "connection": request.headers.get("x-emobile-connection"),
                    "generation": request.headers.get("x-emobile-generation"),
                    "actionId": request.headers.get("x-emobile-action"),
                    "index": request.headers.get("x-emobile-index"),
                })
            except ValidationError:
                raise IMClientError(
                    "EMOBILE_INPUT_INVALID", 422, "Invalid E-Mobile upload.",
                ) from None
            body_done = anyio.Event()

            async def body() -> AsyncIterator[bytes]:
                size = 0
                try:
                    async for chunk in request.stream():
                        size += len(chunk)
                        if size > MAX_MEDIA_BYTES + MAX_MEDIA_THUMBNAIL_BYTES:
                            raise IMClientError(
                                "EMOBILE_MEDIA_TOO_LARGE", 413, "File exceeds the upload limit.",
                            )
                        if chunk:
                            yield chunk
                except ClientDisconnect:
                    raise IMClientError(
                        "EMOBILE_REQUEST_CANCELLED", 499, "Upload was cancelled.",
                    ) from None
                body_done.set()

            async def run() -> Response:
                result = await emobile.send_media_file(principal, body(), **payload.model_dump())
                return JSONResponse(result)

            return await emobile_until_disconnect(request, run, body_done=body_done)

        @router.get(
            "/emobile/attachment/{reference}/{mode}", response_model=None, include_in_schema=False,
        )
        async def emobile_attachment(
            request: Request, reference: str, mode: Literal["thumbnail", "original", "download"],
            principal: Principal = Depends(require_principal),
        ) -> Response:
            path = f"/api/v1/im-client/emobile/attachment/{reference}/{mode}"
            if (request.method != "GET" or request.scope.get("raw_path") != path.encode()
                    or len(reference) != 64
                    or any(char not in "0123456789abcdef" for char in reference)):
                raise _denied()
            stack = AsyncExitStack()

            async def run() -> Response:
                variant = "thumbnail" if mode == "thumbnail" else "original"
                upstream, revalidate = await stack.enter_async_context(
                    emobile.read_attachment(principal, reference=reference, variant=variant),
                )
                mime = upstream.headers["content-type"]
                if mode == "thumbnail" and mime not in _RASTER_MEDIA:
                    raise IMClientError(
                        "ATTACHMENT_RESPONSE_REJECTED", 502, "Thumbnail is not an image.",
                    )
                preview = mode != "download" and mime in _MEDIA_PREVIEW_TYPES
                disposition = "inline" if preview else "attachment"
                supplied_name = unquote(upstream.headers.get("x-emobile-filename", ""))
                name = supplied_name.replace("\\", "/").rsplit("/", 1)[-1]
                name = "".join(char for char in name if char.isprintable()).strip(" .")
                if name:
                    disposition += "; filename*=UTF-8''" + quote(name, safe="")
                headers = {
                    "Content-Disposition": disposition,
                    "Content-Type": mime if preview else "application/octet-stream",
                    "Content-Length": upstream.headers["content-length"],
                    "X-Content-Type-Options": "nosniff",
                }
                return IMClientStreamingResponse(
                    IMClientResponse(upstream.status, headers, upstream.body),
                    stack, revalidate=revalidate,
                )

            response: Response | None = None
            try:
                response = await emobile_until_disconnect(request, run)
                return response
            finally:
                if not isinstance(response, IMClientStreamingResponse):
                    with anyio.CancelScope(shield=True):
                        await stack.aclose()

        @router.get("/emobile/avatar", response_model=None, include_in_schema=False)
        async def emobile_avatar(
            request: Request,
            target_id: Annotated[str, Query(min_length=1, max_length=256)],
            generation: Annotated[str, Query(min_length=1, max_length=64)],
            principal: Principal = Depends(require_principal),
        ) -> Response:
            raw_path = request.scope.get("raw_path")
            if request.method != "GET" or raw_path != b"/api/v1/im-client/emobile/avatar":
                raise _denied()
            result = await emobile.execute(
                principal, "avatar", targetId=target_id, generation=generation,
            )
            avatar = result["avatar"]
            if avatar is None:
                raise IMClientError("EMOBILE_AVATAR_NOT_FOUND", 404, "No contact avatar.")
            return Response(
                content=b64decode(avatar["data"], validate=True), media_type=avatar["mimeType"],
                headers={"X-Content-Type-Options": "nosniff"},
            )

        @router.api_route("/emobile", methods=_METHODS, response_model=None)
        async def emobile_request(
            request: Request, principal: Principal = Depends(require_principal),
        ) -> Response:
            if request.scope.get("raw_path") != b"/api/v1/im-client/emobile":
                raise _denied()
            if request.method == "GET":
                return JSONResponse(await emobile.execute(principal, "status"))
            if request.method != "POST":
                raise _denied()
            try:
                payload = _EMOBILE_INPUT.validate_json(await request.body())
            except ValidationError:
                raise IMClientError(
                    "EMOBILE_INPUT_INVALID", 422, "Invalid E-Mobile request.",
                ) from None
            values = payload.model_dump(exclude={"op"}, exclude_none=True)
            if isinstance(payload, _EMobileLogin):
                values["answer"] = payload.answer.get_secret_value()
            async def run() -> Response:
                return JSONResponse(await emobile.execute(principal, payload.op, **values))

            if isinstance(payload, (_EMobileEvents, _EMobileMediaText)):
                return await emobile_until_disconnect(request, run)
            return await run()

    @router.api_route("", methods=_METHODS, response_model=None)
    @router.api_route("/{path:path}", methods=_METHODS, response_model=None)
    async def unknown(
        request: Request, principal: Principal = Depends(require_principal), path: str = "",
    ) -> Any:
        raise _denied()

    return router
