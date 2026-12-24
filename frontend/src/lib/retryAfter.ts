/** Also bounds how long a wrong clock or a wrong Retry-After can hold an edit back */
export const MAX_PAUSE_MS = 24 * 3600_000;

/** Retry-After is either seconds or an HTTP date; a date is measured by the clock of the server */
export function parseRetryAfter(value: string | null, serverDate: string | null, now: number): number | undefined {
  if (!value) return undefined;
  const text = value.trim();
  const ms = /^\d+$/.test(text) ? Number(text) * 1000 : Date.parse(text) - (Date.parse(serverDate ?? '') || now);
  return Number.isFinite(ms) ? Math.min(MAX_PAUSE_MS, Math.max(0, ms)) : undefined;
}
