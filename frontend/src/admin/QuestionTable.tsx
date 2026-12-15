import { Fragment, useState } from 'react'

import type { ModelCall, Question } from './api.ts'
import { StepBar } from './charts.tsx'
import { OUTCOME_NAMES, PURPOSE_NAMES, callName, duration, number, time } from './format.ts'
import { OUTCOME_COLORS } from './viz.ts'

export function OutcomeLabel({ outcome, reason }: { outcome: string; reason?: string | null }) {
  return (
    <span className="outcome">
      <span className="outcome__dot" style={{ background: OUTCOME_COLORS[outcome] }} aria-hidden />
      {OUTCOME_NAMES[outcome] ?? outcome}
      {reason !== undefined && reason !== null && <span className="app__muted"> · {reason}</span>}
    </span>
  )
}

function callSummary(calls: readonly ModelCall[]): string {
  const requests = calls.reduce((sum, call) => sum + call.attempts, 0)
  const parts = [`${String(requests)} ${requests === 1 ? 'request' : 'requests'}`]
  const limited = calls.filter((call) => call.outcome === 'rate_limited').length
  const skipped = calls.filter((call) => call.outcome === 'skipped').length
  if (limited > 0) {
    parts.push(`${String(limited)}× 429`)
  }
  if (skipped > 0) {
    parts.push(`${String(skipped)} skipped`)
  }
  if (calls.some((call) => call.fallback && call.outcome === 'ok')) {
    parts.push('fallback answered')
  }
  return parts.join(' · ')
}

function Detail({ question }: { question: Question }) {
  return (
    <div className="question-detail">
      <div className="question-detail__facts">
        <dl className="facts">
          <dt>Asked</dt>
          <dd>{time(question.createdAt)}</dd>
          <dt>Venues</dt>
          <dd>{question.venues.join(', ') || '–'}</dd>
          <dt>Outcome</dt>
          <dd>
            <OutcomeLabel outcome={question.outcome} reason={question.reason} />
          </dd>
          <dt>Passages found</dt>
          <dd>{number(question.passages)}</dd>
          <dt>Lookup</dt>
          <dd>{question.tool ?? 'none'}</dd>
          <dt>Total</dt>
          <dd>{duration(question.totalMs)}</dd>
          <dt>Tokens</dt>
          <dd>
            {number(question.inputTokens)} in, {number(question.outputTokens)} out
          </dd>
          <dt>Support</dt>
          <dd>
            {question.support === null ? 'not scored' : question.support.toFixed(2)}
            {question.weakSupport && (
              <>
                {' '}
                <span className="tag tag--warning">
                  <span aria-hidden="true">⚠ </span>weak
                </span>
              </>
            )}
          </dd>
        </dl>
      </div>
      <div className="question-detail__steps">
        <h4>Steps</h4>
        {Object.keys(question.stepsMs).length > 0 ? (
          <StepBar stepsMs={question.stepsMs} tall />
        ) : (
          <p className="app__muted">No step was timed.</p>
        )}
        <h4>Model calls, in order</h4>
        {question.calls.length === 0 ? (
          <p className="app__muted">No model was called.</p>
        ) : (
          <table className="data-table data-table--compact">
            <thead>
              <tr>
                <th scope="col">#</th>
                <th scope="col">Purpose</th>
                <th scope="col">Model</th>
                <th scope="col">Result</th>
                <th scope="col" className="num">
                  Tries
                </th>
                <th scope="col" className="num">
                  Time
                </th>
                <th scope="col" className="num">
                  Tokens in / out
                </th>
              </tr>
            </thead>
            <tbody>
              {question.calls.map((call, index) => (
                <tr key={index}>
                  <td>{index + 1}</td>
                  <td>{PURPOSE_NAMES[call.purpose] ?? call.purpose}</td>
                  <td>
                    {call.model}
                    {call.fallback && (
                      <>
                        {' '}
                        <span className="tag">fallback</span>
                      </>
                    )}
                  </td>
                  <td>{callName(call.outcome)}</td>
                  <td className="num">{number(call.attempts)}</td>
                  <td className="num">{duration(call.durationMs)}</td>
                  <td className="num">
                    {number(call.inputTokens)} / {number(call.outputTokens)}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </div>
    </div>
  )
}

/** Questions with their outcome, time, steps and model calls; a row opens its details. */
export function QuestionTable({
  questions,
  empty,
}: {
  questions: readonly Question[]
  empty: string
}) {
  const [open, setOpen] = useState<string | null>(null)
  if (questions.length === 0) {
    return <p className="app__muted">{empty}</p>
  }
  return (
    <div className="data-table__scroll">
      <table className="data-table data-table--questions">
        <thead>
          <tr>
            <th scope="col">Asked</th>
            <th scope="col">Venues</th>
            <th scope="col">Outcome</th>
            <th scope="col" className="num">
              Total
            </th>
            <th scope="col" className="data-table__steps">
              Steps
            </th>
            <th scope="col">Model requests</th>
            <th scope="col" className="num">
              Tokens in / out
            </th>
          </tr>
        </thead>
        <tbody>
          {questions.map((question) => {
            const expanded = open === question.id
            return (
              <Fragment key={question.id}>
                <tr className={expanded ? 'data-table__row--open' : undefined}>
                  <td>
                    <button
                      type="button"
                      className="link-button"
                      aria-expanded={expanded}
                      aria-label={`Details of the question asked ${time(question.createdAt)}`}
                      onClick={() => {
                        setOpen(expanded ? null : question.id)
                      }}
                    >
                      <span aria-hidden className="link-button__chevron">
                        {expanded ? '▾' : '▸'}
                      </span>
                      {time(question.createdAt)}
                    </button>
                  </td>
                  <td>{question.venues.join(', ')}</td>
                  <td>
                    <OutcomeLabel outcome={question.outcome} reason={question.reason} />
                  </td>
                  <td className="num">{duration(question.totalMs)}</td>
                  <td className="data-table__steps">
                    <StepBar stepsMs={question.stepsMs} />
                  </td>
                  <td>{callSummary(question.calls)}</td>
                  <td className="num">
                    {number(question.inputTokens)} / {number(question.outputTokens)}
                  </td>
                </tr>
                {expanded && (
                  <tr className="data-table__detail">
                    <td colSpan={7}>
                      <Detail question={question} />
                    </td>
                  </tr>
                )}
              </Fragment>
            )
          })}
        </tbody>
      </table>
    </div>
  )
}
