import { ThumbsDown, ThumbsUp } from 'lucide-react'

import { useShell } from '../layout/shell.ts'
import type { Ratings, Report } from './api.ts'
import { Card, QuotaCard, Tile } from './cards.tsx'
import { InlineBar, Legend, StackedColumns, type Series } from './charts.tsx'
import {
  OUTCOME_NAMES,
  RANGE_NAMES,
  STEP_NAMES,
  bucketName,
  compactNumber,
  duration,
  number,
  rate,
} from './format.ts'
import { OutcomeLabel, QuestionTable } from './QuestionTable.tsx'
import { OUTCOME_COLORS } from './viz.ts'

const OUTCOME_SERIES: readonly Series[] = [
  { name: 'Answered', color: OUTCOME_COLORS.answered ?? '' },
  { name: 'I don’t know', color: OUTCOME_COLORS.no_answer ?? '' },
  { name: 'Blocked', color: OUTCOME_COLORS.blocked ?? '' },
  { name: 'Failed', color: OUTCOME_COLORS.failed ?? '' },
]

export function Overview({ report }: { report: Report }) {
  const { summary } = report
  const replies = summary.answered + summary.noAnswer + summary.blocked
  const total = report.steps.find((step) => step.step === 'total')
  const period = report.bucket === 'hour' ? 'hour' : 'day'
  const range = RANGE_NAMES[report.days] ?? `${String(report.days)} days`

  return (
    <div className="stack">
      <div className="tiles">
        <Tile
          label="Questions"
          value={compactNumber(summary.questions)}
          note={`in the last ${range}`}
        />
        <Tile
          label="Answered"
          value={compactNumber(summary.answered)}
          note={
            summary.questions > 0
              ? `${rate(summary.answered / summary.questions)} of questions`
              : undefined
          }
        />
        <Tile
          label="“I don’t know” rate"
          value={rate(summary.iDontKnowRate)}
          note={`${number(summary.noAnswer + summary.blocked)} of ${number(replies)} replies`}
        />
        <Tile label="Failed" value={compactNumber(summary.failed)} note="no reply sent" />
        <Tile label="Average time" value={duration(total?.averageMs ?? null)} note="per question" />
        <Tile
          label="95th percentile"
          value={duration(total?.p95Ms ?? null)}
          note="95 of 100 came faster"
        />
        <Tile
          label="Tokens in"
          value={compactNumber(summary.inputTokens)}
          note={`${number(summary.outputTokens)} tokens out`}
        />
        <Tile
          label="Weak support"
          value={compactNumber(summary.weakSupport)}
          note={`${number(summary.weakSupport)} of ${number(summary.answered)} answers`}
        />
      </div>

      <Card
        title={`Questions per ${period}`}
        note={`By outcome, ${report.bucket === 'hour' ? 'hours' : 'days'} in UTC`}
        aside={<Legend series={OUTCOME_SERIES} />}
      >
        <StackedColumns
          series={OUTCOME_SERIES}
          label={`Questions per ${period} by outcome`}
          empty="No questions in this range."
          height={240}
          columns={report.timeline.map((bucket) => ({
            key: bucket.start,
            label: bucketName(bucket.start, report.bucket),
            axisLabel: bucketName(bucket.start, report.bucket, true),
            values: [bucket.answered, bucket.noAnswer, bucket.blocked, bucket.failed],
          }))}
        />
        <details className="table-view">
          <summary>Show as a table</summary>
          <div className="data-table__scroll">
            <table className="data-table">
              <thead>
                <tr>
                  <th scope="col">{report.bucket === 'hour' ? 'Hour (UTC)' : 'Day (UTC)'}</th>
                  {OUTCOME_SERIES.map((series) => (
                    <th key={series.name} scope="col" className="num">
                      {series.name}
                    </th>
                  ))}
                </tr>
              </thead>
              <tbody>
                {report.timeline
                  .filter((bucket) => bucket.questions > 0)
                  .map((bucket) => (
                    <tr key={bucket.start}>
                      <th scope="row">{bucketName(bucket.start, report.bucket)}</th>
                      <td className="num">{number(bucket.answered)}</td>
                      <td className="num">{number(bucket.noAnswer)}</td>
                      <td className="num">{number(bucket.blocked)}</td>
                      <td className="num">{number(bucket.failed)}</td>
                    </tr>
                  ))}
              </tbody>
            </table>
          </div>
        </details>
      </Card>

      <div className="cards">
        <div className="stack">
          <StepsCard report={report} />
          <RatingsCard ratings={report.ratings} />
        </div>
        <div className="stack">
          <QuotaCard report={report} />
          <ReasonsCard report={report} />
        </div>
      </div>

      <VenuesCard report={report} />

      <Card title="Slowest questions">
        <QuestionTable questions={report.slowest} empty="No questions in this range." />
      </Card>
    </div>
  )
}

