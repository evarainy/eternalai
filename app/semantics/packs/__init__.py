"""Built-in read semantics, independent of the live capability registry."""

from app.semantics.contracts import TermAlias
from app.semantics.packs.erp import ERP
from app.semantics.packs.menjin import MENJIN
from app.semantics.packs.oa import OA
from app.semantics.packs.tijian import TIJIAN
from app.semantics.packs.u8 import U8
from app.semantics.packs.work import WORK
from app.semantics.packs.zhyw import ZHYW
from app.semantics.packs.zhzx import ZHZX

DEFAULT_PACKS = (TIJIAN, ERP, ZHZX, ZHYW, MENJIN, WORK, OA, U8)

# Discovery only. Never inject question_ref or register measures for these sources.
SUMMARY_TERMS = (
    ("desk.list_memos", TermAlias("备忘录", ("备忘",))),
    ("desk.list_applications", TermAlias("常用应用")),
    ("emobile.latest_notifications", TermAlias("最新通知", (
        "E-Mobile通知", "E-Mobile最新通知", "旧IM通知", "旧版IM通知", "系统消息和通知",
    ))),
)
