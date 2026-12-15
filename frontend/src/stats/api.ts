/**
 * The signed-in user's own numbers (ADR-0023), counted by the back end from the user's chats.
 * Every response is checked before the screen uses it.
 */

export const MY_STATS_URL = '/api/me/stats'

export interface MyCounts {
  readonly questions: number
  readonly answered: number
  readonly noAnswer: number
  readonly blocked: number
  readonly iDontKnowRate: number | null
  readonly averageMs: number | null
  readonly p95Ms: number | null
  readonly inputTokens: number
  readonly outputTokens: number
}

export interface MyBucket extends MyCounts {
  readonly start: string
}

export interface MyStats {
  readonly days: number
  readonly generatedAt: string
  readonly bucket: 'hour' | 'day'
  readonly summary: MyCounts
  readonly timeline: readonly MyBucket[]
}

export class StatsRequestError extends Error {
  override name = 'StatsRequestError'
  readonly status: number

  constructor(status: number, detail: string) {
    super(`Stats request answered ${String(status)}: ${detail}`)
    this.status = status
  }
}

type Fields = Partial<Record<string, unknown>>

function malformed(what: string): never {
  throw new StatsRequestError(0, `unexpected ${what}`)
}

function fields(value: unknown, what: string): Fields {
  if (typeof value !== 'object' || value === null || Array.isArray(value)) {
    malformed(what)
  }
  return value
}

function count(value: unknown, what: string): number {
  return typeof value === 'number' && Number.isFinite(value) && value >= 0 ? value : malformed(what)
}

function countOrNull(value: unknown, what: string): number | null {
  return value === null || value === undefined ? null : count(value, what)
}

function parseCounts(value: Fields): MyCounts {
  return {
    questions: count(value.questions, 'questions'),
    answered: count(value.answered, 'answered'),
    noAnswer: count(value.no_answer, 'no_answer'),
    blocked: count(value.blocked, 'blocked'),
    iDontKnowRate: countOrNull(value.i_dont_know_rate, 'rate'),
    averageMs: countOrNull(value.average_ms, 'average_ms'),
    p95Ms: countOrNull(value.p95_ms, 'p95_ms'),
    inputTokens: count(value.input_tokens, 'tokens'),
    outputTokens: count(value.output_tokens, 'tokens'),
  }
}

export function parseMyStats(body: unknown): MyStats {
  const value = fields(body, 'stats')
  const timeline = Array.isArray(value.timeline)
    ? (value.timeline as unknown[])
    : malformed('timeline')
  if (value.bucket !== 'hour' && value.bucket !== 'day') {
    malformed('bucket')
  }
  return {
    days: count(value.days, 'days'),
    generatedAt: typeof value.generated_at === 'string' ? value.generated_at : malformed('time'),
    bucket: value.bucket,
    summary: parseCounts(fields(value.summary, 'summary')),
    timeline: timeline.map((item) => {
      const bucket = fields(item, 'bucket')
      const start = typeof bucket.start === 'string' ? bucket.start : malformed('bucket start')
      return { start, ...parseCounts(bucket) }
    }),
  }
}

export async function fetchMyStats(days: number, signal: AbortSignal): Promise<MyStats> {
  const url = `${MY_STATS_URL}?days=${String(days)}`
  const response = await fetch(url, {
    headers: { Accept: 'application/json' },
    credentials: 'same-origin',
    cache: 'no-store',
    signal,
  })
  const body: unknown = await response.json().catch(() => null)
  if (!response.ok) {
    throw new StatsRequestError(response.status, 'refused')
  }
  return parseMyStats(body)
}
