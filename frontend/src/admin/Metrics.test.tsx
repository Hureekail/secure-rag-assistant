import { act, fireEvent, render, screen, within } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'

import { ShellContext } from '../layout/shell.ts'
import { AUTO_REFRESH_MS } from './format.ts'
import { Metrics } from './Metrics.tsx'
import { QUESTION_PAGE, REPORT } from './report.fixture.ts'

type Answer = () => Response

function path(input: RequestInfo | URL): string {
  return typeof input === 'string' ? input : input instanceof URL ? input.href : input.url
}

/** Answers the report and the question list by path; a listed answer is used once, in order. */
function serve({ reports = [], pages = [] }: { reports?: Answer[]; pages?: Answer[] } = {}) {
  const fetchMock = vi.fn<typeof fetch>((input) => {
    const isPage = path(input).startsWith('/api/admin/questions?')
    const answer = (isPage ? pages : reports).shift()
    return Promise.resolve(
      answer === undefined ? Response.json(isPage ? QUESTION_PAGE : REPORT) : answer(),
    )
  })
  vi.stubGlobal('fetch', fetchMock)
  return fetchMock
}

function urls(fetchMock: ReturnType<typeof serve>): string[] {
  return fetchMock.mock.calls.map(([input]) => path(input))
}

function questionUrls(fetchMock: ReturnType<typeof serve>): string[] {
  return urls(fetchMock).filter((url) => url.startsWith('/api/admin/questions?'))
}

/** The card under a heading. */
function card(heading: string): HTMLElement {
  const found = screen.getByRole('heading', { name: heading }).closest('section')
  if (found === null) {
    throw new Error(`no card for ${heading}`)
  }
  return found
}

async function loaded() {
  await screen.findByText(/^Updated /)
}

afterEach(() => {
  vi.useRealTimers()
  vi.unstubAllGlobals()
})

