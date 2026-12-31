"""OA login preflight session for tests without a captcha challenge."""

from __future__ import annotations

from typing import Any


class CaptchaNotRequiredSession:
    async def get_json(
        self,
        path: str,
        params: dict[str, str],
    ) -> dict[str, Any]:
        del path, params
        raise AssertionError("captcha preflight must use post_form")

    async def post_form(
        self,
        path: str,
        fields: dict[str, str],
    ) -> dict[str, Any]:
        assert path == "/api/hrm/login/getLoginForm"
        assert fields == {}
        return {"loginSetting": {"hasValidateCode": False}}

    def cookies(self) -> dict[str, str]:
        return {}
