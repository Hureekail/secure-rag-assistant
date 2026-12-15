import { describe, expect, it } from 'vitest'

import {
  ChatRequestError,
  documentHref,
  parseChatSummary,
  parseMessage,
  parseSource,
} from './api.ts'

const DOCUMENT = {
  id: 'S1',
  kind: 'document',
  document_id: 'DOC-A-HANDLING',
  version: 2,
  title: 'Handling rules, venue A',
  pages: [3, 3],
  link: '/api/documents/DOC-A-HANDLING/versions/2/file',
}

describe('parseSource', () => {
  it('keeps a cited document with its pages and file address', () => {
    expect(parseSource(DOCUMENT)).toEqual({
      kind: 'document',
      id: 'S1',
      title: 'Handling rules, venue A',
      pages: [3, 3],
      link: '/api/documents/DOC-A-HANDLING/versions/2/file',
      language: null,
      flagged: false,
      sentences: null,
    })
  })

  it('keeps the well-formed sentences of an excerpt, its language and its flag', () => {
    const source = parseSource({
      ...DOCUMENT,
      language: 'de',
      flagged: true,
      sentences: [
        { id: 'S1.1', page: 3, text: 'Kisten bleiben geschlossen.' },
        { id: 'S1', page: 3, text: 'a whole passage is no sentence' },
        { id: 'S1.2', page: 0, text: 'no such page' },
        { id: 'S1.3', page: 4, text: null },
        'S1.4',
      ],
    })

    expect(source).toMatchObject({
      language: 'de',
      flagged: true,
      sentences: [{ id: 'S1.1', page: 3, text: 'Kisten bleiben geschlossen.' }],
    })
  })

  it.each(['German', 'de-DE', '', 7])('drops a language that is no code: %j', (language) => {
    expect(parseSource({ ...DOCUMENT, language })).toMatchObject({ language: null })
  })

  it.each([
    'https://example.org/handling.pdf',
    '//example.org/api/documents/DOC-A/versions/1/file',
    'javascript:alert(1)',
    '/api/documents/../auth/logout/versions/1/file',
    '/api/documents/DOC-A/versions/1/file?download=1',
  ])('links no file at an address the back end does not serve: %s', (link) => {
    expect(parseSource({ ...DOCUMENT, link })).toMatchObject({ kind: 'document', link: null })
  })

  it.each([[[0, 1]], [[4, 3]], [[1]], [['1', '2']], [null]])(
    'drops impossible pages %j',
    (pages) => {
      expect(parseSource({ ...DOCUMENT, pages })).toMatchObject({ pages: null })
    },
  )

  it('falls back to the document ID when the title is missing', () => {
    expect(parseSource({ ...DOCUMENT, title: null })).toMatchObject({ title: 'DOC-A-HANDLING' })
  })

  it('keeps a lookup with its well-formed records only', () => {
    const lookup = {
      id: 'T1',
      kind: 'lookup',
      tool: 'get_exhibit',
      outcome: 'not_found',
      records: [{ system: 'collections', record_id: 'EX-9' }, { system: 'collections' }, 'EX-1'],
    }

    expect(parseSource(lookup)).toEqual({
      kind: 'lookup',
      id: 'T1',
      tool: 'get_exhibit',
      outcome: 'not_found',
      records: [{ system: 'collections', recordId: 'EX-9' }],
    })
  })

  it.each([null, 'S1', { kind: 'document' }, { id: 'X1', kind: 'image' }])(
    'leaves out a source it does not know: %j',
    (source) => {
      expect(parseSource(source)).toBeNull()
    },
  )
})

describe('parseMessage', () => {
  const message = {
    id: 'm1',
    question: 'How long may a crate wait?',
    answer: 'At most 4 hours [S1].',
    outcome: 'answered',
    sources: [DOCUMENT, { id: 'X1', kind: 'image' }],
    created_at: '2026-12-13T10:00:00Z',
  }

  it('keeps the known sources of a message', () => {
    expect(parseMessage(message).sources.map((source) => source.id)).toEqual(['S1'])
  })

  it('keeps the parts of an answer with their well-formed citations', () => {
    const parsed = parseMessage({
      ...message,
      parts: [
        { text: 'At most 4 hours.', cites: ['S1.2', 'T1', 'X9', 'S1.2.3', 5] },
        { text: null, cites: ['S1'] },
        { text: 'Then unpack.', cites: 'S2' },
      ],
    })

    expect(parsed.parts).toEqual([
      { text: 'At most 4 hours.', cites: ['S1.2', 'T1'] },
      { text: 'Then unpack.', cites: [] },
    ])
  })

  // ADR-0024: the user's thumb on an answer; other replies cannot be rated.
  it('keeps the rating of an answer, and only a known one', () => {
    expect(parseMessage({ ...message, rating: 'up' }).rating).toBe('up')
    expect(parseMessage({ ...message, rating: 'down' }).rating).toBe('down')
    expect(parseMessage({ ...message, rating: null }).rating).toBeNull()
    expect(parseMessage(message).rating).toBeNull()
    expect(parseMessage({ ...message, rating: 'sideways' }).rating).toBeNull()
    expect(parseMessage({ ...message, outcome: 'no_answer', rating: 'up' }).rating).toBeNull()
  })

  it('has no parts without an answer, or when the back end sends none', () => {
    const parts = [{ text: 'At most 4 hours.', cites: ['S1.1'] }]
    expect(parseMessage({ ...message, outcome: 'blocked', parts }).parts).toEqual([])
    expect(parseMessage(message).parts).toEqual([])
  })

  it.each([
    { ...message, outcome: 'maybe' },
    { ...message, answer: null },
    { ...message, sources: 'S1' },
    [],
  ])('rejects a malformed message', (body) => {
    expect(() => parseMessage(body)).toThrow(ChatRequestError)
  })
})

describe('parseChatSummary', () => {
  it('keeps a chat with its title and venues; a chat without a question has no title', () => {
    expect(
      parseChatSummary({
        id: 'c1',
        title: 'Where is EX-1?',
        venues: ['A', 'C', 3],
        updated_at: '2026-12-14T09:00:00Z',
      }),
    ).toEqual([
      { id: 'c1', title: 'Where is EX-1?', venues: ['A', 'C'], updatedAt: '2026-12-14T09:00:00Z' },
    ])
    expect(parseChatSummary({ id: 'c2', title: null, updated_at: 'x' })[0]?.title).toBeNull()
  })

  it('drops a malformed chat', () => {
    expect(parseChatSummary({ title: 'no ID', updated_at: 'x' })).toEqual([])
    expect(parseChatSummary('c1')).toEqual([])
  })
})

describe('documentHref', () => {
  it('opens the PDF at the first cited page', () => {
    const source = parseSource({ ...DOCUMENT, pages: [5, 7] })

    expect(source?.kind === 'document' && documentHref(source)).toBe(
      '/api/documents/DOC-A-HANDLING/versions/2/file#page=5',
    )
  })

  it('opens the PDF at the page of a cited sentence', () => {
    const source = parseSource({ ...DOCUMENT, pages: [5, 7] })

    expect(source?.kind === 'document' && documentHref(source, 6)).toBe(
      '/api/documents/DOC-A-HANDLING/versions/2/file#page=6',
    )
  })

  it('opens the PDF at its start when the pages are unknown', () => {
    const source = parseSource({ ...DOCUMENT, pages: null })

    expect(source?.kind === 'document' && documentHref(source)).toBe(
      '/api/documents/DOC-A-HANDLING/versions/2/file',
    )
  })
})
