"""Production calculations over the ERP work calendar and stock ledger."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Any, TypeVar

from app.ports.desk_erp import (
    ErpDailyProgressItem,
    ErpDailyStatus,
    ErpInvalidQuery,
    ErpLineProductItem,
    ErpLineProgressItem,
    ErpOutputSegment,
    ErpPeriodData,
    ErpScopeMode,
    ErpTargetTier,
    ErpTaskProgressData,
)

Row = dict[str, Any]
T = TypeVar("T")
DAY = timedelta(days=1)
WEEK = 7 * DAY
VALID_STOCK = "cpdeleted = 0 AND rktype IN ('生产入库', '财务调拨', '核算入库')"
AMOUNT = "SUM(rknumber * dzdanjia)"
TIERS: tuple[ErpTargetTier, ...] = ("ensure", "strive", "stretch")


class Sql:
    def __init__(self, cursor: Any) -> None:
        self.cursor = cursor

    def rows(self, query: str, *params: Any) -> list[Row]:
        self.cursor.execute(query, params or None)
        return list(self.cursor.fetchall())

    def one(self, query: str, *params: Any) -> Row | None:
        self.cursor.execute(query, params or None)
        row: Row | None = self.cursor.fetchone()
        return row


def stamp(day: date | None) -> str | None:
    return day.isoformat() if day is not None else None


def number(value: Any) -> float | None:
    return float(value) if value is not None else None


def rounded(value: float | None, digits: int = 2) -> float | None:
    return round(value, digits) if value is not None else None


def ratio(value: float | None, base: float | None) -> float | None:
    return value / base if value is not None and base else None


def change(value: float | None, base: float | None) -> float | None:
    return round((value - base) / base, 4) if value is not None and base else None


def average(values: Sequence[float]) -> float | None:
    return sum(values) / len(values) if values else None


def like(keyword: str) -> str:
    escaped = keyword.replace("!", "!!").replace("\\", "!\\")
    return "%" + escaped.replace("%", "!%").replace("_", "!_") + "%"


def page_items(items: list[T], page: int, size: int) -> list[T]:
    return items[(page - 1) * size : page * size]


@dataclass(frozen=True)
class Span:
    start: date
    end: date

    def includes(self, day: date) -> bool:
        return self.start <= day <= self.end


@dataclass(frozen=True)
class WorkMonth:
    key: date
    span: Span
    planned: float


@dataclass(frozen=True)
class Period:
    day: date
    month: WorkMonth | None
    prev_month: WorkMonth | None
    week: date | None
    current_week: date | None
    latest: date | None

    @property
    def prev_week(self) -> Span | None:
        return Span(self.week - WEEK, self.week - DAY) if self.week is not None else None


@dataclass(frozen=True)
class Targets:
    ensure: float | None = None
    strive: float | None = None
    stretch: float | None = None

    def scaled(self, factor: float | None) -> Targets:
        return Targets(*(
            value * factor if value is not None and factor is not None else None
            for value in (self.ensure, self.strive, self.stretch)
        ))

    def tier(self, amount: float | None) -> ErpTargetTier | None:
        if amount is not None:
            for tier in reversed(TIERS):
                value = getattr(self, tier)
                if value is not None and value > 0 and amount >= value:
                    return tier
        return None

    def known(self) -> bool:
        return any(value is not None for value in (self.ensure, self.strive, self.stretch))


@dataclass(frozen=True)
class Output:
    amount: float = 0.0
    worked: int = 0


class ProductionQueries:
    def __init__(self, sql: Sql, dept: str, today: date) -> None:
        self.sql = sql
        self.dept = dept
        self.today = today

    def _month(self, key: date | None = None, *, on_day: date | None = None) -> WorkMonth | None:
        if key is None:
            row = self.sql.one(
                "SELECT DATE(tyyxyf) AS month_key FROM yxrqshuju "
                "WHERE yxdeleted = 0 AND yxtime = %s ORDER BY yxlsn DESC LIMIT 1",
                on_day if on_day is not None else self.today,
            )
            if row is None:
                return None
            key = row["month_key"]
        row = self.sql.one(
            "SELECT DATE(MIN(yxtime)) AS first_day, DATE(MAX(yxtime)) AS last_day, "
            "SUM(shangbang) AS planned FROM yxrqshuju WHERE yxdeleted = 0 AND tyyxyf = %s",
            key,
        )
        if row is None or row["first_day"] is None or key is None:
            return None
        return WorkMonth(key, Span(row["first_day"], row["last_day"]), float(row["planned"] or 0))

    def period(self, day: date | None = None, effective_month: date | None = None) -> Period:
        if effective_month is not None and effective_month.day != 1:
            raise ErpInvalidQuery("ERP 有效月须传月首日期。")
        month = self._month(effective_month, on_day=day)
        if effective_month is not None and month is None:
            raise ErpInvalidQuery("ERP 日历没有该有效月。")
        if day is None:
            day = min(self.today, month.span.end) if month is not None else self.today
        prev_month = (
            self._month((month.key - DAY).replace(day=1))
            if month is not None and month.key > date.min else None
        )
        anchors = self.sql.one(
            "SELECT DATE(MAX(CASE WHEN yxtime < %s THEN yxtime END)) AS prior_anchor, "
            "DATE(MAX(yxtime)) AS current_anchor FROM yxrqshuju "
            "WHERE yxdeleted = 0 AND xq = '2' AND yxtime <= %s",
            day, day,
        )
        latest_stock = self.sql.one(
            "SELECT ydtime AS latest, DATE(cpyxyf) AS month_key FROM stockin4 "
            "WHERE crdanwei = %s AND rktype = '生产入库' AND cpdeleted = 0 AND ydtime < %s "
            "ORDER BY ydtime DESC, sclckLSN DESC LIMIT 1",
            self.dept, day,
        )
        if effective_month is None and latest_stock is not None and latest_stock["month_key"]:
            stock_month = self._month(latest_stock["month_key"])
            if stock_month is not None:
                month = stock_month
                prev_month = (
                    self._month((month.key - DAY).replace(day=1))
                    if month.key > date.min else None
                )
        latest_day: date | None = (
            latest_stock["latest"] if latest_stock is not None else None
        )
        if latest_day is None:
            latest_row = self.sql.one(
                "SELECT DATE(MAX(yxtime)) AS latest FROM yxrqshuju "
                "WHERE yxdeleted = 0 AND shangbang > 0 AND yxtime < %s",
                day,
            )
            latest_day = latest_row["latest"] if latest_row is not None else None
        return Period(
            day, month, prev_month,
            anchors["prior_anchor"] if anchors is not None else None,
            anchors["current_anchor"] if anchors is not None else None,
            latest_day,
        )

    def _targets(self, month: WorkMonth | None) -> tuple[Targets, str | None]:
        if month is not None:
            row = self.sql.one(
                "SELECT rwzhi, zhengqurw, chaozhengrw, xiangmu FROM cw_renwu "
                "WHERE rwjianqu = %s AND rwyxtime = %s AND rwdeleted = 0 "
                "ORDER BY rwlsn DESC LIMIT 1",
                self.dept, month.key,
            )
            if row is not None:
                return (
                    Targets(
                        number(row["rwzhi"]), number(row["zhengqurw"]), number(row["chaozhengrw"]),
                    ),
                    row["xiangmu"],
                )
        return Targets(), None

    def stock_days(self, period: Period) -> list[Row]:
        starts = [period.day]
        if period.latest is not None:
            starts.append(period.latest)
        if period.prev_week is not None:
            starts.append(period.prev_week.start)
        for month in (period.month, period.prev_month):
            if month is not None:
                starts.append(month.span.start)
        return self.sql.rows(
            f"""
            SELECT ydtime AS day, DATE(cpyxyf) AS month_key, {AMOUNT} AS amount,
                   SUM(CASE WHEN guozhang = 1 THEN rknumber * dzdanjia ELSE 0 END) AS posted_amount,
                   SUM(rktype = '生产入库') AS production
            FROM stockin4
            WHERE crdanwei = %s AND ydtime BETWEEN %s AND %s AND {VALID_STOCK}
            GROUP BY ydtime, cpyxyf
            """,
            self.dept, min(starts), period.day,
        )

    @staticmethod
    def _output(
        rows: list[Row],
        span: Span | None,
        *,
        month: WorkMonth | None = None,
        posted_only: bool = False,
    ) -> Output:
        if span is None:
            return Output()
        selected = [
            row for row in rows
            if span.includes(row["day"]) and (month is None or row["month_key"] == month.key)
        ]
        key = "posted_amount" if posted_only else "amount"
        return Output(
            amount=sum(float(row[key] or 0) for row in selected),
            worked=len({row["day"] for row in selected if row["production"]}),
        )

    def period_data(self, p: Period, rows: list[Row]) -> ErpPeriodData:
        month = p.month
        previous = p.prev_month
        elapsed_planned = None
        if month is not None and p.latest is not None:
            row = self.sql.one(
                "SELECT SUM(shangbang) AS planned FROM yxrqshuju "
                "WHERE yxdeleted = 0 AND tyyxyf = %s AND DATE(yxtime) <= %s",
                month.key, p.latest,
            )
            elapsed_planned = rounded(number(row["planned"])) if row is not None else None
        latest_span = (
            Span(p.week, p.latest) if p.week is not None and p.latest is not None else None
        )
        month_prefix = (
            f"{month.key.month}月-"
            if month is not None and p.day.day in (26, 27)
            else ""
        )
        return ErpPeriodData(
            current_date=p.day.isoformat(),
            dashboard_title=f"{month_prefix}{self.dept}劳动改造实施分析系统",
            latest_work_date=stamp(p.latest),
            effective_month=stamp(month.key) if month else None,
            effective_month_label=f"{month.key.month}月" if month else None,
            month_start_date=stamp(month.span.start) if month else None,
            month_end_date=stamp(month.span.end) if month else None,
            month_planned_workdays=rounded(month.planned) if month else None,
            month_elapsed_planned_workdays=elapsed_planned,
            month_worked_days=self._output(
                rows, Span(month.span.start, p.latest), month=month
            ).worked if month is not None and p.latest is not None else 0,
            prev_month_start_date=stamp(previous.span.start) if previous else None,
            prev_month_end_date=stamp(previous.span.end) if previous else None,
            prev_month_planned_workdays=rounded(previous.planned) if previous else None,
            week_start_date=stamp(p.week),
            week_worked_days=self._output(rows, latest_span).worked,
            current_week_start_date=stamp(p.current_week),
            prev_week_start_date=stamp(p.prev_week.start) if p.prev_week else None,
            prev_week_end_date=stamp(p.prev_week.end) if p.prev_week else None,
            prev_week_worked_days=self._output(rows, p.prev_week).worked,
        )

    def get_period(self, p: Period) -> ErpPeriodData:
        return self.period_data(p, self.stock_days(p))

    def _worked_weight(
        self, rows: list[Row], span: Span | None, month: WorkMonth | None,
    ) -> float | None:
        if span is None or month is None:
            return None
        worked_days = sorted({
            row["day"] for row in rows
            if span.includes(row["day"])
            and row["month_key"] == month.key
            and row["production"]
        })
        if not worked_days:
            return None
        placeholders = ", ".join("%s" for _ in worked_days)
        row = self.sql.one(
            f"SELECT SUM(COALESCE(shangbang, 1.0)) AS weight, "
            f"COUNT(DISTINCT DATE(yxtime)) AS matched "
            f"FROM yxrqshuju "
            f"WHERE yxdeleted = 0 AND tyyxyf = %s AND DATE(yxtime) IN ({placeholders})",
            month.key, *worked_days,
        )
        weight = number(row["weight"]) if row is not None else None
        matched = int(row["matched"] or 0) if row is not None else 0
        missing = max(0, len(worked_days) - matched)
        total = (weight or 0.0) + float(missing)
        return total if total > 0 else float(len(worked_days))

    def _attendance(self, span: Span, *, month: WorkMonth | None = None) -> list[Row]:
        month_filter = " AND rsyxyf = %s" if month is not None else ""
        args = (self.dept, span.start, span.end) + ((month.key,) if month is not None else ())
        return self.sql.rows(
            f"""
            SELECT a.rtime AS day, a.xianname AS line_name,
                   a.jqrnumber, a.scxrs, a.scxpolice, a.rlsn
            FROM cw_jqrenshu a
            JOIN (
                SELECT MAX(rlsn) AS id FROM cw_jqrenshu
                WHERE rjianqu = %s AND rdeleted = 0 AND rtime BETWEEN %s AND %s {month_filter}
                GROUP BY rtime, xianname
            ) picked ON picked.id = a.rlsn
            ORDER BY a.rtime DESC, a.rlsn DESC
            """,
            *args,
        )

    @staticmethod
    def _dept_average(rows: list[Row], span: Span | None) -> float | None:
        by_day: dict[date, float] = {}
        if span is not None:
            for row in rows:
                heads = number(row["jqrnumber"])
                if heads is not None and span.includes(row["day"]):
                    by_day.setdefault(row["day"], heads)
        return average(list(by_day.values()))

    def task_progress(self, p: Period, rows: list[Row] | None = None) -> ErpTaskProgressData:
        if rows is None:
            rows = self.stock_days(p)
        month = p.month
        previous = p.prev_month
        target, project = self._targets(month)
        latest_span = Span(p.latest, p.latest) if p.latest is not None else None
        week_span = Span(p.week, p.latest) if p.week is not None and p.latest is not None else None
        current_week = Span(p.current_week, p.day) if p.current_week is not None else None
        month_span = (
            Span(month.span.start, p.latest) if month is not None and p.latest is not None else None
        )
        prev_month_span = previous.span if previous is not None else None
        daily = self._output(rows, latest_span, posted_only=True)
        week = self._output(rows, week_span)
        realtime_week = self._output(rows, current_week)
        prev_week = self._output(rows, p.prev_week, posted_only=True)
        mtd = self._output(rows, month_span, month=month)
        realtime_month = self._output(
            rows, Span(month.span.start, p.day) if month is not None else None, month=month,
        )
        prev_month = self._output(rows, prev_month_span, month=previous, posted_only=True)
        starts = [
            span.start
            for span in (latest_span, week_span, p.prev_week, month_span, prev_month_span)
            if span is not None
        ]
        attendance = self._attendance(Span(min(starts), p.day)) if starts else []
        daily_heads = self._dept_average(attendance, latest_span)
        week_heads = self._dept_average(attendance, week_span)
        prev_week_heads = self._dept_average(attendance, p.prev_week)
        month_heads = self._dept_average(attendance, month_span)
        prev_month_heads = self._dept_average(attendance, prev_month_span)
        month_per_capita = ratio(mtd.amount, month_heads)
        worked_weight = self._worked_weight(rows, month_span, month)
        est_daily = ratio(month_per_capita, worked_weight)
        est_month = est_daily * month.planned if est_daily is not None and month else None
        prior_per_capita = ratio(prev_month.amount, prev_month_heads)
        week_per_capita = ratio(ratio(week.amount, week_heads), week.worked)
        prior_week_per_capita = ratio(ratio(prev_week.amount, prev_week_heads), prev_week.worked)
        month_min_total = (
            target.ensure * month_heads
            if target.ensure is not None and month_heads is not None
            else None
        )
        month_strive_total = (
            target.strive * month_heads
            if target.strive is not None and month_heads is not None
            else None
        )
        week_task_row = self.sql.one(
            "SELECT zchanzhi FROM cw_jqrenshu "
            "WHERE rjianqu = %s AND rdeleted = 0 AND zchanzhi IS NOT NULL AND zchanzhi > 0 "
            "AND rtime <= %s ORDER BY rtime DESC, rlsn DESC LIMIT 1",
            self.dept, p.day,
        )
        week_task = number(week_task_row["zchanzhi"]) if week_task_row is not None else None
        notice = self.sql.one(
            "SELECT neirong FROM xianshuoming WHERE qtjianqu = %s AND qtime = %s "
            "AND qleibie = '监区显示' AND qdeleted = 0 ORDER BY qtrlsn DESC LIMIT 1",
            self.dept, p.day,
        )
        return ErpTaskProgressData(
            dept=self.dept, project=project, effective_month=stamp(month.key) if month else None,
            latest_work_date=stamp(p.latest), target_ensure=rounded(target.ensure),
            target_strive=rounded(target.strive), target_stretch=rounded(target.stretch),
            month_min_task_total=rounded(month_min_total),
            month_strive_task_total=rounded(month_strive_total),
            week_task=rounded(week_task), weekly_actual=round(realtime_week.amount, 2),
            weekly_progress_rate=rounded(ratio(realtime_week.amount, week_task), 4),
            latest_day_output=round(daily.amount, 2), week_to_latest_output=round(week.amount, 2),
            realtime_week_output=round(realtime_week.amount, 2),
            prev_week_output=round(prev_week.amount, 2),
            month_to_latest_output=round(mtd.amount, 2),
            realtime_month_output=round(realtime_month.amount, 2),
            prev_month_output=round(prev_month.amount, 2),
            latest_day_headcount=rounded(daily_heads), week_avg_headcount=rounded(week_heads),
            prev_week_avg_headcount=rounded(prev_week_heads),
            month_avg_headcount=rounded(month_heads),
            prev_month_avg_headcount=rounded(prev_month_heads),
            est_month_per_capita=rounded(est_month),
            prev_month_per_capita=rounded(prior_per_capita),
            est_month_mom_rate=change(est_month, prior_per_capita),
            week_daily_per_capita=rounded(week_per_capita),
            prev_week_daily_per_capita=rounded(prior_week_per_capita),
            week_daily_wow_rate=change(week_per_capita, prior_week_per_capita),
            latest_day_per_capita=rounded(ratio(daily.amount, daily_heads)),
            month_per_capita=rounded(month_per_capita),
            month_progress_rate=rounded(ratio(mtd.amount, month_strive_total), 4),
            daily_notice=notice["neirong"] if notice is not None else None,
        )

    def resolve_span(
        self, start: date | None, end: date | None, effective_month: date | None = None,
    ) -> tuple[Span, date | None]:
        if effective_month is not None and effective_month.day != 1:
            raise ErpInvalidQuery("ERP 有效月须传月首日期。")
        if effective_month is not None:
            month = self._month(effective_month)
            if month is None:
                raise ErpInvalidQuery("ERP 日历没有该有效月。")
            start = start if start is not None else month.span.start
            end = end if end is not None else month.span.end
        elif start is None and end is None:
            month = self._month()
            if month is not None:
                return Span(month.span.start, self.today), month.key
            return Span(self.today, self.today), None
        start = start if start is not None else end
        end = end if end is not None else start
        if start is None or end is None or start > end:
            raise ErpInvalidQuery("ERP 查询起始日期须早于或等于结束日期。")
        return Span(start, end), effective_month

    def _stock_filter(
        self, span: Span, month: date | None, line: str | None, scope: ErpScopeMode,
    ) -> tuple[str, list[Any]]:
        where = f"crdanwei = %s AND ydtime BETWEEN %s AND %s AND {VALID_STOCK}"
        params: list[Any] = [self.dept, span.start, span.end]
        if month is not None:
            where += " AND cpyxyf = %s"
            params.append(month)
        if line is not None:
            where += " AND shengchxian = %s"
            params.append(line)
        if scope == "posted":
            where += " AND guozhang = 1"
        return where, params

    def output_segment(
        self, label: str, span: Span, month: date | None, line: str | None, scope: ErpScopeMode,
    ) -> tuple[ErpOutputSegment, float]:
        where, params = self._stock_filter(span, month, line, scope)
        row = self.sql.one(
            f"""
            SELECT {AMOUNT} AS amount, COUNT(*) AS records,
                   COUNT(DISTINCT CASE WHEN rktype = '生产入库' THEN ydtime END) AS worked
            FROM stockin4 WHERE {where}
            """,
            *params,
        )
        assert row is not None
        amount = float(row["amount"] or 0)
        return ErpOutputSegment(
            label=label, date_from=span.start.isoformat(), date_to=span.end.isoformat(),
            scope=scope, line_name=line, output_amount=round(amount, 2),
            record_count=row["records"], worked_days=row["worked"],
        ), amount

    def _product_rows(
        self, span: Span, month: date | None, line: str | None, scope: ErpScopeMode,
    ) -> list[Row]:
        where, params = self._stock_filter(span, month, line, scope)
        return self.sql.rows(
            f"""
            SELECT shengchxian AS line_name, rukhjianch AS customer, cpjc AS product,
                   {AMOUNT} AS amount
            FROM stockin4 WHERE {where}
            GROUP BY shengchxian, rukhjianch, cpjc
            ORDER BY amount DESC, line_name, customer, product
            """,
            *params,
        )

    def _filtered_product_rows(
        self, span: Span, month: date | None, line: str | None, scope: ErpScopeMode,
        product: str | None, customer: str | None, page: int, size: int,
    ) -> tuple[list[Row], int]:
        where, params = self._stock_filter(span, month, line, scope)
        for column, term in (("cpjc", product), ("rukhjianch", customer)):
            if term:
                where += f" AND {column} LIKE %s ESCAPE '!'"
                params.append(like(term))
        groups = f"""
            SELECT shengchxian AS line_name, rukhjianch AS customer, cpjc AS product,
                   {AMOUNT} AS amount
            FROM stockin4 WHERE {where} GROUP BY shengchxian, rukhjianch, cpjc
        """
        count = self.sql.one(f"SELECT COUNT(*) AS total FROM ({groups}) grouped", *params)
        assert count is not None
        return self.sql.rows(
            groups + " ORDER BY amount DESC, line_name, customer, product LIMIT %s OFFSET %s",
            *params, size, (page - 1) * size,
        ), count["total"]

    @staticmethod
    def _product_item(row: Row, line_total: float) -> ErpLineProductItem:
        amount = float(row["amount"] or 0)
        return ErpLineProductItem(
            line_name=row["line_name"] or "", customer_short=row["customer"] or "",
            product_short=row["product"] or "", output_amount=round(amount, 2),
            line_total_amount=round(line_total, 2),
            share_ratio=rounded(ratio(amount, line_total), 4),
        )

    def line_products(
        self, span: Span, month: date | None, line: str | None, scope: ErpScopeMode,
        product: str | None, customer: str | None, page: int, size: int,
    ) -> tuple[list[ErpLineProductItem], int, float | None]:
        where, params = self._stock_filter(span, month, line, scope)
        totals = self.sql.rows(
            f"SELECT shengchxian AS line_name, {AMOUNT} AS amount "
            f"FROM stockin4 WHERE {where} GROUP BY shengchxian",
            *params,
        )
        amounts = {row["line_name"]: float(row["amount"] or 0) for row in totals}
        rows, total = self._filtered_product_rows(
            span, month, line, scope, product, customer, page, size,
        )
        return (
            [self._product_item(row, amounts[row["line_name"]]) for row in rows],
            total,
            round(sum(amounts.values()), 2) if line is not None else None,
        )

    def line_progress(self, p: Period, line: str | None) -> list[ErpLineProgressItem]:
        month = p.month
        if month is None:
            return []
        end_day = p.latest if p.latest is not None else min(p.day, month.span.end)
        span = Span(month.span.start, min(end_day, month.span.end))
        attendance = self._attendance(span, month=month)
        posted_rows = self.sql.rows(
            f"""
            SELECT shengchxian AS line_name, {AMOUNT} AS amount
            FROM stockin4
            WHERE crdanwei = %s AND cpyxyf = %s AND ydtime BETWEEN %s AND %s
              AND {VALID_STOCK} AND guozhang = 1
            """ + (" AND shengchxian = %s" if line is not None else "") + " GROUP BY shengchxian",
            *([self.dept, month.key, span.start, span.end] + ([line] if line is not None else [])),
        )
        posted_by_line = {
            row["line_name"]: float(row["amount"] or 0)
            for row in posted_rows
            if row["line_name"]
        }
        stock = self._product_rows(span, month.key, line, "all_valid")
        groups: dict[str, list[Row]] = {}
        for row in stock:
            if row["line_name"]:
                groups.setdefault(row["line_name"], []).append(row)
        headcounts: dict[str, list[float]] = {}
        owners: dict[str, str] = {}
        for row in attendance:
            name = row["line_name"]
            if not name or (line is not None and name != line):
                continue
            values = headcounts.setdefault(name, [])
            if row["scxrs"] is not None:
                values.append(float(row["scxrs"]))
            if row["scxpolice"]:
                owners.setdefault(name, row["scxpolice"])
        targets = self.sql.rows(
            "SELECT yschanxian, qbmb, zqmb, czqmb FROM a_xianmb "
            "WHERE ysjiaqu = %s AND yscjdeleted = 0 ORDER BY yslsn DESC",
            self.dept,
        )
        line_targets: dict[str, Targets] = {}
        for row in targets:
            line_targets.setdefault(
                row["yschanxian"],
                Targets(number(row["qbmb"]), number(row["zqmb"]), number(row["czqmb"])),
            )
        dept_targets, _ = self._targets(month)
        dept_worked_row = self.sql.one(
            f"""
            SELECT SUM(COALESCE(c.shangbang, 1.0)) AS worked_weight,
                   COUNT(DISTINCT s.ydtime) AS worked_days
            FROM (
                SELECT DISTINCT ydtime
                FROM stockin4
                WHERE crdanwei = %s AND cpyxyf = %s AND ydtime BETWEEN %s AND %s
                  AND {VALID_STOCK} AND rktype = '生产入库'
            ) s
            LEFT JOIN yxrqshuju c
              ON c.yxdeleted = 0 AND c.tyyxyf = %s AND DATE(c.yxtime) = s.ydtime
            """,
            self.dept, month.key, span.start, span.end, month.key,
        )
        dept_worked = (
            number(dept_worked_row["worked_weight"])
            or number(dept_worked_row["worked_days"])
            if dept_worked_row is not None
            else None
        )
        result: list[ErpLineProgressItem] = []
        for name in sorted(groups.keys() | headcounts.keys() | posted_by_line.keys()):
            heads = average(headcounts.get(name, []))
            products = groups.get(name, [])
            product_total = sum(float(row["amount"] or 0) for row in products)
            posted_amount = posted_by_line.get(name, 0.0)
            projected = ratio(posted_amount, dept_worked)
            estimate = projected * month.planned if projected is not None else None
            per_capita = ratio(estimate, heads)
            targets_for_line = line_targets.get(name, Targets())
            item = ErpLineProgressItem(
                line_name=name, avg_headcount=rounded(heads), mtd_output=round(posted_amount, 2),
                est_month_output=rounded(estimate), est_month_per_capita=rounded(per_capita),
                owner_name=owners.get(name),
                products=[self._product_item(row, product_total) for row in products],
            )
            if targets_for_line.known():
                item.target_source = "line"
            elif dept_targets.known():
                targets_for_line = dept_targets
                item.target_source = "dept"
            item.target_ensure = rounded(targets_for_line.ensure)
            item.target_strive = rounded(targets_for_line.strive)
            item.target_stretch = rounded(targets_for_line.stretch)
            item.achieved_tier = targets_for_line.tier(per_capita)
            result.append(item)
        return result

    def daily_progress(
        self, span: Span, as_of: date, planned_only: bool, tier: ErpTargetTier, only_unmet: bool,
    ) -> tuple[list[ErpDailyProgressItem], int]:
        rows = self.sql.rows(
            f"""
            SELECT DATE(c.yxtime) AS day, DATE(c.tyyxyf) AS month_key, c.shangbang,
                   plan.planned, stock.entries, stock.amount, attendance.jqrnumber,
                   attendance.owners, task.rwzhi, task.zhengqurw, task.chaozhengrw
            FROM yxrqshuju c
            LEFT JOIN (
                SELECT ydtime, COUNT(*) AS entries, {AMOUNT} AS amount
                FROM stockin4 WHERE crdanwei = %s AND ydtime BETWEEN %s AND %s AND {VALID_STOCK}
                GROUP BY ydtime
            ) stock ON stock.ydtime = DATE(c.yxtime)
            LEFT JOIN (
                SELECT
                    d.rtime,
                    AVG(d.jqrnumber) AS jqrnumber,
                    GROUP_CONCAT(DISTINCT d.owner_pair SEPARATOR ', ') AS owners
                FROM (
                    SELECT
                        rtime,
                        jqrnumber,
                        CONCAT(
                            COALESCE(zblingdao, ''), '--', COALESCE(jianquzhang, '')
                        ) AS owner_pair
                    FROM cw_jqrenshu
                    WHERE rjianqu = %s AND rdeleted = 0 AND rtime BETWEEN %s AND %s
                    GROUP BY rtime, jqrnumber, zblingdao, jianquzhang
                ) d
                GROUP BY d.rtime
            ) attendance ON attendance.rtime = DATE(c.yxtime)
            LEFT JOIN (
                SELECT tyyxyf, SUM(shangbang) AS planned FROM yxrqshuju
                WHERE yxdeleted = 0 GROUP BY tyyxyf
            ) plan ON plan.tyyxyf = c.tyyxyf
            LEFT JOIN cw_renwu task ON task.rwlsn = (
                SELECT rwlsn FROM cw_renwu
                WHERE rwjianqu = %s AND rwyxtime = c.tyyxyf AND rwdeleted = 0
                ORDER BY rwlsn DESC LIMIT 1
            )
            WHERE c.yxdeleted = 0 AND c.yxtime BETWEEN %s AND %s
            ORDER BY c.yxtime DESC
            """,
            self.dept, span.start, span.end, self.dept, span.start, span.end,
            self.dept, span.start, span.end,
        )
        items: list[ErpDailyProgressItem] = []
        undetermined = 0
        for row in rows:
            day: date = row["day"]
            weight = float(row["shangbang"] or 0)
            if planned_only and not weight:
                continue
            amount, entries = float(row["amount"] or 0), int(row["entries"] or 0)
            heads = number(row["jqrnumber"])
            scale_factor = (
                ratio(weight * heads, number(row["planned"]))
                if heads is not None and heads > 0
                else None
            )
            targets = Targets(
                number(row["rwzhi"]), number(row["zhengqurw"]), number(row["chaozhengrw"]),
            ).scaled(scale_factor)
            status = daily_status(day, as_of, weight, entries, heads, targets, amount)
            if status == "undetermined":
                undetermined += 1
            if only_unmet:
                threshold = getattr(targets, tier)
                if status != "zero_output" and (
                    status in {"rest_day", "in_progress", "undetermined"}
                    or threshold is None or amount >= threshold
                ):
                    continue
            owners_raw = (row["owners"] or "").strip()
            owners_clean = owners_raw if owners_raw and owners_raw != "--" else None
            items.append(ErpDailyProgressItem(
                work_date=day.isoformat(), date_label=f"{day.month}月{day.day}日",
                effective_month=stamp(row["month_key"]), planned_weight=weight,
                is_planned_workday=weight > 0, in_count=entries, avg_headcount=rounded(heads),
                actual_output=round(amount, 2), daily_min_target=rounded(targets.ensure),
                daily_strive_target=rounded(targets.strive),
                daily_stretch_target=rounded(targets.stretch),
                strive_rate=rounded(ratio(amount, targets.strive), 4), status=status,
                owners=owners_clean,
            ))
        return items, undetermined


def daily_status(
    day: date, as_of: date, weight: float, entries: int, heads: float | None,
    targets: Targets, amount: float,
) -> ErpDailyStatus:
    if weight <= 0:
        return "rest_day"
    if day >= as_of:
        return "in_progress"
    if entries == 0:
        return "zero_output"
    if not heads or targets.ensure is None:
        return "undetermined"
    achieved = targets.tier(amount)
    if achieved == "stretch":
        return "met_stretch"
    if achieved == "strive":
        return "met_strive"
    return "met_ensure" if achieved == "ensure" else "below_ensure"
