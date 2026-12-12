"""U8's two-request RSA/AES login, shared by binding and browser entry."""

from __future__ import annotations

import base64
import json
import logging
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Any, Literal, NoReturn, TypeVar

import httpx2
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import padding, serialization
from cryptography.hazmat.primitives.asymmetric import padding as rsa_padding
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
from pydantic import SecretStr

from app.ports.credential_binding import PasswordBindingCredential
from app.ports.system_entry import SystemEntryError, U8CaptchaAnswer, U8CaptchaView

_log = logging.getLogger(__name__)
_IN_CARD_TRANSPORT = ContextVar("in_u8_card_transport", default=False)
_CardData = TypeVar("_CardData", dict[str, Any], list[Any], str)
_CardErrorKind = Literal["captcha_required", "timeout", "upstream_error", "protocol_error"]
_CONTENT_TYPE = "application/json;charset=UTF-8"


class _CardTransportLogFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        return not _IN_CARD_TRANSPORT.get()


# HTTPX2's request-completion log includes the full URL.
logging.getLogger("httpx2").addFilter(_CardTransportLogFilter())


@dataclass(frozen=True)
class U8Context:
    gsdm: str
    ztbh: str
    kjnd: str
    gsmc: str | None = None
    ztmc: str | None = None


class U8CardApiError(RuntimeError):
    def __init__(self, kind: _CardErrorKind) -> None:
        super().__init__(kind)
        self.kind = kind


