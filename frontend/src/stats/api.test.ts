import { describe, expect, it } from 'vitest'

import { StatsRequestError, parseMyStats } from './api.ts'

const COUNTS = {
  questions: 2,
  answered: 1,
  no_answer: 1,
  blocked: 0,
  i_dont_know_rate: 0.5,
  average_ms: 1500,
  p95_ms: 1950,
  input_tokens: 300,
  output_tokens: 20,
}

describe('parseMyStats', () => {
  it('reads the summary and the timeline', () => {
    const stats = parseMyStats({
      days: 1,
      generated_at: '2026-12-14T10:00:00+00:00',
      bucket: 'hour',
      summary: COUNTS,
      timeline: [
        { start: '2026-12-14T09:00:00+00:00', ...COUNTS },
        { ...COUNTS, start: '2026-12-14T10:00:00+00:00', questions: 0, average_ms: null },
      ],
    })

    expect(stats.bucket).toBe('hour')
    expect(stats.summary).toEqual({
      questions: 2,
      answered: 1,
      noAnswer: 1,
      blocked: 0,
      iDontKnowRate: 0.5,
      averageMs: 1500,
      p95Ms: 1950,
      inputTokens: 300,
      outputTokens: 20,
    })
    expect(stats.timeline[1]?.averageMs).toBeNull()
  })

  it.each([
    ['no summary', { days: 7, generated_at: 'x', bucket: 'day', timeline: [] }],
    [
      'a week bucket',
      { days: 7, generated_at: 'x', bucket: 'week', summary: COUNTS, timeline: [] },
    ],
    [
      'a negative count',
      {
        days: 7,
        generated_at: 'x',
        bucket: 'day',
        summary: { ...COUNTS, questions: -1 },
        timeline: [],
      },
    ],
  ])('refuses a response with %s', (_, body) => {
    expect(() => parseMyStats(body)).toThrow(StatsRequestError)
  })
})
