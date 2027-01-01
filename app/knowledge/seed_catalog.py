"""Initial review material. Creating or publishing a tenant draft is an admin action."""

from app.knowledge.declarative import validate_declarative_entry
from app.ports.knowledge_base import KnowledgeEntry

_SYSTEMS = (
    (
        "oa",
        "OA 办公系统",
        "公文、流程和系统消息",
        "待办表示流程待处理，待阅表示公文待阅读。",
        "流程状态与公文阅读状态分别来自各自清单。",
    ),
    (
        "emobile",
        "E-Mobile",
        "移动办公通知",
        "通知是移动办公端的消息提醒。",
        "通知时间来自消息记录，与业务办结时间含义不同。",
    ),
    (
        "u8",
        "U8 财务系统",
        "预算执行情况",
        "账套界定财务数据范围，财年界定预算期间。",
        "预算汇总、月度数据和部门明细来自预算执行表。",
    ),
    (
        "zhyw",
        "综合业务系统",
        "押犯统计和业务待办",
        "在册、在押和不在押是不同统计项。",
        "人员统计口径以综合业务统计项及所属单位为准。",
    ),
    (
        "zhzx",
        "指挥中心",
        "监管态势、数据日报和值班记录",
        "备勤是数据日报的原生字段，班次是日报记录的维度。",
        "日报的单位、日期与班次来自报送记录，汇总与原始行各有覆盖范围。",
    ),
    (
        "menjin",
        "智能门禁",
        "门岗通行统计和通行记录",
        "人次记录通行次数，同一人员可以多次通行。",
        "统计区间、门岗和流向来自门禁统计记录。",
    ),
    (
        "erp",
        "ERP 生产管理",
        "生产任务、产线和产量",
        "分公司、车间与产线属于不同生产组织维度。",
        "生产进度的统计期间和单位来自生产报表。",
    ),
    (
        "tijian",
        "职工体检",
        "体检活动、登记和机构统计",
        "活动批次与体检机构是不同维度。",
        "登记明细与机构统计分别反映活动记录和汇总口径。",
    ),
)


def initial_draft_entries() -> tuple[KnowledgeEntry, ...]:
    """Return validated facts for review without accessing a tenant or changing a version."""
    entries: list[KnowledgeEntry] = []
    for code, title, overview, terms, lineage in _SYSTEMS:
        entries.extend(
            (
                KnowledgeEntry(
                    entry_id=f"{code}.overview",
                    kind="system_catalog",
                    title=title,
                    content=overview,
                ),
                KnowledgeEntry(
                    entry_id=f"{code}.terms",
                    kind="domain_glossary",
                    title=f"{title}术语",
                    content=terms,
                ),
                KnowledgeEntry(
                    entry_id=f"{code}.lineage",
                    kind="source_lineage",
                    title=f"{title}统计口径",
                    content=lineage,
                ),
            )
        )
    return tuple(validate_declarative_entry(entry) for entry in entries)
