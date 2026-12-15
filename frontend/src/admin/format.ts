/** Labels and number formats of the admin metrics page. */

export const AUTO_REFRESH_MS = 30_000

/** The report ranges by their number of days. */
export const RANGE_NAMES: Readonly<Record<number, string>> = {
  1: '24 hours',
  7: '7 days',
  30: '30 days',
  90: '90 days',
}

export const STEPS = [
  'clean',
  'search',
  'tool_choice',
  'lookup',
  'answer',
  'check',
  'store',
] as const

export const STEP_NAMES: Readonly<Record<string, string>> = {
  clean: 'Mask and prepare',
  search: 'Search passages',
  tool_choice: 'Tool choice',
  lookup: 'Lookup',
  answer: 'Answer',
  check: 'Output check',
  store: 'Store',
  total: 'Whole question',
}

export const OUTCOME_NAMES: Readonly<Record<string, string>> = {
  answered: 'Answered',
  no_answer: 'I don’t know',
  blocked: 'Blocked by the check',
  failed: 'Failed',
}

export const CALL_OUTCOMES: Readonly<Record<string, string>> = {
  ok: 'ok',
  rate_limited: '429 rate limited',
  skipped: 'skipped, resting',
  unavailable: 'unavailable',
  refused: 'refused tool',
  invalid_response: 'invalid response',
  cancelled: 'cancelled',
}

export const SORT_NAMES: Readonly<Record<string, string>> = {
  newest: 'Newest first',
  oldest: 'Oldest first',
  slowest: 'Slowest first',
  fastest: 'Fastest first',
  most_tokens: 'Most tokens first',
}

export const PURPOSE_NAMES: Readonly<Record<string, string>> = {
  tool_choice: 'Tool choice',
  answer: 'Answer',
}

const whole = new Intl.NumberFormat('en-GB')
const compact = new Intl.NumberFormat('en-GB', { notation: 'compact', maximumFractionDigits: 1 })

export function number(value: number): string {
  return whole.format(value)
}

/** 1,284 below ten thousand, 12.9k above. */
export function compactNumber(value: number): string {
  return value < 10_000 ? whole.format(value) : compact.format(value)
}

export function duration(ms: number | null): string {
  if (ms === null) {
    return '–'
  }
  return ms < 1000 ? `${String(Math.round(ms))} ms` : `${(ms / 1000).toFixed(1)} s`
}

export function rate(value: number | null): string {
  return value === null ? '–' : `${(value * 100).toFixed(0)} %`
}

export function time(iso: string): string {
  const date = new Date(iso)
  return Number.isNaN(date.getTime())
    ? iso
    : date.toLocaleString('en-GB', { dateStyle: 'medium', timeStyle: 'medium' })
}

/** A bucket start for an axis or a table: "13 Dec" for days, "13 Dec 14:00" for hours (UTC). */
export function bucketName(iso: string, bucket: 'hour' | 'day', short = false): string {
  const date = new Date(iso)
  if (Number.isNaN(date.getTime())) {
    return iso
  }
  const day = date.toLocaleDateString('en-GB', { day: 'numeric', month: 'short', timeZone: 'UTC' })
  if (bucket === 'day') {
    return day
  }
  const hour = date.toLocaleTimeString('en-GB', {
    hour: '2-digit',
    minute: '2-digit',
    timeZone: 'UTC',
  })
  return short ? hour : `${day} ${hour}`
}

export function callName(outcome: string): string {
  return CALL_OUTCOMES[outcome] ?? outcome
}
