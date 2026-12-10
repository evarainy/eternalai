"""ERP roster, duty, and stage-target reads."""

from __future__ import annotations

import re
from datetime import date, timedelta
from typing import Any

from app.infra.adapters.erp.production import DAY, VALID_STOCK, Sql, like, page_items, stamp
from app.ports.desk_erp import (
    ERP_AVATAR_PATTERN,
    ErpDutyMode,
    ErpLeaderItem,
    ErpLineProgressItem,
    ErpMeasureItem,
    ErpStaffCountsResult,
    ErpStageTargetItem,
)


def avatar_filename(value: str | None) -> str | None:
    if not value:
        return None
    filename = value.replace("\\", "/").rsplit("/", 1)[-1]
    if filename in {".", ".."} or re.fullmatch(ERP_AVATAR_PATTERN, filename) is None:
        return None
    return filename


class PeopleQueries:
    def __init__(self, sql: Sql, dept: str) -> None:
        self.sql = sql
        self.dept = dept

    def line_avatars(self, lines: list[ErpLineProgressItem]) -> None:
        owners = sorted({item.owner_name for item in lines if item.owner_name})
        if not owners:
            return
        placeholders = ", ".join("%s" for _ in owners)
        avatars: dict[str, str | None] = {}
        for row in self.sql.rows(
            "SELECT wjmingch, wjlujing FROM apic WHERE tjbumen = %s AND deleted = 0 "
            f"AND wjmingch IN ({placeholders}) ORDER BY swlsn DESC",
            self.dept, *owners,
        ):
            avatars.setdefault(row["wjmingch"], avatar_filename(row["wjlujing"]))
        for item in lines:
            if item.owner_name is not None:
                item.owner_avatar_file = avatars.get(item.owner_name)

    def duty(
        self, day: date, mode: ErpDutyMode,
    ) -> tuple[ErpLeaderItem | None, ErpLeaderItem | None]:
        prior = day - DAY if mode == "yesterday_fallback" and day > date.min else day
        roster = self.sql.rows(
            "SELECT rtime, jianquzhang, zblingdao FROM cw_jqrenshu "
            "WHERE rjianqu = %s AND rdeleted = 0 AND rtime IN (%s, %s) "
            "ORDER BY rtime DESC, rlsn DESC",
            self.dept, day, prior,
        )
        leaders: list[ErpLeaderItem | None] = []
        for column, role in (("zblingdao", "值班领导"), ("jianquzhang", "分管劳务")):
            roster_row = next((row for row in roster if row[column]), None)
            if roster_row is None:
                leaders.append(None)
                continue
            name = roster_row[column]
            archive = self.sql.one(
                "SELECT quanxian, wjlujing FROM apic "
                "WHERE tjbumen = %s AND wjmingch = %s AND deleted = 0 "
                "ORDER BY swlsn DESC LIMIT 1",
                self.dept, name,
            )
            leaders.append(ErpLeaderItem(
                name=name,
                source_date=stamp(roster_row["rtime"]),
                role=(archive["quanxian"] or role) if archive is not None else role,
                avatar_file=avatar_filename(archive["wjlujing"]) if archive is not None else None,
            ))
        return leaders[0], leaders[1]

    def staff_counts(self, synced: str) -> ErpStaffCountsResult:
        row = self.sql.one(
            "SELECT yufen, zaiya, chgong, zhuyuan, yanguan, yzhishou, fugang, xinfan "
            "FROM a_ryfb WHERE fbfgs = %s AND rydeleted = 0 "
            "ORDER BY yufen DESC, fblsn DESC LIMIT 1",
            self.dept,
        )
        result = ErpStaffCountsResult(status="ok", dept=self.dept, synced_at=synced)
        if row is not None:
            result.snapshot_date = stamp(row["yufen"])
            result.registered = row["zaiya"]
            result.working = row["chgong"]
            result.hospitalized = row["zhuyuan"]
            result.outside = row["yanguan"]
            result.on_duty = row["yzhishou"]
            result.auxiliary = row["fugang"]
            result.new_staff = row["xinfan"]
        return result

    def customer_initials(self, as_of: date) -> str:
        rows = self.sql.rows(
            f"""
            SELECT LEFT(rukhjianch, 1) AS initial
            FROM stockin4 WHERE crdanwei = %s AND ydtime BETWEEN %s AND %s
                AND rukhjianch <> '' AND {VALID_STOCK}
            GROUP BY LEFT(rukhjianch, 1) ORDER BY initial
            """,
            self.dept, date.fromordinal(max(1, as_of.toordinal() - 6)), as_of,
        )
        return "、".join(row["initial"] for row in rows)

    def stages(
        self,
        *,
        keyword: str | None,
        date_from: date | None,
        date_to: date | None,
        target_id: int | None,
        measure_days: int,
        page: int,
        page_size: int,
        as_of: date,
    ) -> tuple[list[ErpStageTargetItem], int]:
        conditions = ["yyxiangmu = %s", "yydeleted = 0"]
        params: list[Any] = [self.dept]
        for clause, value in (
            ("DATE(yycjtime) >= %s", date_from),
            ("DATE(yycjtime) <= %s", date_to),
            ("yylsn = %s", target_id),
        ):
            if value is not None:
                conditions.append(clause)
                params.append(value)
        fields = {
            "yyname": "name", "yyfenxi": "problem_desc",
            "yfcuoshi": "improvement_plan", "jdmb": "stage_goal",
        }
        match_sql = ""
        match_args: tuple[str, ...] = ()
        measure_matches: set[int] = set()
        if keyword:
            term = like(keyword)
            match_sql = "".join(
                f", {field} LIKE %s ESCAPE '!' AS match_{field}" for field in fields
            )
            match_args = (term,) * len(fields)
            measure_matches = {
                row["target_id"] for row in self.sql.rows(
                    """
                    SELECT DISTINCT t.yylsn AS target_id FROM a_cuoshi m
                    JOIN aguatu t ON m.alsn = CAST(t.yylsn AS CHAR)
                    WHERE m.fgs = %s AND m.scdeleted = 0
                        AND t.yyxiangmu = %s AND t.yydeleted = 0
                        AND m.cuoshi LIKE %s ESCAPE '!'
                    """,
                    self.dept, self.dept, term,
                )
            }
        rows = self.sql.rows(
            f"""
            SELECT yylsn AS id, jdmb, yyfenxi, yfcuoshi, DATE(kstime) AS start_day,
                   DATE(yycjtime) AS created_day, DATE(yygxtime) AS updated_day {match_sql}
            FROM aguatu WHERE {" AND ".join(conditions)}
            ORDER BY yygxtime DESC, yycjtime DESC, yylsn DESC
            """,
            *match_args, *params,
        )
        matches = []
        for row in rows:
            matched_fields = [label for field, label in fields.items() if row.get(f"match_{field}")]
            if row["id"] in measure_matches:
                matched_fields.append("measure")
            if not keyword or matched_fields:
                matches.append(ErpStageTargetItem(
                    id=row["id"], stage_goal=row["jdmb"], problem_desc=row["yyfenxi"],
                    improvement_plan=row["yfcuoshi"], start_time=stamp(row["start_day"]),
                    created_at=stamp(row["created_day"]),
                    last_update_time=stamp(row["updated_day"]),
                    matched_fields=matched_fields,
                ))
        items = page_items(matches, page, page_size)
        by_id = {item.id: item for item in items}
        if by_id and measure_days:
            placeholders = ", ".join("%s" for _ in by_id)
            since = as_of - timedelta(days=min(measure_days - 1, as_of.toordinal() - 1))
            measures = self.sql.rows(
                f"""
                SELECT lsn, alsn, DATE(tjshijian) AS submitted, cuoshi
                FROM a_cuoshi
                WHERE scdeleted = 0 AND fgs = %s AND alsn IN ({placeholders})
                    AND tjshijian >= %s AND DATE(tjshijian) <= %s
                ORDER BY tjshijian DESC, lsn DESC
                """,
                self.dept, *(str(key) for key in by_id), since, as_of,
            )
            for row in measures:
                target = by_id[int(row["alsn"])]
                target.recent_measures.append(ErpMeasureItem(
                    measure_id=row["lsn"], target_id=target.id,
                    submitted_at=row["submitted"].isoformat(), content=row["cuoshi"] or "",
                ))
        return items, len(matches)
