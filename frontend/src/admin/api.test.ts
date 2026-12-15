import { afterEach, describe, expect, it, vi } from 'vitest'

import {
  MetricsRequestError,
  exportHref,
  fetchQuestions,
  fetchReport,
  parseQuestionPage,
  parseReport,
} from './api.ts'
import { ANSWERED_QUESTION, QUESTION_PAGE, REPORT } from './report.fixture.ts'

const ALL = { days: 7, venue: null, outcome: null }

afterEach(() => {
  vi.unstubAllGlobals()
})

describe('parseReport', () => {
  it('reads the counts, timeline, step times, breakdowns, model requests and questions', () => {
    const report = parseReport(REPORT)

    expect(report.summary).toEqual({
      questions: 4,
      answered: 2,
      noAnswer: 1,
      blocked: 0,
      failed: 1,
      iDontKnowRate: 0.3333,
      inputTokens: 4600,
      outputTokens: 130,
      weakSupport: 1,
    })
    expect(report.bucket).toBe('day')
    expect(report.venuesSeen).toEqual(['A', 'B'])
    expect(report.timeline.map((bucket) => [bucket.start, bucket.questions])).toEqual([
      ['2026-12-12T00:00:00+00:00', 0],
      ['2026-12-13T00:00:00+00:00', 4],
    ])
    expect(report.timeline[0]?.iDontKnowRate).toBeNull()
    expect(report.steps[1]).toEqual({ step: 'lookup', runs: 0, averageMs: null, p95Ms: null })
    expect(report.venues[1]).toMatchObject({ venue: 'B', failed: 1, averageMs: 9000 })
    expect(report.reasons).toEqual([{ outcome: 'failed', reason: 'model_busy', questions: 1 }])
    expect(report.models[0]).toMatchObject({ day: '2026-12-12', rateLimited: 2 })
    expect(report.modelTotals[1]).toMatchObject({ requests: 20, skipped: 1, p95Ms: null })
    expect(report.quotaDay).toEqual([
      { model: 'gemini-3.5-flash', requests: 20, limit: 20 },
      { model: 'gemini-3.5-flash-lite', requests: 7, limit: null },
    ])
    const [failed, answered] = report.slowest
    expect(failed).toMatchObject({ outcome: 'failed', reason: 'model_busy', calls: [] })
    expect([failed?.support, failed?.weakSupport]).toEqual([null, false])
    expect([answered?.support, answered?.weakSupport]).toEqual([0.812, true])
    expect(answered?.stepsMs).toEqual({
      clean: 40,
      search: 60,
      tool_choice: 480,
      lookup: 9,
      answer: 820,
    })
    expect(answered?.calls.map((call) => [call.outcome, call.fallback])).toEqual([
      ['ok', false],
      ['skipped', false],
      ['ok', true],
    ])
  })

  it('refuses a support score outside -1 to 1', () => {
    const slowest = [{ ...ANSWERED_QUESTION, support: 1.5 }]
    expect(() => parseReport({ ...REPORT, slowest })).toThrow(MetricsRequestError)
  })

  it('reads how the answers were rated', () => {
    expect(parseReport(REPORT).ratings).toEqual({ answers: 12, helpful: 5, notHelpful: 2 })
  })

  it('reads a report by the hour', () => {
    expect(parseReport({ ...REPORT, bucket: 'hour' }).bucket).toBe('hour')
  })

  it.each([
    ['no report', null],
    ['a list', []],
    ['text for a count', { ...REPORT, summary: { ...REPORT.summary, questions: 'four' } }],
    ['a negative count', { ...REPORT, summary: { ...REPORT.summary, failed: -1 } }],
    ['no step list', { ...REPORT, steps: undefined }],
    ['no timeline', { ...REPORT, timeline: undefined }],
    ['a venue that is not text', { ...REPORT, venues_seen: [7] }],
    ['no ratings', { ...REPORT, ratings: undefined }],
    ['a negative rating count', { ...REPORT, ratings: { ...REPORT.ratings, helpful: -1 } }],
    [
      'a step time as text',
      { ...REPORT, slowest: [{ ...ANSWERED_QUESTION, steps_ms: { clean: '40' } }] },
    ],
  ])('refuses %s', (_, body) => {
    expect(() => parseReport(body)).toThrow(MetricsRequestError)
  })
})

describe('parseQuestionPage', () => {
  it('reads the total, the page and its questions', () => {
    const page = parseQuestionPage(QUESTION_PAGE)

    expect(page).toMatchObject({ total: 30, page: 1, pageSize: 25 })
    expect(page.items.map((question) => question.outcome)).toEqual(['answered', 'failed'])
  })

  it('refuses a page without questions', () => {
    expect(() => parseQuestionPage({ ...QUESTION_PAGE, items: null })).toThrow(MetricsRequestError)
  })
})

describe('requests', () => {
  it('asks for the chosen days without caching', async () => {
    const fetchMock = vi.fn<typeof fetch>(() => Promise.resolve(Response.json(REPORT)))
    vi.stubGlobal('fetch', fetchMock)

    await fetchReport({ ...ALL, days: 30 }, new AbortController().signal)

    const [url, init] = fetchMock.mock.lastCall ?? []
    expect(url).toBe('/api/admin/metrics?days=30')
    expect(init).toMatchObject({ cache: 'no-store', credentials: 'same-origin' })
  })

  it('sends the venue and outcome filters', async () => {
    const fetchMock = vi.fn<typeof fetch>(() => Promise.resolve(Response.json(REPORT)))
    vi.stubGlobal('fetch', fetchMock)

    await fetchReport({ days: 1, venue: 'B', outcome: 'no_answer' }, new AbortController().signal)

    expect(fetchMock.mock.lastCall?.[0]).toBe('/api/admin/metrics?days=1&venue=B&outcome=no_answer')
  })

  it('asks for a page of questions in the chosen order', async () => {
    const fetchMock = vi.fn<typeof fetch>(() => Promise.resolve(Response.json(QUESTION_PAGE)))
    vi.stubGlobal('fetch', fetchMock)

    await fetchQuestions(
      { ...ALL, venue: 'A', sort: 'slowest', page: 3, pageSize: 50 },
      new AbortController().signal,
    )

    expect(fetchMock.mock.lastCall?.[0]).toBe(
      '/api/admin/questions?days=7&venue=A&sort=slowest&page=3&page_size=50',
    )
  })

  it('links the CSV export with the same filters', () => {
    expect(exportHref(ALL)).toBe('/api/admin/questions.csv?days=7')
    expect(exportHref({ days: 90, venue: 'C', outcome: 'failed' })).toBe(
      '/api/admin/questions.csv?days=90&venue=C&outcome=failed',
    )
  })

  it.each([401, 403, 503])('reports a refusal with its status %i', async (status) => {
    vi.stubGlobal('fetch', () => Promise.resolve(Response.json({ detail: 'no' }, { status })))

    await expect(fetchReport(ALL, new AbortController().signal)).rejects.toMatchObject({ status })
  })

  it('reports an unreachable back end as status 0', async () => {
    vi.stubGlobal('fetch', () => Promise.reject(new TypeError('network down')))

    await expect(fetchReport(ALL, new AbortController().signal)).rejects.toMatchObject({
      status: 0,
    })
  })
})
