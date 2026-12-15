import { Download, RefreshCw } from 'lucide-react'
import { useEffect, useMemo, useState, type KeyboardEvent } from 'react'

import { useShell } from '../layout/shell.ts'
import { TopBar } from '../layout/TopBar.tsx'

import {
  MetricsRequestError,
  OUTCOMES,
  exportHref,
  fetchReport,
  type Query,
  type QuestionOutcome,
  type Report,
} from './api.ts'
import { RangeSwitch } from './cards.tsx'
import { AUTO_REFRESH_MS, OUTCOME_NAMES, time } from './format.ts'
import { ModelsTab } from './ModelsTab.tsx'
import { Overview } from './Overview.tsx'
import { QuestionsTab } from './QuestionsTab.tsx'

type Tab = 'overview' | 'questions' | 'models'
const TABS: readonly { id: Tab; name: string }[] = [
  { id: 'overview', name: 'Overview' },
  { id: 'questions', name: 'Questions' },
  { id: 'models', name: 'Models' },
]

type Loaded =
  | { readonly key: string; readonly report: Report }
  | { readonly key: string; readonly problem: string }

function problemText(error: unknown): string {
  if (error instanceof MetricsRequestError && error.status === 403) {
    return 'Your account may not see the metrics.'
  }
  return 'The metrics are not available right now. Please try again.'
}

/**
 * The admin page (ADR-0020): how long each step takes, how often users get "I don't know",
 * and how many model requests and tokens the questions use. Counts only, never who asked.
 */
