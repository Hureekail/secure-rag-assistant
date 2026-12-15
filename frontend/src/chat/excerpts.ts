/**
 * Which sources each part of an answer cites, and which sentences of a document to show under
 * it: the sentences the part cites, with one sentence of context before and after (ADR-0021).
 */

import type { AnswerPart, DocumentSource, ExcerptSentence, Source } from './api.ts'

/** A source a part cites, with the sentences of it that the part cites (none for a lookup). */
export interface CitedSource {
  readonly source: Source
  readonly sentenceIds: readonly string[]
}

/** One line of an excerpt: a sentence, cited by the part or shown for context, or a gap. */
export type ExcerptItem =
  | { readonly kind: 'sentence'; readonly sentence: ExcerptSentence; readonly cited: boolean }
  | { readonly kind: 'gap'; readonly key: string }

const LIST_ITEM = /^(?:[-•*]|\d{1,3}[.)])\s/

function sourceIdOf(cite: string): string {
  return cite.split('.')[0] ?? cite
}

/**
 * The parts as the page shows them: consecutive parts that cite the same passage or lookup are
 * joined into one, so their sentences share one excerpt instead of repeating it. The server
 * still checks every part on its own; this only groups them for reading.
 */
export function groupParts(parts: readonly AnswerPart[]): AnswerPart[] {
  const groups: AnswerPart[] = []
  for (const part of parts) {
    const last = groups.at(-1)
    const lastSources = new Set(last?.cites.map(sourceIdOf))
    if (last !== undefined && part.cites.some((cite) => lastSources.has(sourceIdOf(cite)))) {
      const separator = LIST_ITEM.test(part.text) ? '\n' : ' '
      groups[groups.length - 1] = {
        text: `${last.text}${separator}${part.text}`,
        cites: [...new Set([...last.cites, ...part.cites])],
      }
    } else {
      groups.push(part)
    }
  }
  return groups
}

/** The sources a part cites, in the order it cites them; unknown IDs are left out. */
export function citedSources(part: AnswerPart, sources: readonly Source[]): CitedSource[] {
  const byId = new Map(sources.map((source) => [source.id, source]))
  const order: string[] = []
  const sentences = new Map<string, string[]>()
  for (const cite of part.cites) {
    const sourceId = sourceIdOf(cite)
    if (!byId.has(sourceId)) {
      continue
    }
    if (!sentences.has(sourceId)) {
      order.push(sourceId)
      sentences.set(sourceId, [])
    }
    if (cite.includes('.')) {
      sentences.get(sourceId)?.push(cite)
    }
  }
  return order.flatMap((sourceId) => {
    const source = byId.get(sourceId)
    return source === undefined ? [] : [{ source, sentenceIds: sentences.get(sourceId) ?? [] }]
  })
}

function sentenceNumber(id: string): number {
  return Number(id.slice(id.indexOf('.') + 1))
}

/**
 * The cited sentences of a document with one neighbour on each side, in order, and a gap where
 * sentences in between are not shown. Empty when none of the cited sentences is known.
 */
export function excerptItems(
  source: DocumentSource,
  sentenceIds: readonly string[],
): ExcerptItem[] {
  const known = source.sentences ?? []
  const cited = new Set(sentenceIds)
  const numbers = known.filter((s) => cited.has(s.id)).map((s) => sentenceNumber(s.id))
  const items: ExcerptItem[] = []
  let previous: number | null = null
  for (const sentence of known) {
    const number = sentenceNumber(sentence.id)
    // Context of another part's sentences is stored too: show only this part's neighbours.
    if (!numbers.some((n) => Math.abs(number - n) <= 1)) {
      continue
    }
    if (previous !== null && number > previous + 1) {
      items.push({ kind: 'gap', key: `gap-${String(previous)}` })
    }
    items.push({ kind: 'sentence', sentence, cited: cited.has(sentence.id) })
    previous = number
  }
  return items
}

/** The page of the first cited sentence, to open the PDF at. */
export function excerptPage(items: readonly ExcerptItem[]): number | undefined {
  for (const item of items) {
    if (item.kind === 'sentence' && item.cited) {
      return item.sentence.page
    }
  }
  return undefined
}
