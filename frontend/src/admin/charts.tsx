/**
 * Small charts for the admin page, drawn as SVG and HTML: no chart library.
 *
 * Colours come from the validated categorical slots in styles.css (--viz-1 to --viz-7), assigned
 * in a fixed order. Every chart has a legend or names next to its marks, a tooltip on hover and
 * focus, and a table view on the page, so no value depends on colour or hovering alone.
 */
import { TriangleExclamationPoint } from 'lucide-react'
import { useEffect, useRef, useState, type RefObject } from 'react'

import { STEPS, STEP_NAMES, duration, number } from './format.ts'
import { STEP_COLORS, meterLevel, niceTicks, type MeterLevel } from './viz.ts'

export interface Series {
  readonly name: string
  readonly color: string
}

export interface Column {
  readonly key: string
  /** Full name for the tooltip, short one for the axis. */
  readonly label: string
  readonly axisLabel: string
  readonly values: readonly number[]
}

const FALLBACK_WIDTH = 720

/** The rendered width of an element, kept up to date while the page resizes. */
function useWidth<T extends Element>(): [RefObject<T | null>, number] {
  const ref = useRef<T>(null)
  const [width, setWidth] = useState(FALLBACK_WIDTH)
  useEffect(() => {
    const element = ref.current
    if (element === null || typeof ResizeObserver === 'undefined') {
      return
    }
    const observer = new ResizeObserver(([entry]) => {
      if (entry !== undefined && entry.contentRect.width > 0) {
        setWidth(entry.contentRect.width)
      }
    })
    observer.observe(element)
    return () => {
      observer.disconnect()
    }
  }, [])
  return [ref, width]
}

/** A column with a 4px rounded top and a square base. */
function columnPath(x: number, y: number, width: number, height: number, rounded: boolean): string {
  const r = rounded ? Math.min(4, width / 2, height) : 0
  return [
    `M${String(x)},${String(y + height)}`,
    `V${String(y + r)}`,
    r > 0 ? `Q${String(x)},${String(y)} ${String(x + r)},${String(y)}` : '',
    `H${String(x + width - r)}`,
    r > 0 ? `Q${String(x + width)},${String(y)} ${String(x + width)},${String(y + r)}` : '',
    `V${String(y + height)}`,
    'Z',
  ].join(' ')
}

export function Legend({ series }: { series: readonly Series[] }) {
  return (
    <ul className="viz-legend">
      {series.map((item) => (
        <li key={item.name}>
          <span className="viz-legend__swatch" style={{ background: item.color }} aria-hidden />
          {item.name}
        </li>
      ))}
    </ul>
  )
}

const MARGIN = { top: 22, right: 8, bottom: 26, left: 44 }
const GAP = 2
const MAX_BAR = 32

/**
 * Columns over time, each split into its series; hover or focus a column for its values. The
 * latest column with questions carries its total. The legend sits in the card's head.
 */
export function StackedColumns({
  series,
  columns,
  label,
  empty,
  height = 220,
}: {
  series: readonly Series[]
  columns: readonly Column[]
  label: string
  empty: string
  height?: number
}) {
  const [ref, width] = useWidth<HTMLDivElement>()
  const [active, setActive] = useState<number | null>(null)
  const totals = columns.map((column) => column.values.reduce((sum, value) => sum + value, 0))
  const ticks = niceTicks(Math.max(0, ...totals))
  const top = ticks[ticks.length - 1] ?? 1
  const plotWidth = Math.max(width - MARGIN.left - MARGIN.right, 40)
  const plotHeight = height - MARGIN.top - MARGIN.bottom
  const band = plotWidth / Math.max(columns.length, 1)
  const barWidth = Math.max(1, Math.min(MAX_BAR, band * 0.7))
  const latest = totals.reduce((found, total, index) => (total > 0 ? index : found), -1)
  const labelEvery = Math.max(
    1,
    Math.ceil(columns.length / Math.max(1, Math.floor(plotWidth / 64))),
  )
  const y = (value: number) => MARGIN.top + plotHeight - (value / top) * plotHeight
  const shown = active === null ? null : columns[active]

  return (
    <div className="viz" ref={ref}>
      {totals.every((total) => total === 0) ? (
        <p className="app__muted viz__empty">{empty}</p>
      ) : (
        <div className="viz__plot">
          <svg width={width} height={height} role="img" aria-label={label}>
            {ticks.map((tick) => (
              <g key={tick}>
                <line
                  className={tick === 0 ? 'viz__baseline' : 'viz__grid'}
                  x1={MARGIN.left}
                  x2={MARGIN.left + plotWidth}
                  y1={y(tick)}
                  y2={y(tick)}
                />
                <text className="viz__tick" x={MARGIN.left - 8} y={y(tick)} dy="0.32em">
                  {number(tick)}
                </text>
              </g>
            ))}
            {columns.map((column, index) => {
              const x = MARGIN.left + index * band + (band - barWidth) / 2
              let base = 0
              const last = column.values.reduce(
                (found, value, part) => (value > 0 ? part : found),
                -1,
              )
              const parts = column.values.map((value, part) => {
                if (value <= 0) {
                  return null
                }
                const yTop = y(base + value)
                const yBottom = y(base)
                base += value
                // A 2px surface gap between parts: each part gives up the top 2px it shares.
                const partHeight = Math.max(yBottom - yTop - (part === last ? 0 : GAP), 0.5)
                const offset = part === last ? 0 : GAP
                return (
                  <path
                    key={series[part]?.name ?? part}
                    d={columnPath(x, yTop + offset, barWidth, partHeight, part === last)}
                    fill={series[part]?.color}
                  />
                )
              })
              const summary = column.values
                .map((value, part) => `${series[part]?.name ?? ''} ${number(value)}`)
                .join(', ')
              return (
                <g
                  key={column.key}
                  className={
                    active === null || active === index
                      ? 'viz__column'
                      : 'viz__column viz__column--dim'
                  }
                  tabIndex={0}
                  role="img"
                  aria-label={`${column.label}: ${summary}`}
                  onPointerEnter={() => {
                    setActive(index)
                  }}
                  onPointerLeave={() => {
                    setActive(null)
                  }}
                  onFocus={() => {
                    setActive(index)
                  }}
                  onBlur={() => {
                    setActive(null)
                  }}
                >
                  <rect
                    className="viz__hit"
                    x={MARGIN.left + index * band}
                    y={MARGIN.top}
                    width={band}
                    height={plotHeight}
                  />
                  {parts}
                  {index === latest && (
                    <text className="viz__total" x={x + barWidth / 2} y={y(totals[index] ?? 0) - 8}>
                      {number(totals[index] ?? 0)}
                    </text>
                  )}
                  {index % labelEvery === 0 && (
                    <text className="viz__tick viz__tick--x" x={x + barWidth / 2} y={height - 8}>
                      {column.axisLabel}
                    </text>
                  )}
                </g>
              )
            })}
          </svg>
          {shown !== undefined && shown !== null && active !== null && (
            <div
              className="viz-tooltip"
              style={{
                left: Math.min(
                  Math.max(MARGIN.left + (active + 0.5) * band, 90),
                  Math.max(width - 90, 90),
                ),
              }}
              role="status"
            >
              <p className="viz-tooltip__title">{shown.label}</p>
              <ul>
                {shown.values.map((value, part) => (
                  <li key={series[part]?.name ?? part}>
                    <span
                      className="viz-tooltip__key"
                      style={{ background: series[part]?.color }}
                      aria-hidden
                    />
                    <strong>{number(value)}</strong> {series[part]?.name}
                  </li>
                ))}
              </ul>
            </div>
          )}
        </div>
      )}
    </div>
  )
}

