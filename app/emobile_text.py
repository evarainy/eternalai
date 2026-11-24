"""Project the original IM editor's Markdown into E-Mobile's plain text."""

from __future__ import annotations

import re

from markdown_it import MarkdownIt
from markdown_it.token import Token

_parser = MarkdownIt("commonmark", {"html": False})
_mention = re.compile(r"(.+)\|[0-9]+")


def _inline(tokens: list[Token]) -> str:
    parts: list[str] = []
    link: tuple[str, int] | None = None
    index = 0
    while index < len(tokens):
        token = tokens[index]
        if (token.type == "strong_open" and parts and parts[-1].endswith("@")
                and index + 2 < len(tokens) and tokens[index + 1].type == "text"
                and tokens[index + 2].type == "strong_close"):
            mention = _mention.fullmatch(tokens[index + 1].content)
            if mention:
                parts.append(mention[1])
                index += 3
                continue
        if token.type in {"text", "text_special", "code_inline", "image"}:
            parts.append(token.content)
        elif token.type in {"softbreak", "hardbreak"}:
            parts.append("\n")
        elif token.type == "link_open":
            href = token.attrGet("href")
            link = (href if isinstance(href, str) else "", len(parts))
        elif token.type == "link_close" and link:
            url, start = link
            title = "".join(parts[start:])
            if url.startswith(("https://", "http://")) and url != title:
                parts.append(f" ({url})" if title else url)
            link = None
        index += 1
    return "".join(parts)


def legacy_text(source: str) -> str:
    lines: list[str] = []
    previous_end = 0
    list_item = False
    for token in _parser.parse(source):
        if token.type == "list_item_open":
            list_item = True
        if token.type == "inline":
            body = _inline(token.children or [])
        elif token.type in {"fence", "code_block"}:
            body = token.content.removesuffix("\n")
        else:
            continue
        if token.map:
            start, end = token.map
            if lines:
                lines.extend("" for _ in range(max(0, start - previous_end)))
            previous_end = end
        lines.append(f"• {body}" if list_item else body)
        list_item = False
    return "\n".join(lines)
