import { RefreshCw } from 'lucide-react'
import { useEffect, useState } from 'react'

import { Card, RangeSwitch, Tile } from '../admin/cards.tsx'
import { Legend, StackedColumns, type Series } from '../admin/charts.tsx'
import { bucketName, compactNumber, duration, number, rate, time } from '../admin/format.ts'
import { OUTCOME_COLORS } from '../admin/viz.ts'
import { useShell } from '../layout/shell.ts'
import { TopBar } from '../layout/TopBar.tsx'
import { StatsRequestError, fetchMyStats, type MyStats as Stats } from './api.ts'

// Failed questions leave no stored reply, so they are not counted here (ADR-0023).
const OUTCOME_SERIES: readonly Series[] = [
  { name: 'Answered', color: OUTCOME_COLORS.answered ?? '' },
  { name: 'I don’t know', color: OUTCOME_COLORS.no_answer ?? '' },
  { name: 'Blocked', color: OUTCOME_COLORS.blocked ?? '' },
]

const INTRO = 'Your own questions, counted from your chats. Only you see these numbers.'

type Loaded =
  { readonly key: string; readonly stats: Stats } | { readonly key: string; readonly problem: true }

/**
 * The user's own numbers (ADR-0023): how many questions they asked, how often the answer was
 * "I don't know", how long answers took and how many tokens they used. Only their own.
 */
export function MyStats({ onSessionChanged }: { onSessionChanged: () => void }) {
  const { narrow } = useShell()
  const [days, setDays] = useState(7)
  const [refresh, setRefresh] = useState(0)
  const [loaded, setLoaded] = useState<Loaded | null>(null)
  const key = `${String(days)} ${String(refresh)}`

  useEffect(() => {
    const controller = new AbortController()
    fetchMyStats(days, controller.signal).then(
      (stats) => {
        if (!controller.signal.aborted) {
          setLoaded({ key, stats })
        }
      },
      (error: unknown) => {
        if (controller.signal.aborted) {
          return
        }
        if (error instanceof StatsRequestError && error.status === 401) {
          onSessionChanged()
          return
        }
        setLoaded({ key, problem: true })
      },
    )
    return () => {
      controller.abort()
    }
  }, [key, days, onSessionChanged])

  const stats = loaded !== null && 'stats' in loaded ? loaded.stats : null
  const stale = loaded?.key !== key
  const updated =
    stats === null
      ? 'Loading…'
      : `Updated ${time(stats.generatedAt)}${stale ? ' · refreshing…' : ''}`

  function refreshNow() {
    setRefresh((count) => count + 1)
  }

  const refreshButton = (
    <button
      type="button"
      className={narrow ? 'icon-button icon-button--large' : 'icon-button'}
      aria-label="Refresh"
      data-tip="Refresh"
      data-tip-align="end"
      onClick={refreshNow}
    >
      <RefreshCw size={narrow ? 20 : 16} aria-hidden />
    </button>
  )

  return (
    <>
      {narrow && <TopBar title="My stats">{refreshButton}</TopBar>}
      <div className="page page--stats">
        <div className="page__inner">
          {narrow ? (
            <div>
              <p className="page-head__sub">{INTRO}</p>
              <p className="page-head__updated" aria-live="polite">
                {updated}
              </p>
            </div>
          ) : (
            <header className="page-head">
              <div className="page-head__text">
                <h1>My stats</h1>
                <p className="page-head__sub">{INTRO}</p>
              </div>
              <span className="page-head__updated" aria-live="polite">
                {updated}
              </span>
              {refreshButton}
            </header>
          )}

          <div className="filters" role="group" aria-label="Filters">
            <RangeSwitch days={days} onChange={setDays} />
          </div>

          {loaded !== null && 'problem' in loaded && (
            <div className="app__alert" role="alert">
              <p>Your numbers are not available right now. Please try again.</p>
              <button
                type="button"
                className="button button--secondary button--small"
                onClick={refreshNow}
              >
                Try again
              </button>
            </div>
          )}

          {stats !== null && (
            <div className={stale ? 'stack is-refreshing' : 'stack'}>
              <StatsView stats={stats} />
            </div>
          )}
        </div>
      </div>
    </>
  )
}

function StatsView({ stats }: { stats: Stats }) {
  const { summary } = stats
  const replies = summary.answered + summary.noAnswer + summary.blocked
  const period = stats.bucket === 'hour' ? 'hour' : 'day'

  return (
    <>
      <div className="tiles tiles--compact">
        <Tile label="Questions" value={compactNumber(summary.questions)} />
        <Tile
          label="“I don’t know” rate"
          value={rate(summary.iDontKnowRate)}
          note={`${number(summary.noAnswer + summary.blocked)} of ${number(replies)} replies`}
        />
        <Tile label="Average answer time" value={duration(summary.averageMs)} />
        <Tile
          label="95th percentile"
          value={duration(summary.p95Ms)}
          note="95 of 100 answers came faster"
        />
        <Tile label="Tokens in" value={compactNumber(summary.inputTokens)} />
        <Tile label="Tokens out" value={compactNumber(summary.outputTokens)} />
      </div>

      <Card
        title={`Questions per ${period}`}
        note={`By outcome, ${stats.bucket === 'hour' ? 'hours' : 'days'} in UTC`}
        aside={<Legend series={OUTCOME_SERIES} />}
      >
        <StackedColumns
          series={OUTCOME_SERIES}
          label={`Your questions per ${period} by outcome`}
          empty="No questions in this range."
          columns={stats.timeline.map((bucket) => ({
            key: bucket.start,
            label: bucketName(bucket.start, stats.bucket),
            axisLabel: bucketName(bucket.start, stats.bucket, true),
            values: [bucket.answered, bucket.noAnswer, bucket.blocked],
          }))}
        />
        <details className="table-view">
          <summary>Show as a table</summary>
          <div className="data-table__scroll">
            <table className="data-table">
              <thead>
                <tr>
                  <th scope="col">{stats.bucket === 'hour' ? 'Hour (UTC)' : 'Day (UTC)'}</th>
                  {OUTCOME_SERIES.map((series) => (
                    <th key={series.name} scope="col" className="num">
                      {series.name}
                    </th>
                  ))}
                </tr>
              </thead>
              <tbody>
                {stats.timeline
                  .filter((bucket) => bucket.questions > 0)
                  .map((bucket) => (
                    <tr key={bucket.start}>
                      <th scope="row">{bucketName(bucket.start, stats.bucket)}</th>
                      <td className="num">{number(bucket.answered)}</td>
                      <td className="num">{number(bucket.noAnswer)}</td>
                      <td className="num">{number(bucket.blocked)}</td>
                    </tr>
                  ))}
              </tbody>
            </table>
          </div>
        </details>
      </Card>
    </>
  )
}