/** Average and 95th percentile of each step, with the whole question below. */
function StepsCard({ report }: { report: Report }) {
  const { narrow } = useShell()
  const total = report.steps.find((step) => step.step === 'total')
  const steps = report.steps.filter((step) => step.step !== 'total')
  const longest = Math.max(0, ...steps.map((step) => step.averageMs ?? 0))
  return (
    <Card title="Time per step" note="Bars show the average">
      <div className="data-table__scroll">
        <table className="data-table data-table--compact">
          <thead>
            <tr>
              <th scope="col">Step</th>
              <th scope="col" className="num col-runs">
                Runs
              </th>
              <th scope="col">Average</th>
              <th scope="col" className="num">
                {narrow ? '95th' : '95th pct.'}
              </th>
            </tr>
          </thead>
          <tbody>
            {steps.map((step) => (
              <tr key={step.step}>
                <th scope="row">{STEP_NAMES[step.step] ?? step.step}</th>
                <td className="num secondary col-runs">{number(step.runs)}</td>
                <td>
                  <InlineBar value={step.averageMs} max={longest} text={duration(step.averageMs)} />
                </td>
                <td className="num secondary">{duration(step.p95Ms)}</td>
              </tr>
            ))}
          </tbody>
          {total !== undefined && (
            <tfoot>
              <tr>
                <th scope="row">{STEP_NAMES.total}</th>
                <td className="num col-runs">{number(total.runs)}</td>
                <td className="num">{duration(total.averageMs)}</td>
                <td className="num">{duration(total.p95Ms)}</td>
              </tr>
            </tfoot>
          )}
        </table>
      </div>
    </Card>
  )
}

/** How users rated the answers in the range (ADR-0024); counts only, never who rated. */
function RatingsCard({ ratings }: { ratings: Ratings }) {
  const rated = ratings.helpful + ratings.notHelpful
  return (
    <Card title="Answer ratings" note="Thumbs up or down under the answers">
      {rated === 0 ? (
        <p className="app__muted">No answers rated in this range.</p>
      ) : (
        <>
          <dl className="figures">
            <div>
              <dt>Helpful</dt>
              <dd>
                <ThumbsUp size={16} aria-hidden />
                {number(ratings.helpful)}
              </dd>
            </div>
            <div>
              <dt>Not helpful</dt>
              <dd>
                <ThumbsDown size={16} aria-hidden />
                {number(ratings.notHelpful)}
              </dd>
            </div>
            <div>
              <dt>Helpful share</dt>
              <dd>{rate(ratings.helpful / rated)}</dd>
            </div>
          </dl>
          <p className="card__foot">
            {number(rated)} of {number(ratings.answers)} answers rated
          </p>
        </>
      )}
    </Card>
  )
}

function reasonKey(reason: Report['reasons'][number]): string {
  return `${reason.outcome} ${reason.reason ?? ''}`
}

function ReasonsCard({ report }: { report: Report }) {
  const { narrow } = useShell()
  return (
    <Card title="Why questions were blocked or failed">
      {report.reasons.length === 0 ? (
        <p className="app__muted">None blocked or failed in this range.</p>
      ) : narrow ? (
        <ul className="row-list">
          {report.reasons.map((reason) => (
            <li key={reasonKey(reason)} className="reason-row">
              <OutcomeLabel outcome={reason.outcome} />
              <code>{reason.reason ?? 'unknown'}</code>
              <span>{number(reason.questions)}</span>
            </li>
          ))}
        </ul>
      ) : (
        <table className="data-table data-table--compact">
          <thead>
            <tr>
              <th scope="col">Outcome</th>
              <th scope="col">Reason</th>
              <th scope="col" className="num">
                Questions
              </th>
            </tr>
          </thead>
          <tbody>
            {report.reasons.map((reason) => (
              <tr key={reasonKey(reason)}>
                <th scope="row">
                  <OutcomeLabel outcome={reason.outcome} />
                </th>
                <td>
                  <code>{reason.reason ?? 'unknown'}</code>
                </td>
                <td className="num">{number(reason.questions)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
    </Card>
  )
}

function VenuesCard({ report }: { report: Report }) {
  const { narrow } = useShell()
  const idk = OUTCOME_NAMES.no_answer ?? 'I don’t know'
  return (
    <Card title="By venue" note="A question from a user of several venues counts for each of them.">
      {report.venues.length === 0 ? (
        <p className="app__muted">No questions in this range.</p>
      ) : narrow ? (
        <ul className="row-list">
          {report.venues.map((venue) => (
            <li key={venue.venue}>
              <div className="row-list__head">
                <span>Venue {venue.venue}</span>
                <span>
                  {number(venue.questions)} {venue.questions === 1 ? 'question' : 'questions'}
                </span>
              </div>
              <p className="row-list__note">
                {rate(venue.iDontKnowRate)} “{idk}” · {number(venue.failed)} failed ·{' '}
                {duration(venue.averageMs)} avg · {duration(venue.p95Ms)} p95
              </p>
            </li>
          ))}
        </ul>
      ) : (
        <div className="data-table__scroll">
          <table className="data-table data-table--compact">
            <thead>
              <tr>
                <th scope="col">Venue</th>
                <th scope="col" className="num">
                  Questions
                </th>
                <th scope="col" className="num">
                  “{idk}”
                </th>
                <th scope="col" className="num">
                  Failed
                </th>
                <th scope="col" className="num">
                  Average
                </th>
                <th scope="col" className="num">
                  95th pct.
                </th>
              </tr>
            </thead>
            <tbody>
              {report.venues.map((venue) => (
                <tr key={venue.venue}>
                  <th scope="row">Venue {venue.venue}</th>
                  <td className="num">{number(venue.questions)}</td>
                  <td className="num">{rate(venue.iDontKnowRate)}</td>
                  <td className="num">{number(venue.failed)}</td>
                  <td className="num">{duration(venue.averageMs)}</td>
                  <td className="num">{duration(venue.p95Ms)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </Card>
  )
}
