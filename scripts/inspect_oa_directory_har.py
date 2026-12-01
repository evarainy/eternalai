"""Report fixed protocol facts from one approved, local OA directory HAR.

Run with ``python -I -S -B scripts/inspect_oa_directory_har.py <local-har>``.
A capture reports observations for individual queries. Whole-unit coverage
requires a separate authoritative source.
"""

from __future__ import annotations

import json
import os
import stat
import sys
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, unquote_plus, urlsplit

_MAX_HAR_BYTES = 32 * 1024 * 1024
_ENDPOINTS = {
    ("GET", "/api/hrm/base/getHrmSearchTree"): "tree",
    ("POST", "/api/hrm/search/getHrmSearchResult"): "search",
    ("POST", "/api/ec/dev/table/datas"): "page",
    ("POST", "/api/ec/dev/table/counts"): "count",
}
_SORT_WIRE_MODES = {
    "": "empty",
    "[]": "literal_empty_array",
    "%5b%5d": "encoded_empty_array",
    "%255b%255d": "double_encoded_empty_array",
}


class _CaptureError(ValueError):
    """A fixed diagnostic code with no capture data."""


def _local_capture(path: Path) -> Path:
    if os.name != "nt":
        raise _CaptureError("fixed_windows_disk_required")
    from ctypes import windll

    absolute = Path(os.path.abspath(path))
    if (
        absolute.drive.startswith("\\")
        or absolute.suffix.lower() != ".har"
        or absolute.is_reserved()
        or windll.kernel32.GetDriveTypeW(absolute.anchor) != 3  # DRIVE_FIXED
    ):
        raise _CaptureError("local_capture_path_required")

    component = Path(absolute.anchor)
    for part in absolute.parts[1:]:
        if ":" in part or Path(part).is_reserved():
            raise _CaptureError("local_capture_path_required")
        component /= part
        if component.lstat().st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT:
            raise _CaptureError("local_capture_path_required")
    if not stat.S_ISREG(absolute.lstat().st_mode):
        raise _CaptureError("local_capture_path_required")
    return absolute


def _load_entries(path: Path) -> list[object]:
    with path.open("rb") as source:
        encoded = source.read(_MAX_HAR_BYTES + 1)
    if len(encoded) > _MAX_HAR_BYTES:
        raise _CaptureError("har_too_large")
    payload = json.loads(encoded)
    log = payload.get("log") if isinstance(payload, Mapping) else None
    entries = log.get("entries") if isinstance(log, Mapping) else None
    if not isinstance(entries, list):
        raise _CaptureError("har_entries_missing")
    return entries


def _response_json(entry: Mapping[str, object]) -> Mapping[str, Any] | None:
    response = entry.get("response")
    status = response.get("status") if isinstance(response, Mapping) else None
    if not isinstance(response, Mapping) or type(status) is not int or not 200 <= status < 300:
        return None
    content = response.get("content")
    text = content.get("text") if isinstance(content, Mapping) else None
    if not isinstance(text, str):
        return None
    try:
        payload = json.loads(text)
    except json.JSONDecodeError:
        return None
    return payload if isinstance(payload, Mapping) else None


@dataclass(repr=False, slots=True)
class _Search:
    department_filter: str
    pages: list[tuple[int, int]] = field(default_factory=list)
    counts: list[tuple[int, int]] = field(default_factory=list)
    failed: bool = False

    def matching_counts_in_capture_order(self) -> bool:
        if self.failed or len(self.counts) != 2 or not self.pages:
            return False
        (before_pages, before_count), (after_pages, after_count) = self.counts
        return (
            before_pages == 0
            and after_pages == len(self.pages)
            and [number for number, _ in self.pages] == list(range(1, len(self.pages) + 1))
            and sum(rows for _, rows in self.pages) == before_count == after_count
        )


def _form_text(request: Mapping[str, Any]) -> str | None:
    post_data = request.get("postData")
    if not isinstance(post_data, Mapping):
        return None
    text = post_data.get("text")
    mime_type = post_data.get("mimeType")
    if (
        not isinstance(text, str)
        or not isinstance(mime_type, str)
        or mime_type.split(";", 1)[0].strip().lower() != "application/x-www-form-urlencoded"
    ):
        return None
    return text


def _value(form: Mapping[str, list[str]], field_name: str) -> str | None:
    values = form.get(field_name, [])
    return values[0] if len(values) == 1 else None


def _sort_wire_mode(form: Mapping[str, list[str]], encoded_form: str) -> str:
    if "sortParams" not in form:
        return "missing"
    if _value(form, "sortParams") is None:
        return "ambiguous"
    for item in encoded_form.split("&"):
        name, separator, value = item.partition("=")
        if separator and unquote_plus(name) == "sortParams":
            return _SORT_WIRE_MODES.get(value.lower(), "unrecognized")
    return "unrecognized"


