import { describe, expect, it } from 'vitest'

import type { DocumentSource, LookupSource } from './api.ts'
import { citedSources, excerptItems, excerptPage, groupParts } from './excerpts.ts'

const KLIMA: DocumentSource = {
  kind: 'document',
  id: 'S1',
  title: 'Klimavorgaben',
  pages: [1, 2],
  link: '/api/documents/DOC-B-KLIMA/versions/2/file',
  language: 'de',
  flagged: false,
  // As stored: the cited sentences 2 and 6 of the passage, and their neighbours.
  sentences: [1, 2, 3, 5, 6, 7].map((n) => ({
    id: `S1.${String(n)}`,
    page: n < 5 ? 1 : 2,
    text: `Satz ${String(n)}.`,
  })),
}

const LOOKUP: LookupSource = {
  kind: 'lookup',
  id: 'T1',
  tool: 'get_exhibit',
  outcome: 'found',
  records: [],
}

describe('groupParts', () => {
  const part = (text: string, ...cites: string[]) => ({ text, cites })

  it('joins parts in a row that cite the same passage, so they share one excerpt', () => {
    expect(
      groupParts([
        part('Vessels are packed one by one.', 'S1.1'),
        part('Cavities are filled with tissue.', 'S1.2'),
        part('Loans travel in double-walled crates.', 'S2.1'),
      ]),
    ).toEqual([
      part('Vessels are packed one by one. Cavities are filled with tissue.', 'S1.1', 'S1.2'),
      part('Loans travel in double-walled crates.', 'S2.1'),
    ])
  })

  it('keeps list items on their own lines', () => {
    expect(
      groupParts([part('- Pack each vessel.', 'S1.1'), part('- Fill cavities.', 'S1.2')]),
    ).toEqual([part('- Pack each vessel.\n- Fill cavities.', 'S1.1', 'S1.2')])
  })

  it('joins a part that shares any source, and lookups too', () => {
    expect(
      groupParts([
        part('a.', 'S1.1'),
        part('b.', 'S2.1', 'S1.3'),
        part('c.', 'T1'),
        part('d.', 'T1'),
      ]),
    ).toEqual([part('a. b.', 'S1.1', 'S2.1', 'S1.3'), part('c. d.', 'T1')])
  })

  it('never joins parts that are apart, or text without citations', () => {
    const parts = [
      part('a.', 'S1.1'),
      part('b.', 'S2.1'),
      part('c.', 'S1.2'),
      part('d.'),
      part('e.'),
    ]
    expect(groupParts(parts)).toEqual(parts)
  })
})

describe('citedSources', () => {
  it('groups the cited sentences by source, in the order of first citation', () => {
    const part = { text: 'x', cites: ['T1', 'S1.6', 'S2.1', 'S1.2', 'S1'] }

    expect(citedSources(part, [KLIMA, LOOKUP])).toEqual([
      { source: LOOKUP, sentenceIds: [] },
      { source: KLIMA, sentenceIds: ['S1.6', 'S1.2'] },
    ])
  })
})

describe('excerptItems', () => {
  function shown(ids: readonly string[]): string[] {
    return excerptItems(KLIMA, ids).map((item) =>
      item.kind === 'gap' ? '…' : `${item.cited ? '*' : ''}${item.sentence.id.slice(3)}`,
    )
  }

  it('shows a cited sentence with one neighbour on each side', () => {
    expect(shown(['S1.2'])).toEqual(['1', '*2', '3'])
    expect(shown(['S1.1'])).toEqual(['*1', '2'])
    expect(shown(['S1.7'])).toEqual(['6', '*7'])
  })

  it('marks a gap where sentences in between are not stored', () => {
    expect(shown(['S1.2', 'S1.6'])).toEqual(['1', '*2', '3', '…', '5', '*6', '7'])
  })

  it("leaves out the neighbours of another part's sentences", () => {
    expect(shown(['S1.1', 'S1.7'])).toEqual(['*1', '2', '…', '6', '*7'])
  })

  it('shows nothing for sentences it does not know', () => {
    expect(shown(['S1.4'])).toEqual([])
    expect(excerptItems({ ...KLIMA, sentences: null }, ['S1.2'])).toEqual([])
  })

  it('opens the PDF at the page of the first cited sentence', () => {
    expect(excerptPage(excerptItems(KLIMA, ['S1.6', 'S1.7']))).toBe(2)
    expect(excerptPage([])).toBeUndefined()
  })
})