const LEVEL_NAMES: Record<MeterLevel, string> = {
  normal: '',
  warning: 'Near the limit',
  critical: 'Limit reached',
}

/** Requests against a daily limit; the state is named in words, not only in colour. */
export function Meter({ name, used, limit }: { name: string; used: number; limit: number | null }) {
  if (limit === null) {
    return (
      <li className="meter">
        <div className="meter__head">
          <span className="meter__name">{name}</span>
          <span className="meter__value">{number(used)} requests</span>
        </div>
        <p className="meter__note">No daily limit set</p>
      </li>
    )
  }
  const level = meterLevel(used, limit)
  return (
    <li className={`meter meter--${level}`}>
      <div className="meter__head">
        <span className="meter__name">{name}</span>
        {level !== 'normal' && (
          <span className={`pill pill--${level}`}>
            <TriangleExclamationPoint size={12} aria-hidden />
            {LEVEL_NAMES[level]}
          </span>
        )}
        <span className="meter__value">
          {number(used)} of {number(limit)}
        </span>
      </div>
      <span
        className="meter__track"
        role="meter"
        aria-label={`${name} requests today`}
        aria-valuemin={0}
        aria-valuemax={limit}
        aria-valuenow={Math.min(used, limit)}
      >
        <span
          className="meter__fill"
          style={{ width: `${String(Math.min(used / Math.max(limit, 1), 1) * 100)}%` }}
        />
      </span>
    </li>
  )
}

/** A value with a bar against the largest of its column, for tables. */
export function InlineBar({
  value,
  max,
  text,
}: {
  value: number | null
  max: number
  text: string
}) {
  return (
    <span className="inline-bar">
      <span className="inline-bar__track" aria-hidden="true">
        {value !== null && max > 0 && (
          <span
            className="inline-bar__fill"
            style={{ width: `${String(Math.max((value / max) * 100, 1))}%` }}
          />
        )}
      </span>
      <span className="inline-bar__value">{text}</span>
    </span>
  )
}

/** One question's steps as one whole split into parts, in workflow order. */
export function StepBar({
  stepsMs,
  tall = false,
}: {
  stepsMs: Readonly<Record<string, number>>
  tall?: boolean
}) {
  const parts = STEPS.filter((step) => (stepsMs[step] ?? 0) > 0)
  const whole = parts.reduce((sum, step) => sum + (stepsMs[step] ?? 0), 0)
  const describe = (step: string) => {
    const ms = stepsMs[step] ?? 0
    return `${STEP_NAMES[step] ?? step} ${duration(ms)} (${String(Math.round((ms / whole) * 100))} %)`
  }
  return (
    <div className={tall ? 'step-bar step-bar--tall' : 'step-bar'}>
      <div
        className="step-bar__parts"
        role="img"
        aria-label={`Steps: ${parts.map(describe).join(', ')}`}
      >
        {parts.map((step) => (
          <span
            key={step}
            className="step-bar__part"
            title={describe(step)}
            style={{
              flexGrow: stepsMs[step] ?? 0,
              background: STEP_COLORS[step],
            }}
          />
        ))}
      </div>
      {tall && (
        <ul className="viz-legend">
          {parts.map((step) => (
            <li key={step}>
              <span
                className="viz-legend__swatch"
                style={{ background: STEP_COLORS[step] }}
                aria-hidden
              />
              {STEP_NAMES[step] ?? step} <strong>{duration(stepsMs[step] ?? 0)}</strong>
            </li>
          ))}
        </ul>
      )}
    </div>
  )
}
