"""Keep the original read targets separate from native tool-group activation."""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from hashlib import sha256
from typing import Any

from app.infra.orchestration.agentscope_runtime.catalog import CatalogTool
from app.knowledge.capability_selection import canonical_json

MAX_READ_TARGETS = 12

# Clause and list boundaries apply across all domains. Bindings come from the
# current discovery catalog, not from a list of business words in this parser.
_BOUNDARY = re.compile(
    r"(\s*(?:[，,、；;。！？!?\r\n]+|以及|还有|并且|同时(?=查|看|列)|"
    r"然后|接着|另外|顺便|再(?=查|看|列|问)|和|与)\s*)"
)
_MORE_PREDICATE = re.compile(
    r"^(?:多少|几(?:[个名位人辆条件项笔天次份张本家元]|$)|哪些|没有|是否|能否)|[吗么]$"
)
_INDEPENDENT_QUESTION = re.compile(
    r"多少|几[个名位人辆条件项笔天次份张本家元]|哪[个些位种条项]|"
    r"什么|是否|能否|有没有|如何|怎么样|[吗么]$|"
    r"^(?:请|帮我)?(?:查|看|列|统计).*(?:总览|汇总|明细|列表|名单|趋势|排行|详情|进度|待办|待阅)$"
)
_INHERITED_COUNT = re.compile(r"^(?:多少|几)[个名位人辆条件项笔天次份张本家元]?[了呢吗么]?$")
_SUFFIX = re.compile(r"^(?:请按|按|以|仅限|只限|截止|截至|不含|排除|从中|其中|格式|排序)")
_FILLER = re.compile(r"^(?:您好|你好|请问|麻烦|帮我|请帮我|谢谢|麻烦你了)$")


def _digest(value: Any) -> str:
    return sha256(canonical_json(value).encode()).hexdigest()


def _original_parts(message: str) -> tuple[str, ...]:
    parts: list[str] = []
    pieces = _BOUNDARY.split(message.strip())
    for index in range(0, len(pieces), 2):
        piece = pieces[index]
        if not piece or _FILLER.fullmatch(piece):
            continue
        # A quantity/state question can use “还有” as part of its predicate.
        # A previous question or an explicit list boundary keeps a separate goal.
        if (
            parts and index >= 2 and pieces[index - 1].strip() == "还有"
            and pieces[index - 2] and _MORE_PREDICATE.search(piece)
            and (_INHERITED_COUNT.fullmatch(piece) or not _INDEPENDENT_QUESTION.search(parts[-1]))
        ):
            parts[-1] += pieces[index - 1] + piece
        elif parts and _SUFFIX.match(piece):
            parts[-1] = f"{parts[-1]}，{piece}"
        else:
            parts.append(piece)
    return tuple(parts or [message.strip()])


@dataclass(frozen=True, slots=True)
class ReadTarget:
    part: int
    position: int = 0
    capability_id: str | None = None
    filters: tuple[tuple[str, str], ...] = field(default=(), repr=False)

    def matches(self, capability_id: str, digests: Mapping[str, str]) -> bool:
        return self.capability_id == capability_id and all(
            digests.get(name) == digest for name, digest in self.filters
        )


@dataclass(slots=True)
class ReadTargetPlan:
    parts: tuple[str, ...] = field(repr=False)
    tools: dict[str, CatalogTool] = field(repr=False)
    bindings: dict[int, tuple[ReadTarget, ...]] = field(default_factory=dict)
    overflow: bool = False

    @classmethod
    def from_message(
        cls, message: str, tools: tuple[CatalogTool, ...], read_sources: Mapping[str, str],
    ) -> ReadTargetPlan:
        parts = _original_parts(message)
        return cls(
            parts[:MAX_READ_TARGETS],
            {
                tool.name: tool for tool in tools
                if tool.name in read_sources or tool.kind == "write"
            },
            overflow=len(parts) > MAX_READ_TARGETS,
        )

    def prepare(self, items: list[dict[str, Any]]) -> dict[int, tuple[ReadTarget, ...]]:
        bindings: dict[int, list[ReadTarget]] = {}
        for item in items:
            part = int(item["part"])
            name = item["tool"].replace(".", "__")
            tool = self.tools.get(name)
            if tool is None or not 1 <= part <= len(self.parts):
                raise ValueError("read_target_unknown")
            phrase = item.get("phrase", "")
            position = self.parts[part - 1].find(phrase)
            filters = item.get("filters", {})
            properties = tool.input_schema.get("properties", {})
            if position < 0 or any(key not in properties for key in filters):
                raise ValueError("read_target_invalid")
            target = ReadTarget(
                part, position, tool.capability_id,
                tuple(sorted((key, _digest(value)) for key, value in filters.items())),
            )
            targets = bindings.setdefault(part, [])
            if target not in targets:
                targets.append(target)
        return {
            part: tuple(sorted(targets, key=lambda item: item.position))
            for part, targets in bindings.items()
        }

    def ordered(self) -> tuple[ReadTarget, ...]:
        return tuple(
            target
            for part, phrase in enumerate(self.parts, 1)
            for target in (self.bindings.get(part) or (self._literal_target(part, phrase),))
        )

    def _literal_target(self, part: int, phrase: str) -> ReadTarget:
        # Only a unique literal registry name or ID is inferred without a semantic declaration.
        text = "".join(phrase.casefold().split())
        matches: set[str] = set()
        for tool in self.tools.values():
            label = tool.description.partition("：")[0].partition(":")[0]
            name = "".join(label.casefold().split())
            if tool.capability_id in text or (len(name) >= 4 and name in text):
                matches.add(tool.capability_id)
        return ReadTarget(part, capability_id=next(iter(matches)) if len(matches) == 1 else None)


def read_argument_digests(arguments: Mapping[str, Any]) -> dict[str, str]:
    return {key: _digest(value) for key, value in arguments.items()}
