/**
 * The chat API of the back end. Every response is checked before the screen uses it.
 *
 * The back end masks personal data before anything leaves it and restores it only for the
 * signed-in user. Answers are plain text: the screen never renders them as HTML, and the only
 * links are those built here for cited PDFs, which the back end checks again when they open.
 *
 * An answer comes in parts, each citing sentences of documents (S1.2) or a lookup (T1). A cited
 * document carries the exact sentences cited and their neighbours, in its own language.
 */

export const QUESTION_MAX_CHARS = 2000

const CHATS_URL = '/api/chats'
const CSRF_HEADER = 'X-CSRF-Token'
// The only address the back end serves a cited PDF at; it checks venue and version again.
const DOCUMENT_LINK =
  /^\/api\/documents\/[A-Za-z0-9][A-Za-z0-9._-]{0,99}\/versions\/[1-9][0-9]{0,5}\/file$/
// A passage (S1), one of its sentences (S1.2) or the lookup (T1), as the answer cites them.
const CITED_ID = /^[ST][0-9]{1,2}(\.[0-9]{1,3})?$/
const SENTENCE_ID = /^S[0-9]{1,2}\.[0-9]{1,3}$/
const LANGUAGE = /^[a-z]{2,3}$/

export interface LookupRecord {
  readonly system: string
  readonly recordId: string
}

/** A sentence, list item or table row of a document, exactly as indexed. */
export interface ExcerptSentence {
  /** As the answer cites it, such as S1.2. */
  readonly id: string
  readonly page: number
  readonly text: string
}

export interface DocumentSource {
  readonly kind: 'document'
  readonly id: string
  readonly title: string
  /** First and last page of the cited passage. */
  readonly pages: readonly [number, number] | null
  /** Opens the cited PDF version; null when the address is not one the back end serves. */
  readonly link: string | null
  /** The document's language code, such as de; null when unknown. */
  readonly language: string | null
  /** The document holds text that was flagged for review, such as an instruction or a link. */
  readonly flagged: boolean
  /** The cited sentences and their neighbours, in order; null for answers citing passages. */
  readonly sentences: readonly ExcerptSentence[] | null
}

export interface LookupSource {
  readonly kind: 'lookup'
  readonly id: string
  readonly tool: string
  /** found, not_found, unavailable, …: what the lookup came back with. */
  readonly outcome: string
  readonly records: readonly LookupRecord[]
}

export type Source = DocumentSource | LookupSource

export type Outcome = 'answered' | 'no_answer' | 'blocked'

/** How the user rated an answer: helpful or not (ADR-0024). */
export type Rating = 'up' | 'down'

/** Part of an answer, without its citations, and the IDs it cites. */
export interface AnswerPart {
  readonly text: string
  readonly cites: readonly string[]
}

export interface Message {
  readonly id: string
  readonly question: string
  /** The whole answer with its citations, or the server's own text when there is none. */
  readonly answer: string
  readonly outcome: Outcome
  /** The answer in parts; empty when there is no answer. */
  readonly parts: readonly AnswerPart[]
  readonly sources: readonly Source[]
  /** The user's rating of the answer; null when not rated, and always for other outcomes. */
  readonly rating: Rating | null
}

export interface Chat {
  readonly id: string
  /** The venues this chat searches: all the user's, or those an admin chose (ADR-0023). */
  readonly venues: readonly string[]
  readonly messages: readonly Message[]
}

/** A chat in the list: its first question as the title (null before any) and its venues. */
export interface ChatSummary {
  readonly id: string
  readonly title: string | null
  readonly venues: readonly string[]
  readonly updatedAt: string
}

/** A request the back end refused, or one that got no usable answer (status 0). */
export class ChatRequestError extends Error {
  override name = 'ChatRequestError'
  readonly status: number
  readonly detail: string

  constructor(status: number, detail: string) {
    super(`Chat request answered ${String(status)}: ${detail}`)
    this.status = status
    this.detail = detail
  }
}

type Fields = Partial<Record<string, unknown>>

function isObject(value: unknown): value is Fields {
  return typeof value === 'object' && value !== null && !Array.isArray(value)
}