describe('Metrics overview', () => {
  it('shows the totals, the "I don\'t know" rate, step times and the day\'s requests', async () => {
    serve()
    render(<Metrics onSessionChanged={vi.fn()} />)
    await loaded()

    expect(screen.getByRole('heading', { level: 1, name: 'Dashboard' })).toBeInTheDocument()
    expect(screen.getByRole('group', { name: 'Questions' })).toHaveTextContent(
      '4in the last 7 days',
    )
    expect(screen.getByRole('group', { name: 'Answered' })).toHaveTextContent('50 % of questions')
    expect(screen.getByRole('group', { name: '“I don’t know” rate' })).toHaveTextContent(
      '33 %1 of 3 replies',
    )
    expect(screen.getByRole('group', { name: 'Average time' })).toHaveTextContent('1.4 s')
    expect(screen.getByRole('group', { name: 'Tokens in' })).toHaveTextContent(
      '4,600130 tokens out',
    )
    expect(screen.getByRole('group', { name: 'Weak support' })).toHaveTextContent('11 of 2 answers')

    const steps = within(card('Time per step'))
    expect(steps.getByRole('rowheader', { name: 'Whole question' })).toBeInTheDocument()
    expect(steps.getByRole('cell', { name: '2.9 s' })).toBeInTheDocument()

    const quota = within(card('Model requests today'))
    expect(quota.getByRole('meter', { name: 'gemini-3.5-flash requests today' })).toHaveAttribute(
      'aria-valuenow',
      '20',
    )
    expect(quota.getByText('Limit reached')).toBeInTheDocument()
    expect(quota.getByText('7 requests')).toBeInTheDocument()
    expect(quota.getByText('No daily limit set')).toBeInTheDocument()
  })

  it('draws the questions per day with their values on focus', async () => {
    serve()
    render(<Metrics onSessionChanged={vi.fn()} />)
    await loaded()

    const chart = within(card('Questions per day'))
    fireEvent.focus(chart.getByRole('img', { name: /^13 Dec: Answered 2, I don’t know 1/ }))

    const tooltip = chart.getByRole('status')
    expect(tooltip).toHaveTextContent('13 Dec')
    expect(tooltip).toHaveTextContent('1 Failed')
    expect(chart.getByRole('rowheader', { name: '13 Dec' })).toBeInTheDocument()
  })

  it('breaks the questions down by venue and failure reason', async () => {
    serve()
    render(<Metrics onSessionChanged={vi.fn()} />)
    await loaded()

    const venues = within(card('By venue'))
    expect(venues.getByRole('row', { name: 'Venue B 1 – 1 9.0 s 9.0 s' })).toBeInTheDocument()
    const reasons = within(card('Why questions were blocked or failed'))
    expect(reasons.getByRole('cell', { name: 'model_busy' })).toBeInTheDocument()
  })

  // ADR-0024: how users rated the answers, in the same range and filters.
  it('shows how users rated the answers', async () => {
    serve()
    render(<Metrics onSessionChanged={vi.fn()} />)
    await loaded()

    const ratings = within(card('Answer ratings'))
    expect(ratings.getAllByRole('term').map((term) => term.textContent)).toEqual([
      'Helpful',
      'Not helpful',
      'Helpful share',
    ])
    expect(ratings.getAllByRole('definition').map((value) => value.textContent)).toEqual([
      '5',
      '2',
      '71 %',
    ])
    expect(ratings.getByText('7 of 12 answers rated')).toBeInTheDocument()
  })

  it('says when no answer was rated', async () => {
    serve({
      reports: [
        () => Response.json({ ...REPORT, ratings: { answers: 3, helpful: 0, not_helpful: 0 } }),
      ],
    })
    render(<Metrics onSessionChanged={vi.fn()} />)
    await loaded()

    expect(
      within(card('Answer ratings')).getByText('No answers rated in this range.'),
    ).toBeVisible()
  })

  it('opens the steps and model calls of a slow question', async () => {
    serve()
    render(<Metrics onSessionChanged={vi.fn()} />)
    await loaded()
    const slowest = within(card('Slowest questions'))
    const [, answered] = slowest.getAllByRole('button', { name: /^Details of the question/ })
    if (answered === undefined) {
      throw new Error('no second question')
    }

    expect(slowest.getByText('2 requests · 1 skipped · fallback answered')).toBeInTheDocument()
    fireEvent.click(answered)

    expect(answered).toHaveAttribute('aria-expanded', 'true')
    // The row's thin bar and the detail's tall one.
    expect(slowest.getAllByRole('img', { name: /^Steps: Mask and prepare 40 ms/ })).toHaveLength(2)
    expect(slowest.getByRole('cell', { name: 'skipped, resting' })).toBeInTheDocument()
    expect(
      slowest.getByRole('cell', { name: 'gemini-3.5-flash-lite fallback' }),
    ).toBeInTheDocument()
    expect(slowest.getByText('get_exhibit')).toBeInTheDocument()
    // ADR-0021: how well the answer's weakest part matched the sentences it cites.
    expect(slowest.getByText('0.81')).toBeInTheDocument()
    expect(slowest.getByText(/weak/)).toBeInTheDocument()
  })
})