export function Metrics({ onSessionChanged }: { onSessionChanged: () => void }) {
  const { narrow } = useShell()
  const [days, setDays] = useState<number>(7)
  const [venue, setVenue] = useState<string | null>(null)
  const [outcome, setOutcome] = useState<QuestionOutcome | null>(null)
  const [tab, setTab] = useState<Tab>('overview')
  const [autoRefresh, setAutoRefresh] = useState(false)
  const [refresh, setRefresh] = useState(0)
  const [loaded, setLoaded] = useState<Loaded | null>(null)
  const query: Query = useMemo(() => ({ days, venue, outcome }), [days, venue, outcome])
  const queryKey = JSON.stringify(query)
  const key = `${queryKey} ${String(refresh)}`

  useEffect(() => {
    const controller = new AbortController()
    fetchReport(query, controller.signal).then(
      (report) => {
        if (!controller.signal.aborted) {
          setLoaded({ key, report })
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
        setLoaded({ key, problem: problemText(error) })
      },
    )
    return () => {
      controller.abort()
    }
  }, [key, query, onSessionChanged])

  useEffect(() => {
    if (!autoRefresh) {
      return
    }
    const timer = setInterval(() => {
      setRefresh((count) => count + 1)
    }, AUTO_REFRESH_MS)
    return () => {
      clearInterval(timer)
    }
  }, [autoRefresh])

  const report = loaded !== null && 'report' in loaded ? loaded.report : null
  const stale = loaded?.key !== key
  const venues = [...new Set([...(report?.venuesSeen ?? []), ...(venue === null ? [] : [venue])])]

  function onTabKey(event: KeyboardEvent<HTMLButtonElement>) {
    const index = TABS.findIndex((item) => item.id === tab)
    const step = event.key === 'ArrowRight' ? 1 : event.key === 'ArrowLeft' ? -1 : 0
    if (step !== 0) {
      event.preventDefault()
      const next = TABS[(index + step + TABS.length) % TABS.length]
      if (next !== undefined) {
        setTab(next.id)
        document.getElementById(`metrics-tab-${next.id}`)?.focus()
      }
    }
  }

  const updated =
    report === null
      ? 'Loading…'
      : `Updated ${time(report.generatedAt)}${stale ? ' · refreshing…' : ''}`

  function refreshNow() {
    setRefresh((count) => count + 1)
  }

  const autoRefreshBox = (
    <label className="check">
      <input
        type="checkbox"
        checked={autoRefresh}
        onChange={(event) => {
          setAutoRefresh(event.target.checked)
        }}
      />
      {narrow ? 'Auto-refresh' : 'Auto-refresh every 30 s'}
    </label>
  )

  return (
    <>
      {narrow && (
        <TopBar title="Dashboard">
          <button
            type="button"
            className="icon-button icon-button--large"
            aria-label="Refresh"
            data-tip="Refresh"
            onClick={refreshNow}
          >
            <RefreshCw size={20} aria-hidden />
          </button>
          <a
            className="icon-button icon-button--large"
            href={exportHref(query)}
            download
            aria-label="Export CSV"
            data-tip="Export CSV"
            data-tip-align="end"
          >
            <Download size={20} aria-hidden />
          </a>
        </TopBar>
      )}
      <div className="page">
        <div className="page__inner">
          {narrow ? (
            <div className="page-meta">
              <span aria-live="polite">{updated}</span>
              {autoRefreshBox}
            </div>
          ) : (
            <header className="page-head">
              <div className="page-head__text">
                <h1>Dashboard</h1>
                <p className="page-head__sub">
                  How the assistant performs across all venues ·{' '}
                  <span aria-live="polite">{updated}</span>
                </p>
              </div>
              {autoRefreshBox}
              <button type="button" className="button button--secondary" onClick={refreshNow}>
                <RefreshCw size={16} aria-hidden />
                Refresh
              </button>
              <a className="button button--secondary" href={exportHref(query)} download>
                <Download size={16} aria-hidden />
                Export CSV
              </a>
            </header>
          )}

          <div className="filters" role="group" aria-label="Filters">
            <RangeSwitch days={days} onChange={setDays} />
            <label className="select-field">
              <span>Venue</span>
              <select
                value={venue ?? ''}
                onChange={(event) => {
                  setVenue(event.target.value === '' ? null : event.target.value)
                }}
              >
                <option value="">All venues</option>
                {venues.map((code) => (
                  <option key={code} value={code}>
                    Venue {code}
                  </option>
                ))}
              </select>
            </label>
            <label className="select-field">
              <span>Outcome</span>
              <select
                value={outcome ?? ''}
                onChange={(event) => {
                  const value = event.target.value
                  setOutcome(OUTCOMES.find((choice) => choice === value) ?? null)
                }}
              >
                <option value="">All outcomes</option>
                {OUTCOMES.map((choice) => (
                  <option key={choice} value={choice}>
                    {OUTCOME_NAMES[choice]}
                  </option>
                ))}
              </select>
            </label>
          </div>

          <div className="tabs" role="tablist" aria-label="Metrics views">
            {TABS.map((item) => (
              <button
                key={item.id}
                id={`metrics-tab-${item.id}`}
                type="button"
                role="tab"
                className="tabs__tab"
                aria-selected={tab === item.id}
                aria-controls={`metrics-panel-${item.id}`}
                tabIndex={tab === item.id ? 0 : -1}
                onClick={() => {
                  setTab(item.id)
                }}
                onKeyDown={onTabKey}
              >
                {item.name}
              </button>
            ))}
          </div>

          <div
            id={`metrics-panel-${tab}`}
            role="tabpanel"
            aria-labelledby={`metrics-tab-${tab}`}
            aria-busy={stale}
            className="metrics__panel"
          >
            {loaded !== null && 'problem' in loaded && (
              <div className="metrics__problem">
                <p className="app__alert" role="alert">
                  {loaded.problem}
                </p>
                <button type="button" className="button button--secondary" onClick={refreshNow}>
                  Try again
                </button>
              </div>
            )}
            {tab === 'questions' ? (
              <QuestionsTab
                key={queryKey}
                query={query}
                refresh={refresh}
                onSessionChanged={onSessionChanged}
              />
            ) : report === null ? (
              loaded === null && <p className="app__muted">Loading the metrics…</p>
            ) : (
              // While new numbers load, the old ones stay in place, dimmed.
              <div className={stale ? 'is-refreshing' : undefined}>
                {tab === 'overview' ? <Overview report={report} /> : <ModelsTab report={report} />}
              </div>
            )}
          </div>
        </div>
      </div>
    </>
  )
}
