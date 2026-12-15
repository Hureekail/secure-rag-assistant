/** Colours and scales shared by the admin page's charts and tables. */
import { STEPS } from './format.ts'

/** Validated categorical slots (styles.css, --viz-1 to --viz-7), in a fixed order. */
export const OUTCOME_COLORS: Readonly<Record<string, string>> = {
  answered: 'var(--viz-1)',
  no_answer: 'var(--viz-2)',
  blocked: 'var(--viz-3)',
  // Failed questions got no reply: a neutral grey rather than a series colour.
  failed: 'var(--viz-failed)',
}

export const STEP_COLORS: Readonly<Record<string, string>> = Object.fromEntries(
  STEPS.map((step, index) => [step, `var(--viz-${String(index + 1)})`]),
)

/**
 * A clean axis maximum and its ticks: 0, 5, 10, 15, 20 rather than 0, 4.5, 9 ...
 * The charts count questions and requests, so a step is never less than one.
 */
export function niceTicks(max: number, count = 4): number[] {
  if (max <= 0) {
    return [0, 1]
  }
  const rough = max / count
  const magnitude = 10 ** Math.floor(Math.log10(rough))
  // 2.5 makes whole steps only from 25 upwards.
  const steps = magnitude >= 10 ? [1, 2, 2.5, 5, 10] : [1, 2, 5, 10]
  const step = Math.max(1, (steps.find((m) => m * magnitude >= rough) ?? 10) * magnitude)
  const ticks: number[] = []
  for (let value = 0; value < max + step; value += step) {
    ticks.push(Math.round(value * 1000) / 1000)
  }
  return ticks
}

export type MeterLevel = 'normal' | 'warning' | 'critical'

export function meterLevel(used: number, limit: number): MeterLevel {
  if (used >= limit) {
    return 'critical'
  }
  return used >= limit * 0.8 ? 'warning' : 'normal'
}