describe('Metrics filters', () => {
  it('loads the chosen range, venue and outcome, and exports with them', async () => {
    const fetchMock = serve()
    render(<Metrics onSessionChanged={vi.fn()} />)
    await loaded()

    fireEvent.click(screen.getByRole('button', { name: '24 hours' }))
    fireEvent.change(screen.getByRole('combobox', { name: 'Venue' }), { target: { value: 'B' } })
    fireEvent.change(screen.getByRole('combobox', { name: 'Outcome' }), {
      target: { value: 'failed' },
    })

    await vi.waitFor(() => {
      expect(urls(fetchMock).at(-1)).toBe('/api/admin/metrics?days=1&venue=B&outcome=failed')
    })
    expect(urls(fetchMock)[0]).toBe('/api/admin/metrics?days=7')
    expect(screen.getByRole('button', { name: '24 hours' })).toHaveAttribute('aria-pressed', 'true')
    expect(screen.getByRole('link', { name: 'Export CSV' })).toHaveAttribute(
      'href',
      '/api/admin/questions.csv?days=1&venue=B&outcome=failed',
    )
  })

  it('loads the numbers again on request', async () => {
    const fetchMock = serve()
    render(<Metrics onSessionChanged={vi.fn()} />)
    await loaded()

    fireEvent.click(screen.getByRole('button', { name: 'Refresh' }))

    await vi.waitFor(() => {
      expect(urls(fetchMock)).toEqual(['/api/admin/metrics?days=7', '/api/admin/metrics?days=7'])
    })
  })

  it('refreshes every 30 seconds while asked to', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true })
    const fetchMock = serve()
    render(<Metrics onSessionChanged={vi.fn()} />)
    await loaded()
    const auto = screen.getByRole('checkbox', { name: 'Auto-refresh every 30 s' })

    fireEvent.click(auto)
    await act(() => vi.advanceTimersByTimeAsync(AUTO_REFRESH_MS))
    await act(() => vi.advanceTimersByTimeAsync(AUTO_REFRESH_MS))
    expect(urls(fetchMock)).toHaveLength(3)

    fireEvent.click(auto)
    await act(() => vi.advanceTimersByTimeAsync(AUTO_REFRESH_MS * 3))
    expect(urls(fetchMock)).toHaveLength(3)
  })
})

describe('Metrics tabs', () => {
  it('lists the questions page by page and in the chosen order', async () => {
    const fetchMock = serve()
    render(<Metrics onSessionChanged={vi.fn()} />)
    await loaded()

    fireEvent.click(screen.getByRole('tab', { name: 'Questions' }))
    const panel = within(screen.getByRole('tabpanel', { name: 'Questions' }))
    expect(await panel.findByText('1–25 of 30 questions')).toBeInTheDocument()
    expect(panel.getByText('Page 1 of 2')).toBeInTheDocument()
    expect(panel.getByRole('button', { name: 'Previous' })).toBeDisabled()

    fireEvent.click(panel.getByRole('button', { name: 'Next' }))
    await vi.waitFor(() => {
      expect(questionUrls(fetchMock).at(-1)).toBe(
        '/api/admin/questions?days=7&sort=newest&page=2&page_size=25',
      )
    })

    fireEvent.change(panel.getByRole('combobox', { name: 'Sort' }), {
      target: { value: 'slowest' },
    })
    await vi.waitFor(() => {
      expect(questionUrls(fetchMock).at(-1)).toBe(
        '/api/admin/questions?days=7&sort=slowest&page=1&page_size=25',
      )
    })
    expect(questionUrls(fetchMock)[0]).toBe(
      '/api/admin/questions?days=7&sort=newest&page=1&page_size=25',
    )
  })

  it('starts the question list again at page one when a filter changes', async () => {
    const fetchMock = serve()
    render(<Metrics onSessionChanged={vi.fn()} />)
    await loaded()
    fireEvent.click(screen.getByRole('tab', { name: 'Questions' }))
    fireEvent.click(await screen.findByRole('button', { name: 'Next' }))
    await vi.waitFor(() => {
      expect(questionUrls(fetchMock).at(-1)).toContain('page=2')
    })

    fireEvent.change(screen.getByRole('combobox', { name: 'Outcome' }), {
      target: { value: 'no_answer' },
    })

    await vi.waitFor(() => {
      expect(questionUrls(fetchMock).at(-1)).toBe(
        '/api/admin/questions?days=7&outcome=no_answer&sort=newest&page=1&page_size=25',
      )
    })
  })

  it('shows the requests and tokens of each model', async () => {
    serve()
    render(<Metrics onSessionChanged={vi.fn()} />)
    await loaded()

    fireEvent.click(screen.getByRole('tab', { name: 'Models' }))

    expect(screen.getByRole('tab', { name: 'Models' })).toHaveAttribute('aria-selected', 'true')
    const perModel = within(card('Per model'))
    expect(
      perModel.getByRole('row', {
        name: 'gemini-3.5-flash Answer 20 18 2 1 0 0 900 ms – 3,000 / 90',
      }),
    ).toBeInTheDocument()
    const perDay = within(card('Model calls per day by result'))
    expect(
      perDay.getByRole('img', { name: /^12 Dec: ok 18, 429 rate limited 2/ }),
    ).toBeInTheDocument()
  })

  it('moves between tabs with the arrow keys', async () => {
    serve()
    render(<Metrics onSessionChanged={vi.fn()} />)
    await loaded()

    fireEvent.keyDown(screen.getByRole('tab', { name: 'Overview' }), { key: 'ArrowLeft' })

    expect(screen.getByRole('tab', { name: 'Models' })).toHaveAttribute('aria-selected', 'true')
    expect(screen.getByRole('tab', { name: 'Models' })).toHaveFocus()
  })
})