class U8Login:
    def __init__(self, *, base_url: str, public_key_path: Path, timeout: float) -> None:
        self._base = base_url
        self._key_path = public_key_path
        self._timeout = timeout

    async def get_captcha(self) -> U8CaptchaView:
        try:
            async with httpx2.AsyncClient(timeout=self._timeout, trust_env=False) as client:
                response = await client.get(self._base + "/pub/user/getGifCode")
                response.raise_for_status()
                result = response.json()
            if result["status"] != 200:
                _reject(result)
            data = result["data"]
            header, encoded = data["BAS64"].split(",", 1)
            if header.replace(" ", "") != "data:image/png;base64":
                raise ValueError("U8 captcha must be a PNG image")
            base64.b64decode(encoded, validate=True)
            return U8CaptchaView(guid=data["GUID"], image="data:image/png;base64," + encoded)
        except Exception as exc:
            failure = _failure(exc)
            _log.warning("system_entry target=u8 stage=captcha result=failed code=%s status=%s",
                         failure.code, failure.upstream_status)
            raise failure from None

    async def login(
        self, credential: PasswordBindingCredential, *, captcha: U8CaptchaAnswer | None = None,
    ) -> SecretStr:
        token, _ = await self.login_with_session(credential, captcha=captcha)
        return token

    async def login_with_session(
        self, credential: PasswordBindingCredential, *, captcha: U8CaptchaAnswer | None = None,
    ) -> tuple[SecretStr, int]:
        if captcha is None:
            raise SystemEntryError("entry_captcha_required")
        stage = "key"
        try:
            try:
                public_key = serialization.load_pem_public_key(self._key_path.read_bytes())
                if not isinstance(public_key, rsa.RSAPublicKey):
                    raise ValueError("U8 key must be RSA")
            except (OSError, ValueError, TypeError):
                raise SystemEntryError("entry_configuration_error") from None
            async with httpx2.AsyncClient(
                timeout=self._timeout, trust_env=False, follow_redirects=False,
            ) as client:
                response = await client.post(self._base + "/pub/common/getEncrySecrtKey", json={})
                response.raise_for_status()
                key_result = response.json()
                if key_result["status"] != 200:
                    _reject(key_result)
                # U8 signs the session-key block; the browser recovers it with its public key.
                key = public_key.recover_data_from_signature(
                    base64.b64decode(key_result["data"]), rsa_padding.PKCS1v15(), None,
                ).decode().split("_", 1)[0].encode()
                body = json.dumps({
                    "user": credential.login_id.get_secret_value().strip(),
                    "GUID": captcha.guid,
                    "AUTHCODE": captcha.code.get_secret_value(),
                    "ywrq": date.today().strftime("%Y%m%d"),
                    "loginType": self._base + "/login",
                    "password": base64.b64encode(
                        credential.password.get_secret_value().encode(),
                    ).decode(),
                }, ensure_ascii=False).encode()
                stage = "login"
                response = await client.post(
                    self._base + "/pub/user/login", content=_encrypt(key, body),
                    headers={"Content-Type": _CONTENT_TYPE},
                )
                response.raise_for_status()
                result = json.loads(_decrypt(key, response.json()))
            # The native client accepts 300 as a warning with a completed login.
            if result["status"] not in (200, 300):
                _reject(result)
            data = result["data"]
            token = data["token"]
            if not isinstance(token, str) or not token:
                raise ValueError("U8 token missing")
            _log.info("system_entry target=u8 stage=login result=accepted")
            return SecretStr(token), _expire_seconds(data.get("expireTime"))
        except Exception as exc:
            failure = _failure(exc)
            _log.warning("system_entry target=u8 stage=%s result=failed code=%s status=%s",
                         stage, failure.code, failure.upstream_status)
            raise failure from None

    async def get_context(self, token: SecretStr) -> U8Context:
        data = await self._card_post(token, "/pub/user/getContext", dict)
        gsdm, ztbh, ywrq = (_context_field(data.get(key)) for key in ("gsdm", "ZTBH", "ywrq"))
        try:
            business_date = date.fromisoformat(ywrq)
        except ValueError:
            raise U8CardApiError("protocol_error") from None
        return U8Context(
            gsdm, ztbh, business_date.isoformat()[:4],
            gsmc=_optional_context_field(data, "gsmc", "GSMC", "dwmc", "DWMC"),
            ztmc=_optional_context_field(data, "ztmc", "ZTMC"),
        )

    async def list_budget_schemes(self, token: SecretStr, ctx: U8Context) -> list[str]:
        data = await self._card_post(token, "/pubys/basic/basicinfodata", list, body={
            "GSDM": ctx.gsdm, "KJND": ctx.kjnd, "ZTH": ctx.ztbh,
            "LBDM": "YSFA", "ISCHANGE": "1", "MODCODE": "GBI",
        })
        schemes = []
        for item in data:
            if not isinstance(item, dict):
                raise U8CardApiError("protocol_error")
            name = item.get("DMMC")
            if not isinstance(name, str) or not name.strip():
                raise U8CardApiError("protocol_error")
            schemes.append(name)
        return schemes

    async def get_budget_component(
        self, token: SecretStr, ctx: U8Context, *,
        bcname: Literal["YSZXJD", "YSZXQKB"], ysfa: str,
    ) -> dict[str, Any]:
        data = await self._card_post(token, "/pubys/api/getZBBusinessComponentData", dict, body={
            "GSDM": ctx.gsdm, "KJND": ctx.kjnd, "ZTH": ctx.ztbh, "BCNAME": bcname,
            "CONDITION": {"YSFA": ysfa, "SHOWWY": "1"},
        })
        if bcname == "YSZXJD":
            if not isinstance(data.get("TOTAL"), dict) or not isinstance(
                data.get("MONTHLIST"), list,
            ):
                raise U8CardApiError("protocol_error")
        elif not isinstance(data.get("YSZXQKLIST"), list):
            raise U8CardApiError("protocol_error")
        return data

    async def request_refresh_token(self, token: SecretStr) -> SecretStr:
        data = await self._card_post(
            token, "/pub/user/refreshToken", str, body={"Authorization": token.get_secret_value()},
        )
        return SecretStr(data)

    async def _card_post(
        self, token: SecretStr, path: str, expected: type[_CardData], *,
        body: dict[str, Any] | None = None,
    ) -> _CardData:
        marker = _IN_CARD_TRANSPORT.set(True)
        try:
            async with httpx2.AsyncClient(
                timeout=self._timeout, trust_env=False, follow_redirects=False,
            ) as client:
                response = await client.post(self._base + path, headers={
                    "Authorization": token.get_secret_value(), "Content-Type": _CONTENT_TYPE,
                }, json=body)
        except httpx2.TimeoutException:
            raise U8CardApiError("timeout") from None
        except (httpx2.RemoteProtocolError, httpx2.DecodingError, UnicodeError):
            raise U8CardApiError("protocol_error") from None
        except (httpx2.RequestError, httpx2.InvalidURL):
            raise U8CardApiError("upstream_error") from None
        finally:
            _IN_CARD_TRANSPORT.reset(marker)

        if response.status_code == 401:
            raise U8CardApiError("captcha_required")
        if response.status_code != 200:
            raise U8CardApiError("upstream_error")
        try:
            payload = response.json()
        except ValueError:
            raise U8CardApiError("protocol_error") from None
        if not isinstance(payload, dict) or type(payload.get("status")) is not int:
            raise U8CardApiError("protocol_error")
        if payload["status"] != 200:
            message = " ".join(value for key in ("msg", "message", "errorMsg")
                               if isinstance(value := payload.get(key), str)).casefold()
            if any(word in message for word in (
                "授权失效", "授权无效", "认证失效", "过期", "未登录", "重新登录", "token",
                "unauthorized", "not logged in", "expired", "login again",
            )):
                raise U8CardApiError("captcha_required")
            raise U8CardApiError("upstream_error")
        data = payload.get("data")
        if not isinstance(data, expected) or (isinstance(data, str) and not data.strip()):
            detail = payload.get("message")
            if isinstance(detail, str) and detail.strip():
                raise U8CardApiError("captcha_required")
            raise U8CardApiError("protocol_error")
        return data