function listOf(value: unknown): readonly unknown[] | null {
  return Array.isArray(value) ? (value as unknown[]) : null
}

function malformed(what: string): never {
  throw new ChatRequestError(0, `unexpected ${what}`)
}

function parsePages(value: unknown): readonly [number, number] | null {
  const pages = listOf(value)
  const [first, last] = pages ?? []
  if (pages?.length === 2 && Number.isInteger(first) && Number.isInteger(last)) {
    const [from, to] = [first as number, last as number]
    return from >= 1 && to >= from ? [from, to] : null
  }
  return null
}

function parseRecord(value: unknown): LookupRecord[] {
  if (isObject(value) && typeof value.system === 'string' && typeof value.record_id === 'string') {
    return [{ system: value.system, recordId: value.record_id }]
  }
  return []
}

function parseSentence(value: unknown): ExcerptSentence[] {
  if (
    isObject(value) &&
    typeof value.id === 'string' &&
    SENTENCE_ID.test(value.id) &&
    Number.isInteger(value.page) &&
    (value.page as number) >= 1 &&
    typeof value.text === 'string'
  ) {
    return [{ id: value.id, page: value.page as number, text: value.text }]
  }
  return []
}

function parseSentences(value: unknown): readonly ExcerptSentence[] | null {
  const sentences = listOf(value)
  return sentences === null ? null : sentences.flatMap(parseSentence)
}

function parsePart(value: unknown): AnswerPart[] {
  if (!isObject(value) || typeof value.text !== 'string') {
    return []
  }
  const cites = (listOf(value.cites) ?? []).filter(
    (cite): cite is string => typeof cite === 'string' && CITED_ID.test(cite),
  )
  return [{ text: value.text, cites }]
}

/** A source as the screen shows it; anything unexpected is left out rather than guessed. */
export function parseSource(value: unknown): Source | null {
  if (!isObject(value) || typeof value.id !== 'string') {
    return null
  }
  if (value.kind === 'document') {
    const title =
      typeof value.title === 'string'
        ? value.title
        : typeof value.document_id === 'string'
          ? value.document_id
          : 'Document'
    const link =
      typeof value.link === 'string' && DOCUMENT_LINK.test(value.link) ? value.link : null
    return {
      kind: 'document',
      id: value.id,
      title,
      pages: parsePages(value.pages),
      link,
      language:
        typeof value.language === 'string' && LANGUAGE.test(value.language) ? value.language : null,
      flagged: value.flagged === true,
      sentences: parseSentences(value.sentences),
    }
  }
  if (value.kind === 'lookup') {
    return {
      kind: 'lookup',
      id: value.id,
      tool: typeof value.tool === 'string' ? value.tool : 'lookup',
      outcome: typeof value.outcome === 'string' ? value.outcome : 'unknown',
      records: (listOf(value.records) ?? []).flatMap(parseRecord),
    }
  }
  return null
}

function isOutcome(value: unknown): value is Outcome {
  return value === 'answered' || value === 'no_answer' || value === 'blocked'
}

function isRating(value: unknown): value is Rating {
  return value === 'up' || value === 'down'
}

export function parseMessage(value: unknown): Message {
  if (!isObject(value)) {
    malformed('message')
  }
  const { id, question, answer, outcome } = value
  const sources = listOf(value.sources)
  if (
    typeof id !== 'string' ||
    typeof question !== 'string' ||
    typeof answer !== 'string' ||
    !isOutcome(outcome) ||
    sources === null
  ) {
    malformed('message')
  }
  const shown = sources.map(parseSource).filter((source) => source !== null)
  const parts = outcome === 'answered' ? (listOf(value.parts) ?? []).flatMap(parsePart) : []
  const rating = outcome === 'answered' && isRating(value.rating) ? value.rating : null
  return { id, question, answer, outcome, parts, sources: shown, rating }
}

interface Call {
  readonly method?: 'GET' | 'POST' | 'PUT'
  readonly csrfToken?: string
  readonly body?: unknown
  readonly signal?: AbortSignal
}

