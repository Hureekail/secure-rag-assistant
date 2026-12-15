/**
 * The admin metrics of the back end (ADR-0020): counts, step times and token usage per
 * question, never question text or who asked. Every response is checked before the page uses it.
 */

export const METRICS_URL = '/api/admin/metrics'
export const QUESTIONS_URL = '/api/admin/questions'
export const EXPORT_URL = '/api/admin/questions.csv'
export const REPORT_DAYS = [1, 7, 30, 90] as const
export const OUTCOMES = ['answered', 'no_answer', 'blocked', 'failed'] as const
export const SORTS = ['newest', 'oldest', 'slowest', 'fastest', 'most_tokens'] as const
export const PAGE_SIZES = [25, 50, 100] as const

export type QuestionOutcome = (typeof OUTCOMES)[number]
export type Sort = (typeof SORTS)[number]

export interface Query {
  readonly days: number
  readonly venue: string | null
  readonly outcome: QuestionOutcome | null
}

export interface PageQuery extends Query {
  readonly sort: Sort
  readonly page: number
  readonly pageSize: number
}

export interface Counts {
  readonly questions: number
  readonly answered: number
  readonly noAnswer: number
  readonly blocked: number
  readonly failed: number
  /** Share of replies that said "I don't know" (no answer, or blocked by the check); null without replies. */
  readonly iDontKnowRate: number | null
  readonly inputTokens: number
  readonly outputTokens: number
  /** Answers whose weakest part scored below the support threshold (ADR-0021). */
  readonly weakSupport: number
}

export interface Bucket extends Counts {
  /** Start of the hour or day, in UTC. */
  readonly start: string
}

export interface Timing {
  readonly averageMs: number | null
  readonly p95Ms: number | null
}

export interface StepTime extends Timing {
  readonly step: string
  readonly runs: number
}

export interface VenueRow extends Counts, Timing {
  readonly venue: string
}

export interface Reason {
  readonly outcome: string
  readonly reason: string | null
  readonly questions: number
}

export interface CallCounts {
  readonly requests: number
  readonly ok: number
  readonly rateLimited: number
  readonly skipped: number
  readonly failed: number
  readonly fallbackAnswers: number
  readonly inputTokens: number
  readonly outputTokens: number
}

export interface ModelDay extends CallCounts {
  readonly day: string
  readonly model: string
  readonly purpose: string
}

export interface ModelTotal extends CallCounts, Timing {
  readonly model: string
  readonly purpose: string
}

export interface QuotaUse {
  readonly model: string
  readonly requests: number
  /** The free tier's requests a day; null when none is configured. */
  readonly limit: number | null
}

export interface ModelCall {
  readonly purpose: string
  readonly model: string
  readonly outcome: string
  readonly status: number | null
  readonly fallback: boolean
  readonly attempts: number
  readonly durationMs: number
  readonly inputTokens: number
  readonly outputTokens: number
}

export interface Question {
  readonly id: string
  readonly createdAt: string
  readonly venues: readonly string[]
  readonly outcome: string
  readonly reason: string | null
  readonly passages: number
  readonly tool: string | null
  readonly stepsMs: Readonly<Record<string, number>>
  readonly totalMs: number
  readonly inputTokens: number
  readonly outputTokens: number
  /** Lowest similarity of an answer part to the sentences it cites, -1 to 1; null if unscored. */
  readonly support: number | null
  readonly weakSupport: boolean
  readonly calls: readonly ModelCall[]
}

/** How users rated the answers in the range (ADR-0024). */
export interface Ratings {
  /** Answers in the range, rated or not. */
  readonly answers: number
  readonly helpful: number
  readonly notHelpful: number
}

export interface Report {
  readonly days: number
  readonly generatedAt: string
  readonly bucket: 'hour' | 'day'
  readonly venuesSeen: readonly string[]
  readonly summary: Counts
  readonly timeline: readonly Bucket[]
  readonly steps: readonly StepTime[]
  readonly venues: readonly VenueRow[]
  readonly reasons: readonly Reason[]
  readonly models: readonly ModelDay[]
  readonly modelTotals: readonly ModelTotal[]
  readonly quotaDay: readonly QuotaUse[]
  readonly slowest: readonly Question[]
  readonly ratings: Ratings
}

export interface QuestionPage {
  readonly total: number
  readonly page: number
  readonly pageSize: number
  readonly items: readonly Question[]
}

/** A request the back end refused, or one that got no usable answer (status 0). */
export class MetricsRequestError extends Error {
  override name = 'MetricsRequestError'
  readonly status: number

