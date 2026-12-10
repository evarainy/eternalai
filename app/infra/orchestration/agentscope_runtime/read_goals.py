"""Recognize fixed-document questions and protect explicitly restricted requests."""

from __future__ import annotations

import re

from app.chat_sources import (
    LOCAL_READS,
    ZHYW_METRIC_LABELS,
    BudgetOverrunScope,
    asks_private_messages,
)
from app.infra.orchestration.agentscope_runtime.menjin_goals import asks_access_records

_FIXED_MATERIAL_TERMS = ("固定文档", "固定资料", "规章制度", "制度", "规范", "手册", "条款")
_MATERIAL_SELECTOR = r"这份|这本|该份|该|上述|前述|所选|本"
_MATERIAL_LOCATOR = (
    rf"(?:(?:{_MATERIAL_SELECTOR})?(?:{'|'.join(_FIXED_MATERIAL_TERMS)})|"
    rf"(?:{_MATERIAL_SELECTOR})(?:文档|资料)|《[^》]+》)"
)
_MATERIAL_SCOPE_LEAD = r"(?:请问|请)?(?:根据|依据|参照|参考|按照|按|基于)"
_MATERIAL_REFERENCE = rf"{_MATERIAL_SCOPE_LEAD}\s*{_MATERIAL_LOCATOR}"
_DOCUMENT_POLITENESS = re.compile(r"^(?:(?:请问|请|能不能|能否|可以|能|麻烦|帮我)[\s：:，,]*)+")
_DOCUMENT_REMAINDER = r"[^，,；;。！？?＋+]*$"
_DOCUMENT_LOOKUP = re.compile(
    rf"^(?:先\s*)?(?:{_MATERIAL_SCOPE_LEAD}\s*要求\s*)?"
    rf"(?:查阅|查找|查一下|查看|阅读|解读|解释)\s*{_MATERIAL_LOCATOR}{_DOCUMENT_REMAINDER}"
)
_DOCUMENT_CONTENT = re.compile(
    rf"^{_MATERIAL_LOCATOR}(?:(?:怎么|如何|怎样|有哪些|哪些)规定{_DOCUMENT_REMAINDER}|"
    r"(?:的|里|中|关于)[^，,；;。！？?]{0,40}(?:规则|条款|要求|规定|原文|出处)"
    r"(?:是什么|有哪些|写了什么)?$|"
    r"第[一二三四五六七八九十百0-9]+条(?:是什么|写了什么|原文|内容)?$)"
)
_DOCUMENT_INTERPRETATION = re.compile(
    rf"^{_MATERIAL_REFERENCE}"
    r"(?:里|中)?的?(?:规定|内容|要求)?[\s，,]*"
    rf"(?:解读|解释|(?:怎么|如何|怎样|有哪些|哪些)规定){_DOCUMENT_REMAINDER}"
)
_DOCUMENT_FOLLOWUP = re.compile(
    r"《[^》]+》|(?P<link>并(?!非|不|未|无)|后再|后(?=请|帮我)|再(?=查|看|列|问)|再|"
    r"以及|还有|同时(?=查|看|列)|然后|接着|另外|顺便|"
    r"(?:和|与|、)(?=查|看|列|问|(?:我的|本人的?)?(?i:OA|U8|Zulip|E-Mobile|ERP)|综合业务|门禁|指挥中心|监管态势|(?:职工)?体检|生产挂图|产线))"
)

_ZHYW_PERSON_LIST = re.compile(
    r"(?:查|列|展开|读取|给出|查看).{0,24}(?:人员名单|人员明细|犯人名单)"
)
_ASSISTANT_MATERIAL_REQUEST = re.compile(r"助手(?:的|发布的)?资料|获准(?:查阅|查看)?的.{1,80}资料")

_BUDGET_PAGE = re.compile(r"第\s*([1-9][0-9]{0,3})\s*页")


def requests_fixed_material(phrase: str) -> bool:
    """Recognize a single fixed-document question from the user's instruction."""
    question = _DOCUMENT_POLITENESS.sub("", phrase.strip()).rstrip("。！？?! ")
    for hit in _DOCUMENT_FOLLOWUP.finditer(question):
        link = hit["link"]
        if (
            link and question[hit.end():].strip()
            and (link != "再" or question.startswith("先")
                 or question[hit.end():].startswith(("查", "看", "列", "问")))
            and any(pattern.fullmatch(question[:hit.start()].strip()) for pattern in (
                _DOCUMENT_LOOKUP, _DOCUMENT_CONTENT, _DOCUMENT_INTERPRETATION,
            ))
        ):
            return False
    return any(pattern.fullmatch(question) for pattern in (
        _DOCUMENT_LOOKUP, _DOCUMENT_CONTENT, _DOCUMENT_INTERPRETATION,
    ))


def budget_overrun_scope(message: str) -> BudgetOverrunScope | None:
    if "超支" in message and ("预算" in message or "账套" in message or "u8" in message.casefold()):
        return "page" if _BUDGET_PAGE.search(message) else "visible_account_set"
    return None


def is_restricted_original(message: str) -> bool:
    """Only explicit original sources can protect a turn before native discovery."""
    text = "".join(message.casefold().split())
    return (
        asks_access_records(message)
        or asks_private_messages(message)
        or (
            _ZHYW_PERSON_LIST.search(message) is not None
            and any(
                term in message
                for term in (
                    "在押", "在册", "寄押", "犯人", "押犯", "综合业务",
                    *ZHYW_METRIC_LABELS.values(),
                )
            )
        )
        or _ASSISTANT_MATERIAL_REQUEST.search(message) is not None
        or any(
            capability in text or "".join(read.spec.name.casefold().split()) in text
            for capability, read in LOCAL_READS.items() if read.retention == "temporary"
        )
        or any(
            word.startswith("business.") and not word.endswith(".business_context_get")
            for word in message.casefold().split()
        )
    )
