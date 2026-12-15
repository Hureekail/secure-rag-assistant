import type { Report } from './api.ts'
import { Card, QuotaCard, Tile } from './cards.tsx'
import { Legend, StackedColumns, type Series } from './charts.tsx'
import { PURPOSE_NAMES, compactNumber, duration, number } from './format.ts'

const RESULT_SERIES: readonly Series[] = [
  { name: 'ok', color: 'var(--viz-1)' },
  { name: '429 rate limited', color: 'var(--viz-2)' },
  { name: 'Skipped while resting', color: 'var(--viz-3)' },
  { name: 'Other failures', color: 'var(--viz-4)' },
]

function dayName(day: string): string {
  const date = new Date(`${day}T00:00:00Z`)
  return Number.isNaN(date.getTime())
    ? day
    : date.toLocaleDateString('en-GB', { day: 'numeric', month: 'short', timeZone: 'UTC' })
}

export function ModelsTab({ report }: { report: Report }) {
  const totals = report.modelTotals.reduce(
    (sum, row) => ({
      requests: sum.requests + row.requests,
      rateLimited: sum.rateLimited + row.rateLimited,
      skipped: sum.skipped + row.skipped,
      fallbackAnswers: sum.fallbackAnswers + row.fallbackAnswers,
      inputTokens: sum.inputTokens + row.inputTokens,
      outputTokens: sum.outputTokens + row.outputTokens,
    }),
    {
      requests: 0,
      rateLimited: 0,
      skipped: 0,
      fallbackAnswers: 0,
      inputTokens: 0,
      outputTokens: 0,
    },
  )
  const days = [...new Set(report.models.map((row) => row.day))].sort()
  const columns = days.map((day) => {
    const rows = report.models.filter((row) => row.day === day)
    const add = (pick: (row: (typeof rows)[number]) => number) =>
      rows.reduce((sum, row) => sum + pick(row), 0)
    return {
      key: day,
      label: dayName(day),
      axisLabel: dayName(day),
      values: [
        add((row) => row.ok),
        add((row) => row.rateLimited),
        add((row) => row.skipped),
        add((row) => row.failed),
      ],
    }
  })

  return (
    <>
      <div className="tiles">
        <Tile
          label="Model requests"
          value={compactNumber(totals.requests)}
          note="retries included"
        />
        <Tile label="429 rate limited" value={compactNumber(totals.rateLimited)} />
        <Tile label="Skipped while resting" value={compactNumber(totals.skipped)} />
        <Tile label="Fallback answers" value={compactNumber(totals.fallbackAnswers)} />
        <Tile label="Tokens in" value={compactNumber(totals.inputTokens)} />
        <Tile label="Tokens out" value={compactNumber(totals.outputTokens)} />
      </div>
      <div className="cards">
        <Card
          title="Model calls per day by result"
          note="Days in UTC"
          aside={<Legend series={RESULT_SERIES} />}
          wide
        >
          <StackedColumns
            series={RESULT_SERIES}
            columns={columns}
            label="Model calls per day by result"
            empty="No model calls in this range."
            height={240}
          />
        </Card>
        <QuotaCard report={report} />
        <Card title="Per model" wide>
          {report.modelTotals.length === 0 ? (
            <p className="app__muted">No model calls in this range.</p>
          ) : (
            <div className="data-table__scroll">
              <table className="data-table">
                <thead>
                  <tr>
                    <th scope="col">Model</th>
                    <th scope="col">Purpose</th>
                    <th scope="col" className="num">
                      Requests
                    </th>
                    <th scope="col" className="num">
                      ok
                    </th>
                    <th scope="col" className="num">
                      429
                    </th>
                    <th scope="col" className="num">
                      Skipped
                    </th>
                    <th scope="col" className="num">
                      Other failures
                    </th>
                    <th scope="col" className="num">
                      Fallback answers
                    </th>
                    <th scope="col" className="num">
                      Average (ok)
                    </th>
                    <th scope="col" className="num">
                      95th pct. (ok)
                    </th>
                    <th scope="col" className="num">
                      Tokens in / out
                    </th>
                  </tr>
                </thead>
                <tbody>
                  {report.modelTotals.map((row) => (
                    <tr key={`${row.model} ${row.purpose}`}>
                      <td>{row.model}</td>
                      <td>{PURPOSE_NAMES[row.purpose] ?? row.purpose}</td>
                      <td className="num">{number(row.requests)}</td>
                      <td className="num">{number(row.ok)}</td>
                      <td className="num">{number(row.rateLimited)}</td>
                      <td className="num">{number(row.skipped)}</td>
                      <td className="num">{number(row.failed)}</td>
                      <td className="num">{number(row.fallbackAnswers)}</td>
                      <td className="num">{duration(row.averageMs)}</td>
                      <td className="num">{duration(row.p95Ms)}</td>
                      <td className="num">
                        {number(row.inputTokens)} / {number(row.outputTokens)}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </Card>
        <Card title="Per day and model" note="Days in UTC" wide>
          {report.models.length === 0 ? (
            <p className="app__muted">No model calls in this range.</p>
          ) : (
            <div className="data-table__scroll">
              <table className="data-table">
                <thead>
                  <tr>
                    <th scope="col">Day</th>
                    <th scope="col">Model</th>
                    <th scope="col">Purpose</th>
                    <th scope="col" className="num">
                      Requests
                    </th>
                    <th scope="col" className="num">
                      ok
                    </th>
                    <th scope="col" className="num">
                      429
                    </th>
                    <th scope="col" className="num">
                      Skipped
                    </th>
                    <th scope="col" className="num">
                      Other failures
                    </th>
                    <th scope="col" className="num">
                      Fallback answers
                    </th>
                    <th scope="col" className="num">
                      Tokens in / out
                    </th>
                  </tr>
                </thead>
                <tbody>
                  {[...report.models].reverse().map((row) => (
                    <tr key={`${row.day} ${row.model} ${row.purpose}`}>
                      <td>{dayName(row.day)}</td>
                      <td>{row.model}</td>
                      <td>{PURPOSE_NAMES[row.purpose] ?? row.purpose}</td>
                      <td className="num">{number(row.requests)}</td>
                      <td className="num">{number(row.ok)}</td>
                      <td className="num">{number(row.rateLimited)}</td>
                      <td className="num">{number(row.skipped)}</td>
                      <td className="num">{number(row.failed)}</td>
                      <td className="num">{number(row.fallbackAnswers)}</td>
                      <td className="num">
                        {number(row.inputTokens)} / {number(row.outputTokens)}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </Card>
      </div>
    </>
  )
}