describe('Metrics problems', () => {
  it('says when the account may not see the metrics', async () => {
    serve({ reports: [() => Response.json({ detail: 'admin role required' }, { status: 403 })] })
    render(<Metrics onSessionChanged={vi.fn()} />)

    expect(await screen.findByRole('alert')).toHaveTextContent('may not see the metrics')
  })

  it('offers a retry when the metrics cannot be loaded', async () => {
    serve({ reports: [() => Response.json({}, { status: 503 })] })
    render(<Metrics onSessionChanged={vi.fn()} />)

    fireEvent.click(await screen.findByRole('button', { name: 'Try again' }))

    await loaded()
    expect(screen.queryByRole('alert')).not.toBeInTheDocument()
  })

  it('checks the session again when it has ended', async () => {
    serve({ reports: [() => Response.json({ detail: 'not signed in' }, { status: 401 })] })
    const onSessionChanged = vi.fn()
    render(<Metrics onSessionChanged={onSessionChanged} />)

    await vi.waitFor(() => {
      expect(onSessionChanged).toHaveBeenCalledOnce()
    })
  })

  it('says when the question list cannot be loaded', async () => {
    serve({ pages: [() => Response.json({}, { status: 503 })] })
    render(<Metrics onSessionChanged={vi.fn()} />)
    await loaded()

    fireEvent.click(screen.getByRole('tab', { name: 'Questions' }))

    expect(await screen.findByRole('alert')).toHaveTextContent('questions could not be loaded')
  })
})

describe('Metrics on a narrow screen', () => {
  it('moves the title and buttons to the top bar and lists venues and reasons', async () => {
    const fetchMock = serve()
    const openMenu = vi.fn()
    render(
      <ShellContext value={{ narrow: true, openMenu, newChat: null }}>
        <Metrics onSessionChanged={vi.fn()} />
      </ShellContext>,
    )
    await loaded()

    const bar = within(screen.getByRole('banner'))
    expect(bar.getByRole('heading', { level: 1, name: 'Dashboard' })).toBeInTheDocument()
    fireEvent.click(bar.getByRole('button', { name: 'Open menu' }))
    expect(openMenu).toHaveBeenCalledOnce()
    expect(bar.getByRole('link', { name: 'Export CSV' })).toHaveAttribute(
      'href',
      '/api/admin/questions.csv?days=7',
    )
    fireEvent.click(bar.getByRole('button', { name: 'Refresh' }))
    await vi.waitFor(() => {
      expect(urls(fetchMock)).toHaveLength(2)
    })
    expect(screen.getByRole('checkbox', { name: 'Auto-refresh' })).not.toBeChecked()

    const venues = within(card('By venue'))
    expect(venues.queryByRole('table')).toBeNull()
    expect(venues.getByText('Venue B')).toBeInTheDocument()
    expect(venues.getByText('1 question')).toBeInTheDocument()
    expect(
      within(card('Why questions were blocked or failed')).getByText('model_busy'),
    ).toBeVisible()
    expect(within(card('Time per step')).getByRole('columnheader', { name: '95th' })).toBeVisible()
  })
})