async function call(url: string, options: Call = {}): Promise<unknown> {
  const headers: Record<string, string> = { Accept: 'application/json' }
  if (options.csrfToken !== undefined) {
    headers[CSRF_HEADER] = options.csrfToken
  }
  const init: RequestInit = {
    method: options.method ?? 'GET',
    headers,
    credentials: 'same-origin',
    cache: 'no-store',
  }
  if (options.body !== undefined) {
    headers['Content-Type'] = 'application/json'
    init.body = JSON.stringify(options.body)
  }
  if (options.signal !== undefined) {
    init.signal = options.signal
  }
  let response: Response
  try {
    response = await fetch(url, init)
  } catch (error) {
    if (options.signal?.aborted === true) {
      throw error
    }
    throw new ChatRequestError(0, 'unreachable')
  }
  const body: unknown = await response.json().catch(() => null)
  if (!response.ok) {
    const detail = isObject(body) && typeof body.detail === 'string' ? body.detail : ''
    throw new ChatRequestError(response.status, detail)
  }
  return body
}

function parseVenues(value: unknown): readonly string[] {
  const venues = listOf(value) ?? []
  return venues.filter((venue): venue is string => typeof venue === 'string')
}

export function parseChatSummary(value: unknown): ChatSummary[] {
  if (!isObject(value) || typeof value.id !== 'string' || typeof value.updated_at !== 'string') {
    return []
  }
  return [
    {
      id: value.id,
      title: typeof value.title === 'string' && value.title !== '' ? value.title : null,
      venues: parseVenues(value.venues),
      updatedAt: value.updated_at,
    },
  ]
}

/** The user's chats, newest first. */
export async function listChats(signal: AbortSignal): Promise<ChatSummary[]> {
  const body = await call(CHATS_URL, { signal })
  const items = isObject(body) ? listOf(body.items) : null
  if (items === null) {
    malformed('chat list')
  }
  return items.flatMap(parseChatSummary)
}

/** The user's chat, with its venues and messages. */
export async function openChat(id: string, signal: AbortSignal): Promise<Chat> {
  const body = await call(`${CHATS_URL}/${encodeURIComponent(id)}`, { signal })
  const messages = isObject(body) ? listOf(body.messages) : null
  if (messages === null) {
    malformed('chat')
  }
  const venues = isObject(body) && isObject(body.chat) ? parseVenues(body.chat.venues) : []
  return { id, venues, messages: messages.map(parseMessage) }
}

/**
 * Starts an empty chat and returns its ID. Without venues it searches all the user's venues;
 * with them (admins choose, ADR-0023) only those, which the back end checks are the user's.
 */
export async function startChat(csrfToken: string, venues?: readonly string[]): Promise<string> {
  const options: Call =
    venues === undefined
      ? { method: 'POST', csrfToken }
      : { method: 'POST', csrfToken, body: { venues } }
  const body = await call(CHATS_URL, options)
  if (!isObject(body) || typeof body.id !== 'string') {
    malformed('chat')
  }
  return body.id
}

/** Asks one question in a chat; the answer comes back when it is ready (no streaming). */
export async function ask(chatId: string, question: string, csrfToken: string): Promise<Message> {
  const url = `${CHATS_URL}/${encodeURIComponent(chatId)}/messages`
  return parseMessage(await call(url, { method: 'POST', csrfToken, body: { question } }))
}

/** Rates an answer of the chat as helpful or not, or takes the rating back (null). */
export async function rateAnswer(
  chatId: string,
  messageId: string,
  rating: Rating | null,
  csrfToken: string,
): Promise<void> {
  const url = `${CHATS_URL}/${encodeURIComponent(chatId)}/messages/${encodeURIComponent(messageId)}/rating`
  await call(url, { method: 'PUT', csrfToken, body: { rating } })
}

/** The address that opens a cited PDF at ``page``, or at its first cited page. */
export function documentHref(source: DocumentSource, page?: number): string | null {
  if (source.link === null) {
    return null
  }
  const at = page ?? source.pages?.[0]
  return at === undefined ? source.link : `${source.link}#page=${String(at)}`
}
