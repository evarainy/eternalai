const NAIVE_ISO_PATTERN = /^\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}(?::\d{2}(?:\.\d+)?)?$/;

/** Parse an ISO timestamp, treating timezone-less strings as Asia/Shanghai (+08:00) to match backend. */
export function parseShanghaiTimestampMs(raw: string): number {
  const trimmed = raw.trim();
  if (NAIVE_ISO_PATTERN.test(trimmed)) {
    return Date.parse(`${trimmed.replace(' ', 'T')}+08:00`);
  }
  return Date.parse(trimmed);
}
