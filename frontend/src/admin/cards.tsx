import { useId, type ReactNode } from 'react'

import { REPORT_DAYS, type Report } from './api.ts'
import { Meter } from './charts.tsx'
import { RANGE_NAMES } from './format.ts'

/** One headline number, with a short note under it. */
export function Tile({
  label,
  value,
  note,
}: {
  label: string
  value: string
  note?: string | undefined
}) {
  return (
    <div className="tile" role="group" aria-label={label}>
      <p className="tile__label">{label}</p>
      <p className="tile__value">{value}</p>
      {note !== undefined && <p className="tile__note">{note}</p>}
    </div>
  )
}

/** A titled card; ``aside`` sits at the right of its head, such as a chart's legend. */
export function Card({
  title,
  note,
  aside,
  children,
  wide = false,
}: {
  title: string
  note?: string
  aside?: ReactNode
  children: ReactNode
  wide?: boolean
}) {
  const titleId = useId()
  return (
    <section className={wide ? 'card card--wide' : 'card'} aria-labelledby={titleId}>
      <div className="card__head">
        <div className="card__titles">
          <h2 id={titleId} className="card__title">
            {title}
          </h2>
          {note !== undefined && <p className="card__note">{note}</p>}
        </div>
        {aside}
      </div>
      {children}
    </section>
  )
}

export function QuotaCard({ report }: { report: Report }) {
  return (
    <Card
      title="Model requests today"
      note="The free tier counts requests per day from midnight Pacific time, for the whole deployment."
    >
      {report.quotaDay.length === 0 ? (
        <p className="app__muted">No model requests yet today.</p>
      ) : (
        <ul className="meters">
          {report.quotaDay.map((use) => (
            <Meter key={use.model} name={use.model} used={use.requests} limit={use.limit} />
          ))}
        </ul>
      )}
    </Card>
  )
}

/** The report's range: the last 24 hours, 7, 30 or 90 days. */
export function RangeSwitch({
  days,
  onChange,
}: {
  days: number
  onChange: (days: number) => void
}) {
  return (
    <div className="segmented" role="group" aria-label="Range">
      {REPORT_DAYS.map((choice) => (
        <button
          key={choice}
          type="button"
          className="segmented__item"
          aria-pressed={choice === days}
          onClick={() => {
            onChange(choice)
          }}
        >
          {RANGE_NAMES[choice] ?? `${String(choice)} days`}
        </button>
      ))}
    </div>
  )
}
