import { useEffect, useState } from 'react'

import {
  MetricsRequestError,
  PAGE_SIZES,
  SORTS,
  fetchQuestions,
  type Query,
  type QuestionPage,
  type Sort,
} from './api.ts'
import { SORT_NAMES, number } from './format.ts'
import { QuestionTable } from './QuestionTable.tsx'

type Loaded =
  | { readonly key: string; readonly page: QuestionPage }
  | { readonly key: string; readonly problem: string }

/** Every question the filters select, page by page; the page resets when the filters change. */
export function QuestionsTab({
  query,
  refresh,
  onSessionChanged,
}: {
  query: Query
  refresh: number
  onSessionChanged: () => void
}) {
  const [sort, setSort] = useState<Sort>('newest')
  const [page, setPage] = useState(1)
  const [pageSize, setPageSize] = useState<number>(PAGE_SIZES[0])
  const [loaded, setLoaded] = useState<Loaded | null>(null)
  const key = JSON.stringify({ query, sort, page, pageSize, refresh })

  useEffect(() => {
    const controller = new AbortController()
    fetchQuestions({ ...query, sort, page, pageSize }, controller.signal).then(
      (found) => {
        if (!controller.signal.aborted) {
          setLoaded({ key, page: found })
        }
      },
      (error: unknown) => {
        if (controller.signal.aborted) {
          return
        }
        if (error instanceof MetricsRequestError && error.status === 401) {
          onSessionChanged()
          return
        }
        setLoaded({ key, problem: 'The questions could not be loaded. Please try again.' })
      },
    )
    return () => {
      controller.abort()
    }
  }, [key, query, sort, page, pageSize, onSessionChanged])

  const current = loaded !== null && 'page' in loaded ? loaded.page : null
  const pages = current === null ? 1 : Math.max(1, Math.ceil(current.total / current.pageSize))
  const first =
    current === null || current.total === 0 ? 0 : (current.page - 1) * current.pageSize + 1
  const last = current === null ? 0 : Math.min(current.page * current.pageSize, current.total)

  return (
    <section className="card card--wide" aria-busy={loaded?.key !== key}>
      <div className="toolbar">
        <label className="field">
          <span className="field__label">Sort</span>
          <select
            value={sort}
            onChange={(event) => {
              setSort(event.target.value as Sort)
              setPage(1)
            }}
          >
            {SORTS.map((choice) => (
              <option key={choice} value={choice}>
                {SORT_NAMES[choice]}
              </option>
            ))}
          </select>
        </label>
        <label className="field">
          <span className="field__label">Per page</span>
          <select
            value={pageSize}
            onChange={(event) => {
              setPageSize(Number(event.target.value))
              setPage(1)
            }}
          >
            {PAGE_SIZES.map((size) => (
              <option key={size} value={size}>
                {size}
              </option>
            ))}
          </select>
        </label>
      </div>

      {loaded !== null && 'problem' in loaded && (
        <p className="app__alert" role="alert">
          {loaded.problem}
        </p>
      )}
      {loaded === null && <p className="app__muted">Loading the questions…</p>}
      {current !== null && (
        <div className={loaded?.key === key ? undefined : 'is-refreshing'}>
          <QuestionTable questions={current.items} empty="No questions match these filters." />
          <nav className="pager" aria-label="Pages">
            <span className="app__muted">
              {current.total === 0
                ? 'No questions'
                : `${number(first)}–${number(last)} of ${number(current.total)} questions`}
            </span>
            <button
              type="button"
              className="button button--secondary"
              disabled={page <= 1}
              onClick={() => {
                setPage(page - 1)
              }}
            >
              Previous
            </button>
            <span>
              Page {number(Math.min(page, pages))} of {number(pages)}
            </span>
            <button
              type="button"
              className="button button--secondary"
              disabled={page >= pages}
              onClick={() => {
                setPage(page + 1)
              }}
            >
              Next
            </button>
          </nav>
        </div>
      )}
    </section>
  )
}
