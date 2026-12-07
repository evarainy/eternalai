export function formatShortDate(raw: string | null | undefined): string {
  if (!raw) return '';
  const trimmed = raw.trim();
  const match = /^(\d{4})-(\d{2})-(\d{2})/.exec(trimmed);
  if (match) {
    const now = new Date();
    const y = Number(match[1]);
    const m = Number(match[2]);
    const d = Number(match[3]);
    if (y === now.getFullYear() && m === now.getMonth() + 1 && d === now.getDate()) return '今天';
    const yesterday = new Date(now.getFullYear(), now.getMonth(), now.getDate() - 1);
    if (y === yesterday.getFullYear() && m === yesterday.getMonth() + 1 && d === yesterday.getDate()) return '昨天';
    return `${match[2]}-${match[3]}`;
  }
  return trimmed.slice(0, 10);
}

export function formatTimestampShort(ms: number | null): string {
  if (ms === null || !Number.isFinite(ms)) return '';
  const date = new Date(ms);
  const now = new Date();
  if (
    date.getFullYear() === now.getFullYear()
    && date.getMonth() === now.getMonth()
    && date.getDate() === now.getDate()
  ) {
    return `${String(date.getHours()).padStart(2, '0')}:${String(date.getMinutes()).padStart(2, '0')}`;
  }
  return `${String(date.getMonth() + 1).padStart(2, '0')}-${String(date.getDate()).padStart(2, '0')}`;
}