def _optional_context_field(data: dict[str, Any], *keys: str) -> str | None:
    for key in keys:
        value = data.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return None


def _context_field(value: object) -> str:
    if not isinstance(value, str) or not value.strip():
        raise U8CardApiError("protocol_error")
    return value.strip()


def _expire_seconds(value: object) -> int:
    if isinstance(value, str) and value.isascii() and value.isdecimal():
        digits = value.lstrip("0")
        value = 86400 if len(digits) > 5 else int(digits or "0")
    if not isinstance(value, int) or isinstance(value, bool) or value <= 0:
        return 3600
    return min(max(value, 300), 86400)


def _reject(result: dict[str, Any]) -> NoReturn:
    code = result["status"]
    if not isinstance(code, int):
        raise ValueError("U8 business status must be numeric")
    message = " ".join(value for name in ("msg", "errorMsg", "msgDetails")
                       if isinstance(value := result.get(name), str)).casefold()
    if any(text in message for text in (
        "验证码已过期", "验证码过期", "验证码已失效", "验证码失效", "verification code expired",
        "verification code has expired", "captcha expired",
    )):
        raise SystemEntryError("entry_captcha_expired", upstream_status=code)
    if any(text in message for text in (
        "验证码错误", "验证码不正确", "验证码校验失败",
        "verification code error", "invalid captcha",
    )):
        raise SystemEntryError("entry_captcha_invalid", upstream_status=code)
    if any(text in message for text in (
        "username or password error", "用户名或密码错误", "用户或密码错误", "账号或密码错误",
    )):
        raise SystemEntryError("entry_credentials_rejected", upstream_status=code)
    raise SystemEntryError("entry_upstream_rejected", upstream_status=code)


def _failure(exc: Exception) -> SystemEntryError:
    if isinstance(exc, SystemEntryError):
        return exc
    if isinstance(exc, httpx2.TimeoutException):
        return SystemEntryError("entry_timeout")
    if isinstance(exc, httpx2.HTTPStatusError):
        return SystemEntryError(
            "entry_upstream_http_error", upstream_status=exc.response.status_code,
        )
    if isinstance(exc, (httpx2.DecodingError, httpx2.RemoteProtocolError,
                        ValueError, KeyError, TypeError, InvalidSignature)):
        return SystemEntryError("entry_invalid_response")
    if isinstance(exc, httpx2.RequestError):
        return SystemEntryError("entry_connection_failed")
    return SystemEntryError("entry_unavailable")


def _encrypt(key: bytes, data: bytes) -> bytes:
    padder = padding.PKCS7(128).padder()
    padded = padder.update(data) + padder.finalize()
    cipher = Cipher(algorithms.AES(key), modes.ECB()).encryptor()
    return base64.b64encode(cipher.update(padded) + cipher.finalize())


def _decrypt(key: bytes, data: str) -> bytes:
    cipher = Cipher(algorithms.AES(key), modes.ECB()).decryptor()
    padded = cipher.update(base64.b64decode(data)) + cipher.finalize()
    unpadder = padding.PKCS7(128).unpadder()
    return unpadder.update(padded) + unpadder.finalize()
