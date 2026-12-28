"""Read-only audience definitions, independent of dispatch authorization."""

from app.semantics.org.contracts import OrgKnowledgeRules

DEFAULT_ORG_KNOWLEDGE_RULES = OrgKnowledgeRules(
    principal_titles=frozenset({"科长", "主任", "监区长", "教导员", "大队长", "院长"}),
    deputy_titles=frozenset({"副科长", "副主任", "副监区长", "副教导员", "副大队长", "副院长"}),
    principal_anchor_ids=frozenset({"75", "380", "1405", "1701", "1999"}),
    prison_area_department_ids=frozenset({
        "572", "575", "580", "585", "588", "589", "590", "591", "592", "593",
        "594", "595", "596", "597", "598", "599", "600", "601", "602", "603",
        "604", "605", "606", "607", "608", "619", "622", "1419", "1420", "1923",
    }),
)
