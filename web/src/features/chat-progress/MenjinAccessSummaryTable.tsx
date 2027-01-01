import { useEffect, useMemo, useRef, useState } from 'react';
import type { SourceBranchView } from '../../contracts/multiSourceResult';
import { isRecord } from '../../contracts/runtimeProjection';
import { parseShanghaiTimestampMs } from '../../shared/lib/shanghaiTime';
import styles from './MenjinAccessSummaryTable.module.css';

const TABLE_HEADERS = [
  '姓名',
  '人员类别',
  '单位',
  '进门时间',
  '进门岗',
  '出门时间',
  '出门岗',
  '在监状态',
  '停留时长',
] as const;

const SHANGHAI_TS_FORMATTER = new Intl.DateTimeFormat('zh-CN', {
  timeZone: 'Asia/Shanghai',
  year: 'numeric',
  month: '2-digit',
  day: '2-digit',
  hour: '2-digit',
  minute: '2-digit',
  hour12: false,
});

const ERROR_LABELS: Record<string, string> = {
  adapter_timeout: '查询超时',
  timeout: '查询超时',
  upstream_permission_denied: '无权限',
  permission_denied: '无权限',
  adapter_error: '接口异常',
  upstream_error: '接口异常',
  adapter_payload_invalid: '返回格式异常',
  protocol_error: '返回格式异常',
  source_not_configured: '未配置',
  not_configured: '未配置',
  failed: '查询失败',
  blocked: '需处理',
  cancelled: '已取消',
  not_run: '未执行',
};

interface PersonSummary {
  readonly name: string;
  readonly status: string;
  readonly returnedCount: number;
  readonly hasMore: boolean;
  readonly errorCode: string | null;
}

interface AccessRow {
  readonly key: string;
  readonly name: string;
  readonly typeLabel: string;
  readonly orgName: string;
  readonly inTime: string;
  readonly inGate: string;
  readonly outTime: string;
  readonly outGate: string;
  readonly staying: boolean | null;
  readonly stayingText: string;
  readonly durationText: string;
  readonly sortMs: number;
  readonly order: number;
}

function cleanText(value: unknown): string | null {
  if (typeof value !== 'string') return null;
  const trimmed = value.trim();
  return trimmed.length > 0 ? trimmed : null;
}

function formatDuration(value: unknown): string {
  if (typeof value !== 'number' || !Number.isFinite(value) || value < 0) return '—';
  const total = Math.round(value);
  if (total >= 60) {
    const hours = Math.floor(total / 60);
    const mins = total % 60;
    return mins > 0 ? `${hours}小时${mins}分` : `${hours}小时`;
  }
  return `${total}分钟`;
}

