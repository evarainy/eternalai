"""Public fallback facts. Creating or publishing a tenant draft is an admin action."""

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
        "预算汇总、月度数据和部门明细受验证状态与快照时点限制，历史快照不代表实时状态。",
    ),
    (
        "zhyw",
        "综合业务系统",
        "押犯统计和业务待办",
        "在册、在押、寄押、本月待释与本月已释为不同指标。",
        "本人授权范围的当前实时快照，无历史日期和分监区统计维度。",
    ),
    (
        "zhzx",
        "指挥中心",
        "全监及各监区历史单日监管态势、多日走势、数据日报和值班记录",
        "备勤是数据日报的原生字段，班次是日报记录的维度。",
        "日报的单位、日期与班次来自报送记录，汇总与原始行各有覆盖范围。",
    ),
    (
        "menjin",
        "智能门禁",
        "门岗通行统计和通行记录",
        "人次记录通行次数，同一人员可以多次通行。",
        "通行统计仅限今日或本月，当前在内人数、期间人次和个人记录口径不同。",
    ),
    (
        "erp",
        "ERP 生产管理",
        "生产任务、产线和产量",
        "分公司、车间与产线属于不同生产组织维度。",
        "分公司可有多家，完整范围以 erp.list_depts 可见目录为准。省略部门仅代表默认一家。"
        "生产有效月可能不同于自然月。",
    ),
    (
        "tijian",
        "职工体检",
        "体检活动、登记和机构统计",
        "活动年度与发布状态各自独立，报名人数、名额与实际参检人数含义不同。",
        "部门报名占比以同一活动总报名人数为分母。",
    ),
    (
        "work",
        "工作事项",
        "本人待办、交办、周期计划与近期办结事项",
        "事项到期日、办结日与办理类型为独立维度。",
        "本人工作事项与 OA 流程待办分属不同清单。",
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
