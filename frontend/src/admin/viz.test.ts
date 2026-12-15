import { describe, expect, it } from 'vitest'

import { bucketName, compactNumber, duration, rate } from './format.ts'
import { meterLevel, niceTicks } from './viz.ts'

describe('niceTicks', () => {
  it.each([
    [0, [0, 1]],
    [3, [0, 1, 2, 3]],
    [10, [0, 5, 10]],
    [19, [0, 5, 10, 15, 20]],
    [137, [0, 50, 100, 150]],
    [1000, [0, 250, 500, 750, 1000]],
  ])('gives whole, round ticks up to %i', (max, ticks) => {
    expect(niceTicks(max)).toEqual(ticks)
  })
})

describe('meterLevel', () => {
  it.each([
    [15, 'normal'],
    [16, 'warning'],
    [20, 'critical'],
    [23, 'critical'],
  ])('names %i of 20 requests %s', (used, level) => {
    expect(meterLevel(used, 20)).toBe(level)
  })
})

describe('formats', () => {
  it('writes times, rates and large numbers briefly', () => {
    expect(duration(null)).toBe('–')
    expect(duration(41.4)).toBe('41 ms')
    expect(duration(2900)).toBe('2.9 s')
    expect(rate(0.3333)).toBe('33 %')
    expect(rate(null)).toBe('–')
    expect(compactNumber(9999)).toBe('9,999')
    expect(compactNumber(236_400)).toBe('236.4k')
  })

  it('names day and hour buckets in UTC', () => {
    expect(bucketName('2026-12-13T00:00:00+00:00', 'day')).toBe('13 Dec')
    expect(bucketName('2026-12-13T14:00:00+00:00', 'hour')).toBe('13 Dec 14:00')
    expect(bucketName('2026-12-13T14:00:00+00:00', 'hour', true)).toBe('14:00')
  })
})