function formatTimestamp(raw: string | null): string {
  if (raw === null) return '—';
  const ms = parseShanghaiTimestampMs(raw);
  if (Number.isFinite(ms)) {
    return SHANGHAI_TS_FORMATTER.format(ms).replace(/\//g, '-');
  }
  return raw;
}

function timestampMs(raw: string | null): number {
  if (raw === null) return 0;
  const ms = parseShanghaiTimestampMs(raw);
  return Number.isFinite(ms) ? ms : 0;
}

function errorLabel(status: string, errorCode: string | null): string {
  if (errorCode && ERROR_LABELS[errorCode]) return ERROR_LABELS[errorCode]!;
  if (ERROR_LABELS[status]) return ERROR_LABELS[status]!;
  return errorCode || status;
}

function neutralizeFormulaPrefix(value: string): string {
  return /^[=+\-@\t\r]/.test(value) ? `'${value}` : value;
}

function sanitizeTsvCell(value: string): string {
  return neutralizeFormulaPrefix(value).replace(/[\t\r\n]+/g, ' ');
}

function sanitizeCsvCell(value: string): string {
  const neutralized = neutralizeFormulaPrefix(value);
  if (/[",\r\n]/.test(neutralized)) {
    return `"${neutralized.replace(/"/g, '""')}"`;
  }
  return neutralized;
}

function rowToCells(row: AccessRow): readonly string[] {
  return [
    row.name,
    row.typeLabel,
    row.orgName,
    row.inTime,
    row.inGate,
    row.outTime,
    row.outGate,
    row.stayingText,
    row.durationText,
  ];
}

function extractSummaryData(branches: readonly SourceBranchView[]): {
  people: readonly PersonSummary[];
  rows: readonly AccessRow[];
} {
  const personMap = new Map<string, PersonSummary>();
  const rows: AccessRow[] = [];
  let seq = 0;

  const upsertPerson = (entry: PersonSummary) => {
    const existing = personMap.get(entry.name);
    if (existing === undefined) {
      personMap.set(entry.name, entry);
      return;
    }
    const mergedOk = existing.status === 'ok' || entry.status === 'ok';
    personMap.set(entry.name, {
      name: entry.name,
      status: mergedOk ? 'ok' : entry.status,
      returnedCount: existing.returnedCount + entry.returnedCount,
      hasMore: existing.hasMore || entry.hasMore,
      errorCode: mergedOk ? null : (entry.errorCode ?? existing.errorCode),
    });
  };

  for (const branch of branches) {
    const data = branch.data;
    const rawItems = Array.isArray(data?.items) ? data.items.filter(isRecord) : [];

    if (Array.isArray(data?.person_summaries)) {
      for (const rawSummary of data.person_summaries) {
        if (!isRecord(rawSummary)) continue;
        const name = cleanText(rawSummary.name);
        if (name === null) continue;
        const status = cleanText(rawSummary.status) ?? 'upstream_error';
        const returnedCount =
          typeof rawSummary.returned_count === 'number' && Number.isFinite(rawSummary.returned_count)
            ? rawSummary.returned_count
            : 0;
        upsertPerson({
          name,
          status,
          returnedCount,
          hasMore: rawSummary.has_more === true,
          errorCode: cleanText(rawSummary.error_code),
        });
      }
    } else {
      const branchOk = branch.status === 'completed' || branch.status === 'stale';
      const rawQueryNames = Array.isArray(data?.query_names)
        ? data.query_names
        : Array.isArray(branch.scope.query_names)
          ? branch.scope.query_names
          : [];
      const queryNames = rawQueryNames
        .map(cleanText)
        .filter((v): v is string => v !== null);
      const singleName = cleanText(branch.scope.query_name);
      const fallbackNames =
        queryNames.length > 0
          ? queryNames
          : singleName !== null
            ? [singleName]
            : Array.from(
                new Set(
                  rawItems
                    .map((item) => cleanText(item.name))
                    .filter((v): v is string => v !== null),
                ),
              );
      const effectiveNames = fallbackNames.length > 0 ? fallbackNames : [branch.target];
      for (const personName of effectiveNames) {
        const matchedCount =
          effectiveNames.length === 1
            ? rawItems.length
            : rawItems.filter((item) => cleanText(item.name) === personName).length;
        upsertPerson({
          name: personName,
          status: branchOk ? 'ok' : branch.status,
          returnedCount: branchOk ? matchedCount : 0,
          hasMore: branchOk && branch.coverage?.hasMore === true,
          errorCode: branchOk ? null : branch.errorCode,
        });
      }
    }

    for (const item of rawItems) {
      const inRaw = cleanText(item.in_time);
      const outRaw = cleanText(item.out_time);
      const staying = typeof item.staying === 'boolean' ? item.staying : null;
      const name = cleanText(item.name) ?? '—';
      const currentOrder = seq;
      seq += 1;
      rows.push({
        key: `${branch.id}-${currentOrder}`,
        name,
        typeLabel: cleanText(item.type_label) ?? '—',
        orgName: cleanText(item.org_name) ?? '—',
        inTime: formatTimestamp(inRaw),
        inGate: cleanText(item.in_gate) ?? '—',
        outTime: formatTimestamp(outRaw),
        outGate: cleanText(item.out_gate) ?? '—',
        staying,
        stayingText: staying === true ? '在监未出' : staying === false ? '已出' : '—',
        durationText: formatDuration(item.duration_minutes),
        sortMs: Math.max(timestampMs(inRaw), timestampMs(outRaw)),
        order: currentOrder,
      });
    }
  }

  rows.sort((a, b) => b.sortMs - a.sortMs || a.order - b.order);
  return {
    people: Array.from(personMap.values()),
    rows,
  };
}

function filterAccessRows(
  rows: readonly AccessRow[],
  searchText: string,
  selectedPerson: string,
  stayingOnly: boolean,
): readonly AccessRow[] {
  const needle = searchText.trim().toLowerCase();
  return rows.filter((row) => {
    if (selectedPerson && row.name !== selectedPerson) return false;
    if (stayingOnly && row.staying !== true) return false;
    if (needle) {
      const hay = `${row.name} ${row.typeLabel} ${row.orgName} ${row.inGate} ${row.outGate}`.toLowerCase();
      if (!hay.includes(needle)) return false;
    }
    return true;
  });
}

export function MenjinAccessSummaryTable({
  branches,
  exportableBranches,
  readOnly = false,
}: {
  branches: readonly SourceBranchView[];
  exportableBranches?: readonly SourceBranchView[];
  readOnly?: boolean;
}) {
  const [searchText, setSearchText] = useState('');
  const [selectedPerson, setSelectedPerson] = useState('');
  const [stayingOnly, setStayingOnly] = useState(false);
  const [copyFeedback, setCopyFeedback] = useState<{ tone: 'ok' | 'err'; text: string } | null>(null);
  const copyTimerRef = useRef<number | null>(null);

  useEffect(() => () => {
    if (copyTimerRef.current !== null) window.clearTimeout(copyTimerRef.current);
  }, []);

  const { people, rows } = useMemo(() => extractSummaryData(branches), [branches]);
  const normalExportBranches = useMemo(
    () =>
      (exportableBranches ?? []).filter(
        (branch) => branch.retention === 'normal' && branch.status === 'completed' && branch.errorCode === null,
      ),
    [exportableBranches],
  );
  const { rows: exportableRows } = useMemo(
    () => extractSummaryData(normalExportBranches),
    [normalExportBranches],
  );

  const filteredRows = useMemo(
    () => filterAccessRows(rows, searchText, selectedPerson, stayingOnly),
    [rows, searchText, selectedPerson, stayingOnly],
  );
  const filteredExportRows = useMemo(
    () => filterAccessRows(exportableRows, searchText, selectedPerson, stayingOnly),
    [exportableRows, searchText, selectedPerson, stayingOnly],
  );
  const canExportNormalRows = normalExportBranches.length > 0 && exportableRows.length > 0;

  const successCount = people.filter((p) => p.status === 'ok' && p.returnedCount > 0).length;
  const emptyCount = people.filter((p) => p.status === 'ok' && p.returnedCount === 0).length;
  const errorPeople = people.filter((p) => p.status !== 'ok');
  const hasMorePeople = people.filter((p) => p.hasMore);
  const useDropdown = people.length > 10;

  const setFeedback = (tone: 'ok' | 'err', text: string) => {
    setCopyFeedback({ tone, text });
    if (copyTimerRef.current !== null) window.clearTimeout(copyTimerRef.current);
    copyTimerRef.current = window.setTimeout(() => {
      setCopyFeedback(null);
      copyTimerRef.current = null;
    }, 2200);
  };

  const handleCopyTsv = async () => {
    if (!canExportNormalRows || filteredExportRows.length === 0) return;
    const lines = [
      TABLE_HEADERS.join('\t'),
      ...filteredExportRows.map((row) => rowToCells(row).map(sanitizeTsvCell).join('\t')),
    ];
    try {
      if (typeof navigator === 'undefined' || !navigator.clipboard?.writeText) {
        throw new Error('clipboard_unavailable');
      }
      await navigator.clipboard.writeText(lines.join('\n'));
      setFeedback('ok', '已复制表格');
    } catch {
      setFeedback('err', '复制失败');
    }
  };

  const handleExportCsv = () => {
    if (!canExportNormalRows || filteredExportRows.length === 0) return;
    const lines = [
      TABLE_HEADERS.map(sanitizeCsvCell).join(','),
      ...filteredExportRows.map((row) => rowToCells(row).map(sanitizeCsvCell).join(',')),
    ];
    const blob = new Blob([`\uFEFF${lines.join('\r\n')}`], {
      type: 'text/csv;charset=utf-8;',
    });
    const url = URL.createObjectURL(blob);
    const link = document.createElement('a');
    link.href = url;
    link.download = 'menjin-access-summary.csv';
    document.body.appendChild(link);
    link.click();
    link.remove();
    window.setTimeout(() => URL.revokeObjectURL(url), 1000);
  };

  const selectedPersonMeta = selectedPerson
    ? people.find((p) => p.name === selectedPerson) ?? null
    : null;

  return (
    <section
      aria-label="智能门禁跨人进出汇总表"
      className={styles.panel}
    >
      <header className={styles.head}>
        <span className={styles.sourceTag}>智能门禁</span>
        <h4 className={styles.title}>{people.length > 1 ? '跨人进出汇总表' : '人员进出汇总表'}</h4>
        {branches.some((branch) => branch.retention === 'temporary') ? (
          <span className={styles.tempBadge}>仅当前展示（不落历史/重登副本）</span>
        ) : null}
      </header>

      <div className={styles.statsBar}>
        <span>
          共查 <b>{people.length}</b> 人
        </span>
        <span>
          成功 <b>{successCount}</b>
        </span>
        <span>
          无记录 <b>{emptyCount}</b>
        </span>
        <span className={errorPeople.length > 0 ? styles.statWarn : undefined}>
          异常 <b>{errorPeople.length}</b>
        </span>
        <span>
          记录共 <b>{rows.length}</b> 条
          {filteredRows.length !== rows.length ? `（当前筛选 ${filteredRows.length} 条）` : ''}
        </span>
      </div>

      {hasMorePeople.length > 0 ? (
        <p className={styles.alertBox}>
          以下人员记录超过单页上限，当前仅汇总已返回页：
          {hasMorePeople.map((p) => p.name).join('、')}
          {readOnly ? '。' : '（可展开下方原始分支翻页）。'}
        </p>
      ) : null}

      {errorPeople.length > 0 ? (
        <p className={styles.errorBox}>
          以下人员查询未成功：
          {errorPeople
            .map((p) => `${p.name}（${errorLabel(p.status, p.errorCode)}）`)
            .join('、')}
          。
        </p>
      ) : null}

      <div className={styles.toolbar}>
        <input
          aria-label="按姓名、单位或门岗筛选"
          className={styles.searchInput}
          onChange={(event) => setSearchText(event.target.value)}
          placeholder="按姓名 / 单位 / 门岗筛选…"
          type="search"
          value={searchText}
        />

        {useDropdown ? (
          <select
            aria-label="按人员筛选"
            className={styles.personSelect}
            onChange={(event) => setSelectedPerson(event.target.value)}
            value={selectedPerson}
          >
            <option value="">全部人员（{people.length} 人）</option>
            {people.map((person) => (
              <option key={person.name} value={person.name}>
                {person.name}
                {person.status !== 'ok'
                  ? `（${errorLabel(person.status, person.errorCode)}）`
                  : `（${person.returnedCount} 条${person.hasMore ? '+' : ''}）`}
              </option>
            ))}
          </select>
        ) : null}

        <button
          aria-pressed={stayingOnly}
          className={styles.filterToggle}
          data-on={stayingOnly ? 'true' : 'false'}
          onClick={() => setStayingOnly((prev) => !prev)}
          type="button"
        >
          仅看当前在监
        </button>

        {canExportNormalRows ? (
          <div className={styles.toolbarActions}>
            {copyFeedback !== null ? (
              <span
                className={copyFeedback.tone === 'err'
                  ? `${styles.copyNote} ${styles.copyNoteErr}`
                  : styles.copyNote}
                role="status"
              >
                {copyFeedback.text}
              </span>
            ) : null}
            <button
              className="wb-btn wb-btn-sm"
              disabled={filteredExportRows.length === 0}
              onClick={() => { void handleCopyTsv(); }}
              type="button"
            >
              复制表格
            </button>
            <button
              className="wb-btn wb-btn-sm"
              disabled={filteredExportRows.length === 0}
              onClick={handleExportCsv}
              type="button"
            >
              导出 CSV
            </button>
          </div>
        ) : null}
      </div>

      {!useDropdown && people.length > 0 ? (
        <div aria-label="按人员快速筛选" className={styles.capsules} role="group">
          <button
            aria-pressed={selectedPerson === ''}
            className={styles.capsule}
            data-on={selectedPerson === '' ? 'true' : 'false'}
            onClick={() => setSelectedPerson('')}
            type="button"
          >
            全部
            <span className={styles.capsuleCount}>{rows.length}</span>
          </button>
          {people.map((person) => (
            <button
              aria-pressed={selectedPerson === person.name}
              className={styles.capsule}
              data-on={selectedPerson === person.name ? 'true' : 'false'}
              data-state={person.status !== 'ok' ? 'error' : undefined}
              key={person.name}
              onClick={() => setSelectedPerson((curr) => (curr === person.name ? '' : person.name))}
              type="button"
            >
              {person.name}
              <span className={styles.capsuleCount}>
                {person.status !== 'ok'
                  ? '异常'
                  : `${person.returnedCount}${person.hasMore ? '+' : ''}`}
              </span>
            </button>
          ))}
        </div>
      ) : null}

      <div className={styles.tableWrap}>
        <table className={styles.table}>
          <thead>
            <tr>
              {TABLE_HEADERS.map((header) => (
                <th key={header}>{header}</th>
              ))}
            </tr>
          </thead>
          <tbody>
            {filteredRows.length === 0 ? (
              <tr>
                <td className={styles.emptyRow} colSpan={TABLE_HEADERS.length}>
                  {selectedPersonMeta !== null && selectedPersonMeta.status !== 'ok'
                    ? `「${selectedPersonMeta.name}」查询失败（${errorLabel(selectedPersonMeta.status, selectedPersonMeta.errorCode)}）。`
                    : selectedPersonMeta !== null && selectedPersonMeta.returnedCount === 0
                      ? `「${selectedPersonMeta.name}」在当前范围内暂无进出记录。`
                      : '当前筛选条件下无匹配进出记录。'}
                </td>
              </tr>
            ) : (
              filteredRows.map((row) => (
                <tr key={row.key}>
                  <td className={styles.nameCell}>{row.name}</td>
                  <td>{row.typeLabel}</td>
                  <td>{row.orgName}</td>
                  <td>{row.inTime}</td>
                  <td>{row.inGate}</td>
                  <td>{row.outTime}</td>
                  <td>{row.outGate}</td>
                  <td>
                    {row.staying === true ? (
                      <span className={styles.stayTag}>{row.stayingText}</span>
                    ) : row.staying === false ? (
                      <span className={styles.outTag}>{row.stayingText}</span>
                    ) : (
                      '—'
                    )}
                  </td>
                  <td>{row.durationText}</td>
                </tr>
              ))
            )}
          </tbody>
        </table>
      </div>
    </section>
  );
}
