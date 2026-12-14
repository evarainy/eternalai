"""Read the command center's server-rendered dashboard within one binding."""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import date, timedelta
from html.parser import HTMLParser

import httpx

from app.ports.credential_binding import PasswordBindingCredential
from app.ports.desk_zhzx import DeskZhzxStatus


class ReadError(Exception):
    def __init__(self, status: DeskZhzxStatus, http_status: int | None = None) -> None:
        super().__init__(status)
        self.status = status
        self.http_status = http_status


@dataclass(frozen=True)
class Counts:
    registered: int | None = None
    in_custody: int | None = None


@dataclass
class Dashboard:
    totals: dict[date, Counts] | None
    units: dict[str, Counts] | None


class _Page(HTMLParser):
    def __init__(self, html: str) -> None:
        super().__init__()
        self.csrf = ""
        self.day = ""
        self._login_form = False
        self._script = ""
        self.data: dict[str, str] = {}
        self.feed(html)
        self.close()

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        fields = dict(attrs)
        if tag == "form":
            self._login_form = fields.get("action") == "/users/login/"
        elif tag == "input":
            if self._login_form and fields.get("name") == "csrfmiddlewaretoken":
                self.csrf = fields.get("value") or ""
            if fields.get("id") == "dashDate":
                self.day = fields.get("value") or ""
        elif tag == "script" and fields.get("type") == "application/json":
            self._script = fields.get("id") or ""

    def handle_endtag(self, tag: str) -> None:
        if tag == "script":
            self._script = ""
        elif tag == "form":
            self._login_form = False

    def handle_data(self, data: str) -> None:
        if self._script in {"dailyTrendData", "dailyUnitsData"}:
            self.data[self._script] = data


def _check(response: httpx.Response) -> None:
    if response.status_code == 403:
        raise ReadError("permission_denied")
    if response.status_code == 401 or response.headers.get("location", "").startswith("/login/"):
        raise ReadError("expired")
    if response.status_code != 200:
        raise ReadError("upstream_error", response.status_code)


async def login(client: httpx.AsyncClient, credential: PasswordBindingCredential) -> None:
    response = await client.get("/login/")
    _check(response)
    csrf = _Page(response.text).csrf
    if not csrf:
        raise ReadError("protocol_error")
    result = await client.post(
        "/users/login/",
        headers={"Origin": str(client.base_url).rstrip("/"), "Referer": str(response.url)},
        data={
            "csrfmiddlewaretoken": csrf,
            "username": credential.login_id.get_secret_value(),
            "password": credential.password.get_secret_value(),
        },
    )
    if result.status_code == 302 and result.headers.get("location") == "/":
        return
    _check(result)
    raise ReadError("expired")


def _counts(registered: object, actual: object) -> Counts:
    if registered is not None and (type(registered) is not int or registered < 0):
        raise ReadError("protocol_error")
    if actual is not None and (type(actual) is not int or actual < 0):
        raise ReadError("protocol_error")
    return Counts(registered, actual)


async def read(client: httpx.AsyncClient, day: date) -> Dashboard:
    response = await client.get("/", params={"dash_date": day.isoformat()})
    _check(response)
    page = _Page(response.text)
    if page.csrf:
        raise ReadError("expired")
    if page.day != day.isoformat():
        raise ReadError("protocol_error")
    return Dashboard(_totals(page, day), _units(page))


def _totals(page: _Page, day: date) -> dict[date, Counts] | None:
    try:
        trend = json.loads(page.data["dailyTrendData"])
        days = [day - timedelta(days=i) for i in reversed(range(7))]
        if trend["labels"] != [d.strftime("%m-%d") for d in days]:
            return None
        # in_custody means registered, actual means physically present.
        return {
            d: _counts(registered, actual)
            for d, registered, actual in zip(
                days, trend["in_custody"], trend["actual"], strict=True,
            )
        }
    except (KeyError, ValueError, TypeError, ReadError):
        return None


def _units(page: _Page) -> dict[str, Counts] | None:
    units: dict[str, Counts] = {}
    try:
        rows = json.loads(page.data["dailyUnitsData"])
        if not isinstance(rows, list):
            return None
        for row in rows:
            name = row["unit"]
            if not isinstance(name, str) or not name.strip() or name.strip() in units:
                return None
            units[name.strip()] = (
                _counts(row["in_custody"], row["actual"]) if row["reported"] else Counts()
            )
        return units
    except (KeyError, ValueError, TypeError, ReadError):
        return None
