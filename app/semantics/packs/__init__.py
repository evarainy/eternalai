"""Built-in read semantics, independent of the live capability registry."""

from app.semantics.packs.erp import ERP
from app.semantics.packs.menjin import MENJIN
from app.semantics.packs.oa import OA
from app.semantics.packs.tijian import TIJIAN
from app.semantics.packs.work import WORK
from app.semantics.packs.zhyw import ZHYW
from app.semantics.packs.zhzx import ZHZX

DEFAULT_PACKS = (TIJIAN, ERP, ZHZX, ZHYW, MENJIN, WORK, OA)