  constructor(status: number, what: string) {
    super(`Metrics request answered ${String(status)}: ${what}`)
    this.status = status
  }
}

type Fields = Partial<Record<string, unknown>>

function malformed(what: string): never {
  throw new MetricsRequestError(0, `unexpected ${what}`)
}

function fields(value: unknown, what: string): Fields {
  if (typeof value !== 'object' || value === null || Array.isArray(value)) {
    malformed(what)
  }
  return value
}

function list(value: unknown, what: string): readonly unknown[] {
  return Array.isArray(value) ? (value as unknown[]) : malformed(what)
}

function count(value: unknown, what: string): number {
  return typeof value === 'number' && Number.isFinite(value) && value >= 0 ? value : malformed(what)
}

function countOrNull(value: unknown, what: string): number | null {
  return value === null || value === undefined ? null : count(value, what)
}

function scoreOrNull(value: unknown, what: string): number | null {
  if (value === null || value === undefined) {
    return null
  }
  return typeof value === 'number' && value >= -1 && value <= 1 ? value : malformed(what)
}

function text(value: unknown, what: string): string {
  return typeof value === 'string' ? value : malformed(what)
}

function textOrNull(value: unknown, what: string): string | null {
  return value === null || value === undefined ? null : text(value, what)
}

function parseCounts(value: Fields): Counts {
  return {
    questions: count(value.questions, 'questions'),
    answered: count(value.answered, 'answered'),
    noAnswer: count(value.no_answer, 'no_answer'),
    blocked: count(value.blocked, 'blocked'),
    failed: count(value.failed, 'failed'),
    iDontKnowRate: countOrNull(value.i_dont_know_rate, 'rate'),
    inputTokens: count(value.input_tokens, 'tokens'),
    outputTokens: count(value.output_tokens, 'tokens'),
    weakSupport: count(value.weak_support ?? 0, 'weak_support'),
  }
}

function parseTiming(value: Fields): Timing {
  return {
    averageMs: countOrNull(value.average_ms, 'average'),
    p95Ms: countOrNull(value.p95_ms, 'p95'),
  }
}

function parseCallCounts(value: Fields): CallCounts {
  return {
    requests: count(value.requests, 'requests'),
    ok: count(value.ok, 'ok'),
    rateLimited: count(value.rate_limited, 'rate_limited'),
    skipped: count(value.skipped, 'skipped'),
    failed: count(value.failed, 'failed'),
    fallbackAnswers: count(value.fallback_answers, 'fallback_answers'),
    inputTokens: count(value.input_tokens, 'tokens'),
    outputTokens: count(value.output_tokens, 'tokens'),
  }
}

function parseBucket(value: unknown): Bucket {
  const row = fields(value, 'bucket')
  return { start: text(row.start, 'start'), ...parseCounts(row) }
}

function parseStep(value: unknown): StepTime {
  const row = fields(value, 'step')
  return { step: text(row.step, 'step'), runs: count(row.runs, 'runs'), ...parseTiming(row) }
}

function parseVenue(value: unknown): VenueRow {
  const row = fields(value, 'venue')
  return { venue: text(row.venue, 'venue'), ...parseCounts(row), ...parseTiming(row) }
}

function parseReason(value: unknown): Reason {
  const row = fields(value, 'reason')
  return {
    outcome: text(row.outcome, 'outcome'),
    reason: textOrNull(row.reason, 'reason'),
    questions: count(row.questions, 'questions'),
  }
}

function parseModelDay(value: unknown): ModelDay {
  const row = fields(value, 'model day')
  return {
    day: text(row.day, 'day'),
    model: text(row.model, 'model'),
    purpose: text(row.purpose, 'purpose'),
    ...parseCallCounts(row),
  }
}

function parseModelTotal(value: unknown): ModelTotal {
  const row = fields(value, 'model total')
  return {
    model: text(row.model, 'model'),
    purpose: text(row.purpose, 'purpose'),
    ...parseCallCounts(row),
    ...parseTiming(row),
  }
}

function parseQuota(value: unknown): QuotaUse {
  const row = fields(value, 'quota')
  return {
    model: text(row.model, 'model'),
    requests: count(row.requests, 'requests'),
    limit: countOrNull(row.limit, 'limit'),
  }
}

function parseCall(value: unknown): ModelCall {
  const row = fields(value, 'call')
  return {
    purpose: text(row.purpose, 'purpose'),
    model: text(row.model, 'model'),
    outcome: text(row.outcome, 'outcome'),
    status: countOrNull(row.status, 'status'),
    fallback: row.fallback === true,
    attempts: count(row.attempts, 'attempts'),
    durationMs: count(row.duration_ms, 'duration'),
    inputTokens: count(row.input_tokens ?? 0, 'tokens'),
    outputTokens: count(row.output_tokens ?? 0, 'tokens'),
  }
}

