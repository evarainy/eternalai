"""Shared credential-marker detection for text crossing safety boundaries."""

from __future__ import annotations

import re

_CREDENTIAL_MARKER = re.compile(
    r"(?i)(bearer|token|secret|password|passwd|cookie|session[_-]?id|sessionid|"
    r"session[_-]?key|"
    r"access[_-]?token|refresh[_-]?token|api[_-]?key|authorization)"
)


_HORIZONTAL_SPACE = r"[ \t\u00a0\u1680\u2000-\u200a\u202f\u205f\u3000]*"
_CREDENTIAL_ASSIGNMENT = re.compile(
    rf"((?:密码|口令|验证码|(?<![A-Za-z0-9_])PIN){_HORIZONTAL_SPACE}"
    rf"(?>[是为]{_HORIZONTAL_SPACE}(?:[:：=＝]{_HORIZONTAL_SPACE})?"
    rf"|[:：=＝]{_HORIZONTAL_SPACE}))"
    r"""(?:"[^"\r\n]*"|'[^'\r\n]*'|“[^”\r\n]*”|‘[^’\r\n]*’|[^\s，。；、！？]+)""",
    re.IGNORECASE,
)

_H = r"[ \t\u00a0\u3000]"
_TOKEN_PREFIX = (
    r"(?:模型|大模型|本轮|本次|单次|当前|系统|输入|输出|上下文|回复|回答|"
    r"最大|最多|约|共|已|支持|消耗|使用|限制|上限|预算|窗口|设置|保留)"
)
_TOKEN_NUMERIC_SUFFIX = (
    r"(?:的?(?:输出|输入|上下文)?(?:预算|上限|限制|额度|配额|消耗|开销|长度|窗口|用量|计数|计费))"
)
_TOKEN_METERING_CN_NOUN = (
    r"(?:数量|数|预算|上限|限制|消耗|开销|长度|窗口|统计|计数|计费|额度|配额|用量)"
)
_TOKEN_METERING_EN_NOUN = r"(?ai:budget|limits?|counts?|usage|length|window|cost|quota)"
_TOKEN_METERING_TAIL = r"(?:统计|说明|限制|不足|超限|是多少|怎么算|查询)"
_TOKEN_NUMBER = r"(?:[0-9]{1,6}\.[0-9]{1,2}|[0-9]{7}\.[0-9]|[0-9]{1,8})"
# Closed full-string exemption for unambiguous LLM token metering display text only.
# Total ASCII digits are bounded to <= 8 (including decimals) so phone numbers, national IDs
# and card numbers never match; possessive whitespace quantifiers prevent backtracking.
_BENIGN_TOKEN_METERING_TEXT = re.compile(
    rf"\A{_H}*+"
    rf"(?:{_TOKEN_PREFIX}{_H}*+){{0,3}}"
    rf"(?:"
    rf"{_TOKEN_NUMBER}[kKmM]?{_H}*+(?ai:tokens?)"
    rf"(?:{_H}*+{_TOKEN_NUMERIC_SUFFIX})?"
    rf"|(?ai:tokens?)(?:{_H}*+{_TOKEN_METERING_CN_NOUN}|{_H}++{_TOKEN_METERING_EN_NOUN})"
    rf"(?:{_H}*+{_TOKEN_METERING_TAIL})?"
    rf")"
    rf"{_H}*+(?:[。.!！?？]{_H}*+)?\Z"
)


def has_credential_assignment(value: str) -> bool:
    return _CREDENTIAL_ASSIGNMENT.search(value) is not None


def mask_credential_assignments(value: str) -> str:
    return _CREDENTIAL_ASSIGNMENT.sub(r"\g<1>***", value)


def has_credential_marker(value: str) -> bool:
    return bool(_CREDENTIAL_MARKER.search(value))


def has_display_text_credential_marker(value: str) -> bool:
    """Credential marker check for user-facing display text (never keys or structured fields)."""
    if _BENIGN_TOKEN_METERING_TEXT.fullmatch(value) is not None:
        return False
    return has_credential_marker(value)