def inspect_capture(path: Path) -> dict[str, object]:
    searches: dict[tuple[str, str], _Search] = {}
    tree_nodes: set[tuple[str, str]] = set()
    directory_origins: set[str] = set()
    uncertain_table_origins: set[str] = set()
    sort_modes: dict[str, set[str]] = {"empty": set(), "scoped": set(), "unclassified": set()}
    tree_responses = 0
    requests_for_known_node = 0
    page_responses = 0
    unverified_requests = 0
    for entry in _load_entries(path):
        if not isinstance(entry, Mapping):
            continue
        request = entry.get("request")
        if not isinstance(request, Mapping):
            continue
        url = request.get("url")
        method = request.get("method")
        if not isinstance(url, str) or not isinstance(method, str):
            continue
        parsed = urlsplit(url)
        endpoint = _ENDPOINTS.get((method, parsed.path))
        if endpoint is None:
            continue
        if (
            parsed.scheme not in {"http", "https"}
            or not parsed.hostname
            or parsed.username is not None
            or parsed.password is not None
        ):
            raise _CaptureError("directory_url_invalid")
        origin = f"{parsed.scheme}://{parsed.netloc.lower()}"
        result = _response_json(entry)
        if endpoint == "tree":
            nodes = result.get("datas") if result is not None else None
            if not isinstance(nodes, list):
                unverified_requests += 1
                continue
            query = parse_qs(parsed.query, keep_blank_values=True, max_num_fields=128)
            root = _value(query, "id")
            requests_for_known_node += int(root is not None and (origin, root) in tree_nodes)
            tree_nodes.update(
                (origin, node_id)
                for node in nodes
                if isinstance(node, Mapping) and isinstance(node_id := node.get("id"), str)
            )
            tree_responses += 1
            directory_origins.add(origin)
            continue

        form_text = _form_text(request)
        if form_text is None:
            unverified_requests += 1
            if endpoint in {"page", "count"}:
                uncertain_table_origins.add(origin)
            continue
        form = parse_qs(form_text, keep_blank_values=True, max_num_fields=128, errors="strict")
        if endpoint == "search":
            key = result.get("sessionkey") if result is not None else None
            if not isinstance(key, str) or not key:
                unverified_requests += 1
                continue
            identity = (origin, key)
            if identity in searches:
                raise _CaptureError("directory_search_ambiguous")
            department = _value(form, "departmentid")
            if department is None:
                department_filter = "unclassified"
                unverified_requests += 1
            else:
                department_filter = "scoped" if department else "empty"
            searches[identity] = _Search(department_filter=department_filter)
            directory_origins.add(origin)
            continue

        key = _value(form, "dataKey")
        if not key:
            uncertain_table_origins.add(origin)
            unverified_requests += 1
            continue
        capture = searches.get((origin, key)) if key else None
        if capture is None:
            continue
        if result is None or result.get("status") is not True:
            capture.failed = True
            unverified_requests += 1
            continue
        if endpoint == "page":
            records = result.get("datas")
            page = _value(form, "current")
            page_number = int(page) if page and page.isascii() and page.isdecimal() else 0
            if not isinstance(records, list) or page_number < 1:
                capture.failed = True
                unverified_requests += 1
                continue
            capture.pages.append((page_number, len(records)))
            sort_modes[capture.department_filter].add(_sort_wire_mode(form, form_text))
            page_responses += 1
        elif endpoint == "count":
            count = result.get("count")
            if type(count) is not int or count < 0:
                capture.failed = True
                unverified_requests += 1
                continue
            capture.counts.append((len(capture.pages), count))

    if len(directory_origins) > 1:
        raise _CaptureError("directory_origin_ambiguous")
    if not directory_origins and unverified_requests == 0:
        raise _CaptureError("directory_capture_not_found")
    empty_searches = [
        (origin, capture)
        for (origin, _), capture in searches.items()
        if capture.department_filter == "empty"
    ]
    return {
        "status": "partial_observation" if unverified_requests else "observed",
        "tree_responses": tree_responses,
        "tree_responses_for_previously_returned_node": requests_for_known_node,
        "search_responses": len(searches),
        "empty_department_searches": len(empty_searches),
        "matched_page_responses": page_responses,
        "sort_wire_modes_by_department_filter": {
            mode: sorted(values) for mode, values in sort_modes.items()
        },
        "unverified_requests": unverified_requests,
        "empty_searches_with_matching_counts_in_capture_order": sum(
            origin not in uncertain_table_origins and capture.matching_counts_in_capture_order()
            for origin, capture in empty_searches
        ),
        "whole_unit_coverage": "unverified",
    }


def main() -> int:
    if len(sys.argv) != 2:
        print('{"status":"failed","code":"local_capture_path_required"}')
        return 2
    try:
        path = _local_capture(Path(sys.argv[1]))
        evidence = inspect_capture(path)
    except _CaptureError as exc:
        print(json.dumps({"status": "failed", "code": str(exc)}))
        return 1
    except (OSError, ValueError, RecursionError):
        print('{"status":"failed","code":"directory_capture_invalid"}')
        return 1
    print(json.dumps(evidence))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