function parseSteps(value: unknown): Record<string, number> {
  const steps = fields(value, 'steps')
  return Object.fromEntries(
    Object.entries(steps).map(([step, ms]) => [step, count(ms, 'step time')]),
  )
}

function parseQuestion(value: unknown): Question {
  const row = fields(value, 'question')
  return {
    id: text(row.id, 'id'),
    createdAt: text(row.created_at, 'created_at'),
    venues: list(row.venues, 'venues').map((venue) => text(venue, 'venue')),
    outcome: text(row.outcome, 'outcome'),
    reason: textOrNull(row.reason, 'reason'),
    passages: count(row.passages ?? 0, 'passages'),
    tool: textOrNull(row.tool, 'tool'),
    stepsMs: parseSteps(row.steps_ms),
    totalMs: count(row.total_ms, 'total'),
    inputTokens: count(row.input_tokens, 'tokens'),
    outputTokens: count(row.output_tokens, 'tokens'),
    support: scoreOrNull(row.support, 'support'),
    weakSupport: row.weak_support === true,
    calls: list(row.calls, 'calls').map(parseCall),
  }
}

function parseRatings(value: unknown): Ratings {
  const row = fields(value, 'ratings')
  return {
    answers: count(row.answers, 'answers'),
    helpful: count(row.helpful, 'helpful'),
    notHelpful: count(row.not_helpful, 'not_helpful'),
  }
}

export function parseReport(value: unknown): Report {
  const body = fields(value, 'report')
  return {
    days: count(body.days, 'days'),
    generatedAt: text(body.generated_at, 'generated_at'),
    bucket: body.bucket === 'hour' ? 'hour' : 'day',
    venuesSeen: list(body.venues_seen, 'venues_seen').map((venue) => text(venue, 'venue')),
    summary: parseCounts(fields(body.summary, 'summary')),
    timeline: list(body.timeline, 'timeline').map(parseBucket),
    steps: list(body.steps, 'steps').map(parseStep),
    venues: list(body.venues, 'venues').map(parseVenue),
    reasons: list(body.reasons, 'reasons').map(parseReason),
    models: list(body.models, 'models').map(parseModelDay),
    modelTotals: list(body.model_totals, 'model_totals').map(parseModelTotal),
    quotaDay: list(body.quota_day, 'quota_day').map(parseQuota),
    slowest: list(body.slowest, 'slowest').map(parseQuestion),
    ratings: parseRatings(body.ratings),
  }
}

export function parseQuestionPage(value: unknown): QuestionPage {
  const body = fields(value, 'question page')
  return {
    total: count(body.total, 'total'),
    page: count(body.page, 'page'),
    pageSize: count(body.page_size, 'page_size'),
    items: list(body.items, 'items').map(parseQuestion),
  }
}

function search(query: Query, extra: Record<string, string> = {}): string {
  const params = new URLSearchParams({ days: String(query.days) })
  if (query.venue !== null) {
    params.set('venue', query.venue)
  }
  if (query.outcome !== null) {
    params.set('outcome', query.outcome)
  }
  for (const [name, value] of Object.entries(extra)) {
    params.set(name, value)
  }
  return params.toString()
}

async function get(url: string, signal: AbortSignal): Promise<unknown> {
  let response: Response
  try {
    response = await fetch(url, {
      headers: { Accept: 'application/json' },
      credentials: 'same-origin',
      cache: 'no-store',
      signal,
    })
  } catch (error) {
    if (signal.aborted) {
      throw error
    }
    throw new MetricsRequestError(0, 'unreachable')
  }
  if (!response.ok) {
    throw new MetricsRequestError(response.status, 'refused')
  }
  return response.json().catch(() => null)
}

export async function fetchReport(query: Query, signal: AbortSignal): Promise<Report> {
  return parseReport(await get(`${METRICS_URL}?${search(query)}`, signal))
}

export async function fetchQuestions(query: PageQuery, signal: AbortSignal): Promise<QuestionPage> {
  const extra = { sort: query.sort, page: String(query.page), page_size: String(query.pageSize) }
  return parseQuestionPage(await get(`${QUESTIONS_URL}?${search(query, extra)}`, signal))
}

/** The CSV download of the questions the filters select. */
export function exportHref(query: Query): string {
  return `${EXPORT_URL}?${search(query)}`
}
