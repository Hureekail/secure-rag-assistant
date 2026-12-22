import { act, fireEvent, render, screen, within } from '@testing-library/react'
import { describe, expect, it, vi } from 'vitest'

import { ShellContext, type Shell } from '../layout/shell.ts'
import { answered, eventStream, eventText } from '../test/events.ts'
import { Chat } from './Chat.tsx'

const CSRF = 'csrf-token-of-annas-session'

const DOCUMENT = {
  id: 'S1',
  kind: 'document',
  document_id: 'DOC-A-HANDLING',
  version: 2,
  title: 'Handling rules, venue A',
  pages: [3, 4],
  link: '/api/documents/DOC-A-HANDLING/versions/2/file',
}

const LOOKUP = {
  id: 'T1',
  kind: 'lookup',
  tool: 'get_transport',
  outcome: 'found',
  records: [
    { system: 'fleet', record_id: 'TR-1' },
    { system: 'collections', record_id: 'EX-1' },
  ],
}

function json(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { 'Content-Type': 'application/json' },
  })
}

function message(
  id: string,
  question: string,
  answer: string,
  sources: unknown[] = [],
  parts: unknown[] = [],
) {
  return {
    id,
    question,
    answer,
    outcome: 'answered',
    parts,
    sources,
    created_at: '2026-12-13T10:00:00Z',
  }
}

// ADR-0021: a cited document with its cited sentences and their neighbours.
const KLIMA = {
  id: 'S1',
  kind: 'document',
  document_id: 'DOC-B-KLIMA',
  version: 2,
  title: 'Klimavorgaben',
  pages: [1, 2],
  language: 'de',
  flagged: true,
  link: '/api/documents/DOC-B-KLIMA/versions/2/file',
  sentences: [
    { id: 'S1.3', page: 1, text: 'Datenlogger messen alle 15 Minuten.' },
    { id: 'S1.4', page: 2, text: 'Kisten bleiben mindestens 24 Stunden geschlossen.' },
    { id: 'S1.5', page: 2, text: 'Tafelbilder bleiben 48 Stunden geschlossen.' },
  ],
}

function chat(id: string, ...messages: unknown[]) {
  return json({ chat: { id, venues: ['A'] }, messages })
}

interface Sent {
  readonly key: string
  readonly headers: Headers
  readonly body: unknown
}

/** A fake back end: each "METHOD /path" answers with its replies, in order. */
function serve(routes: Partial<Record<string, (Response | Promise<Response>)[]>>): Sent[] {
  const sent: Sent[] = []
  const fetchMock = vi.fn<typeof fetch>((input, init) => {
    const key = `${init?.method ?? 'GET'} ${typeof input === 'string' ? input : 'not a path'}`
    const body: unknown = typeof init?.body === 'string' ? JSON.parse(init.body) : undefined
    sent.push({ key, headers: new Headers(init?.headers), body })
    const reply = routes[key]?.shift()
    return reply === undefined
      ? Promise.reject(new Error(`no reply for ${key}`))
      : Promise.resolve(reply)
  })
  vi.stubGlobal('fetch', fetchMock)
  return sent
}

/** A reply the test sends when it is ready, to look at the screen while the user waits. */
function later() {
  let send: (response: Response) => void = () => undefined
  const reply = new Promise<Response>((resolve) => {
    send = resolve
  })
  return {
    reply,
    send: async (response: Response) => {
      await act(async () => {
        send(response)
        await reply
      })
    },
  }
}

interface Options {
  readonly chatId?: string | null
  readonly venues?: readonly string[]
  readonly admin?: boolean
  readonly shell?: Shell
}

const WIDE: Shell = { narrow: false, openMenu: null, newChat: null }

function renderChat({ chatId = null, venues = ['A'], admin = false, shell = WIDE }: Options = {}) {
  const calls = { onSessionChanged: vi.fn(), onChatSaved: vi.fn(), onStartOver: vi.fn() }
  const shown = render(
    <ShellContext value={shell}>
      <Chat
        chatId={chatId}
        csrfToken={CSRF}
        venues={venues}
        canChooseVenues={admin}
        onSessionChanged={calls.onSessionChanged}
        onChatSaved={calls.onChatSaved}
        onStartOver={calls.onStartOver}
      />
    </ShellContext>,
  )
  return { ...calls, unmount: shown.unmount }
}

/** Lets pending requests and their follow-ups finish. */
async function settle() {
  await act(async () => {
    await new Promise((resolve) => setTimeout(resolve, 0))
  })
}

function noContent(): Response {
  return new Response(null, { status: 204 })
}

async function askQuestion(text: string) {
  const box = await screen.findByRole('textbox', { name: 'Your question' })
  fireEvent.change(box, { target: { value: text } })
  fireEvent.click(screen.getByRole('button', { name: 'Send' }))
  return box
}

describe('Chat', () => {
  it('shows a chat, with answers as plain text and the sources of each part', async () => {
    const answer = 'At most 4 hours [S1].\n<b>Ask</b> the registrar first [T1].'
    const parts = [
      { text: 'At most 4 hours.', cites: ['S1'] },
      { text: '<b>Ask</b> the registrar first.', cites: ['T1'] },
    ]
    serve({
      'GET /api/chats/c1': [
        chat('c1', message('m1', 'How long may a crate wait?', answer, [DOCUMENT, LOOKUP], parts)),
      ],
    })
    renderChat({ chatId: 'c1' })

    // The first question names the chat.
    expect(
      await screen.findByRole('heading', { level: 1, name: 'How long may a crate wait?' }),
    ).toBeInTheDocument()
    expect(within(screen.getByRole('log')).getByText('How long may a crate wait?')).toBeVisible()
    // Model output never becomes markup: tags in it stay visible as text.
    const shown = screen.getByText(/the registrar first/)
    expect(shown.textContent).toBe('<b>Ask</b> the registrar first.')
    expect(shown.querySelector('b')).toBeNull()

    const [document, lookup] = screen
      .getAllByRole('list', { name: 'Sources of this part' })
      .map((list) => within(list))
    const link = document?.getByRole('link', { name: 'Handling rules, venue A' })
    expect(link).toHaveAttribute('href', '/api/documents/DOC-A-HANDLING/versions/2/file#page=3')
    expect(link).toHaveAttribute('target', '_blank')
    expect(link).toHaveAttribute('rel', 'noopener noreferrer')
    expect(document?.getByText('pages 3–4')).toBeInTheDocument()
    expect(lookup?.getByText('Transport records: Fleet TR-1, Collections EX-1')).toBeInTheDocument()
    expect(lookup?.queryByRole('link')).toBeNull()
  })

  it('shows the exact source sentences under each part, in their own language', async () => {
    const parts = [
      { text: 'Crates stay closed for at least 24 hours.', cites: ['S1.4'] },
      { text: 'Panel paintings stay closed for 48 hours.', cites: ['S1.5'] },
      { text: 'The registrar must agree first.', cites: ['T1'] },
      { text: 'Both apply after arrival.', cites: ['S1.4'] },
    ]
    serve({
      'GET /api/chats/c1': [
        chat('c1', message('m1', 'How long do crates stay closed?', 'x', [KLIMA, LOOKUP], parts)),
      ],
    })
    renderChat({ chatId: 'c1' })

    // Parts in a row that cite the same passage read as one, with one excerpt.
    expect(
      await screen.findByText(
        'Crates stay closed for at least 24 hours. Panel paintings stay closed for 48 hours.',
      ),
    ).toBeInTheDocument()
    const [first, second, third] = screen
      .getAllByRole('list', { name: 'Sources of this part' })
      .map((list) => within(list))
    expect(first?.getByText('Original source text')).toBeInTheDocument()
    const quote = first?.getByRole('blockquote')
    expect(quote).toHaveAttribute('lang', 'de')
    expect(quote?.textContent).toBe(
      'Datenlogger messen alle 15 Minuten. Kisten bleiben mindestens 24 Stunden geschlossen.' +
        ' Tafelbilder bleiben 48 Stunden geschlossen.',
    )
    const marked = quote?.querySelectorAll('mark') ?? []
    expect([...marked].map((mark) => mark.textContent)).toEqual([
      'Kisten bleiben mindestens 24 Stunden geschlossen.',
      'Tafelbilder bleiben 48 Stunden geschlossen.',
    ])
    expect(first?.getByText('page 2')).toBeInTheDocument()
    expect(first?.getByText('German original')).toBeInTheDocument()
    expect(first?.getByText(/flagged for review/)).toBeInTheDocument()
    expect(first?.getByRole('link', { name: 'Open Klimavorgaben, page 2 (PDF)' })).toHaveAttribute(
      'href',
      '/api/documents/DOC-B-KLIMA/versions/2/file#page=2',
    )
    // A lookup in between ends the group; it has no source text to quote.
    expect(second?.getByText('Transport records: Fleet TR-1, Collections EX-1')).toBeInTheDocument()
    expect(second?.queryByText('Original source text')).toBeNull()
    // Sentences already shown above are only named.
    expect(third?.queryByRole('blockquote')).toBeNull()
    expect(third?.getByText('Same excerpt as above:')).toBeInTheDocument()
    expect(third?.getByRole('link', { name: 'Klimavorgaben' })).toHaveAttribute(
      'href',
      '/api/documents/DOC-B-KLIMA/versions/2/file#page=2',
    )
  })

  it('starts a chat for the first question, sending the CSRF token', async () => {
    const answer = later()
    const sent = serve({
      'POST /api/chats': [json({ id: 'c2' }, 201)],
      'POST /api/chats/c2/messages': [answer.reply],
    })
    const { onChatSaved } = renderChat()

    expect(await screen.findByText(/Under every part of an answer/)).toBeInTheDocument()
    const box = await askQuestion('  Where is TR-1?  ')

    expect(await screen.findByRole('status')).toHaveTextContent('Answering…')
    expect(within(screen.getByRole('log')).getByText('Where is TR-1?')).toBeInTheDocument()
    expect(screen.getByRole('heading', { level: 1, name: 'Where is TR-1?' })).toBeInTheDocument()
    expect(box).toBeDisabled()
    expect(screen.getByRole('button', { name: 'Send' })).toBeDisabled()

    const reply = message('m1', 'Where is TR-1?', 'In the loading bay [T1].', [LOOKUP])
    await answer.send(answered(reply))

    expect(await screen.findByText('In the loading bay [T1].')).toBeInTheDocument()
    expect(screen.queryByText('Answering…')).not.toBeInTheDocument()
    expect(box).toBeEnabled()
    expect(box).toHaveValue('')
    expect(sent.map((request) => request.key)).toEqual([
      'POST /api/chats',
      'POST /api/chats/c2/messages',
    ])
    expect(sent[0]?.headers.get('X-CSRF-Token')).toBe(CSRF)
    expect(sent[0]?.body).toBeUndefined() // all the user's venues
    expect(sent[1]?.headers.get('X-CSRF-Token')).toBe(CSRF)
    expect(sent[1]?.body).toEqual({ question: 'Where is TR-1?' })
    expect(sent[1]?.headers.get('Accept')).toBe('text/event-stream')
    // The new chat takes its address once started, and the chat list follows each answer.
    expect(onChatSaved.mock.calls).toEqual([['c2'], ['c2']])
    expect(screen.queryByRole('button', { name: /^Venues:/ })).toBeNull()
  })

  it('asks a follow-up in the same chat with Enter; Shift+Enter starts a new line', async () => {
    const sent = serve({
      'GET /api/chats/c1': [chat('c1', message('m1', 'Where is EX-1?', 'In room 2 [T1].'))],
      'POST /api/chats/c1/messages': [answered(message('m2', 'And TR-1?', 'On its way [T1].'))],
    })
    renderChat({ chatId: 'c1' })
    await screen.findByText('In room 2 [T1].')
    const box = screen.getByRole('textbox', { name: 'Your question' })

    fireEvent.change(box, { target: { value: 'And TR-1?' } })
    fireEvent.keyDown(box, { key: 'Enter', shiftKey: true })
    expect(sent).toHaveLength(1)

    fireEvent.keyDown(box, { key: 'Enter' })

    expect(await screen.findByText('On its way [T1].')).toBeInTheDocument()
    expect(screen.getByText('In room 2 [T1].')).toBeInTheDocument()
    expect(sent.map((request) => request.key)).toEqual([
      'GET /api/chats/c1',
      'POST /api/chats/c1/messages',
    ])
  })

  it('keeps the question when the assistant is unavailable; retries use the chat', async () => {
    const sent = serve({
      'POST /api/chats': [json({ id: 'c3' }, 201)],
      'POST /api/chats/c3/messages': [
        json({ detail: 'the assistant is unavailable' }, 503),
        answered(message('m1', 'Where is TR-1?', 'In the loading bay [T1].')),
      ],
    })
    renderChat()
    const box = await askQuestion('Where is TR-1?')

    expect(await screen.findByRole('alert')).toHaveTextContent(
      'The assistant is unavailable right now',
    )
    expect(box).toHaveValue('Where is TR-1?')
    expect(box).toBeEnabled()

    fireEvent.click(screen.getByRole('button', { name: 'Send' }))

    expect(await screen.findByText('In the loading bay [T1].')).toBeInTheDocument()
    expect(screen.queryByRole('alert')).not.toBeInTheDocument()
    expect(sent.filter((request) => request.key === 'POST /api/chats')).toHaveLength(1)
  })

  it.each([
    [
      409,
      'this chat used venues you no longer have; start a new chat',
      'This chat used venues you no longer have',
    ],
    [
      422,
      'this chat holds too much personal data; start a new chat',
      'This chat holds too much personal data',
    ],
    [404, 'chat not found', 'This chat is no longer available'],
  ])('offers a new chat when the chat cannot go on (%i)', async (status, detail, text) => {
    serve({
      'GET /api/chats/c1': [chat('c1', message('m1', 'Where is EX-1?', 'In room 2 [T1].'))],
      'POST /api/chats/c1/messages': [json({ detail }, status)],
    })
    const { onStartOver } = renderChat({ chatId: 'c1' })
    await screen.findByText('In room 2 [T1].')
    await askQuestion('And TR-1?')

    expect(await screen.findByRole('alert')).toHaveTextContent(text)
    fireEvent.click(screen.getByRole('button', { name: 'Start a new chat' }))

    // The new chat starts with the question that could not be sent.
    expect(onStartOver).toHaveBeenCalledExactlyOnceWith('And TR-1?')
  })

  it.each([
    [404, 'chat not found', 'This chat is no longer available'],
    [409, 'this chat used venues you no longer have; start a new chat', 'venues you no longer'],
  ])('offers a new chat when a chat cannot be opened (%i)', async (status, detail, text) => {
    serve({ 'GET /api/chats/c1': [json({ detail }, status)] })
    const { onStartOver } = renderChat({ chatId: 'c1' })

    expect(await screen.findByRole('alert')).toHaveTextContent(text)
    fireEvent.click(screen.getByRole('button', { name: 'Start a new chat' }))
    expect(onStartOver).toHaveBeenCalledExactlyOnceWith('')
  })

  it('says when another question in the chat is still being answered', async () => {
    serve({
      'GET /api/chats/c1': [chat('c1')],
      'POST /api/chats/c1/messages': [
        json({ detail: 'a question in this chat is still being answered' }, 409),
      ],
    })
    renderChat({ chatId: 'c1' })
    await askQuestion('Where is EX-1?')

    expect(await screen.findByRole('alert')).toHaveTextContent('still being answered')
    expect(screen.queryByRole('button', { name: 'Start a new chat' })).not.toBeInTheDocument()
  })

  it.each([401, 403])('hands a refused session (%i) back to the app', async (status) => {
    serve({ 'POST /api/chats': [json({ detail: 'refused' }, status)] })
    const { onSessionChanged } = renderChat()
    await askQuestion('Where is EX-1?')

    await vi.waitFor(() => {
      expect(onSessionChanged).toHaveBeenCalledOnce()
    })
    expect(screen.queryByRole('alert')).not.toBeInTheDocument()
  })

  it('hands an expired session back to the app while loading', async () => {
    serve({ 'GET /api/chats/c1': [json({ detail: 'not signed in' }, 401)] })
    const { onSessionChanged } = renderChat({ chatId: 'c1' })

    await vi.waitFor(() => {
      expect(onSessionChanged).toHaveBeenCalledOnce()
    })
  })

  it('offers to load a chat again after a failure', async () => {
    serve({
      'GET /api/chats/c1': [
        json({ detail: 'internal error' }, 500),
        chat('c1', message('m1', 'Where is EX-1?', 'In room 2 [T1].')),
      ],
    })
    renderChat({ chatId: 'c1' })

    expect(await screen.findByRole('alert')).toHaveTextContent('could not be loaded')
    fireEvent.click(screen.getByRole('button', { name: 'Try again' }))

    expect(await screen.findByText('In room 2 [T1].')).toBeInTheDocument()
    expect(screen.queryByRole('alert')).not.toBeInTheDocument()
  })

  it('says when the back end cannot be reached', async () => {
    serve({}) // nothing answers
    renderChat()
    await askQuestion('Where is EX-1?')

    expect(await screen.findByRole('alert')).toHaveTextContent('not reachable')
  })

  it('does not send an empty question', async () => {
    const sent = serve({})
    renderChat()
    const box = await screen.findByRole('textbox', { name: 'Your question' })

    fireEvent.change(box, { target: { value: '   \n ' } })
    fireEvent.keyDown(box, { key: 'Enter' })

    expect(screen.getByRole('button', { name: 'Send' })).toBeDisabled()
    expect(sent).toHaveLength(0)
  })

  it('gives no late answer to a chat the user has left', async () => {
    const answer = later()
    serve({
      'POST /api/chats/c1/messages': [answer.reply],
      'GET /api/chats/c1': [chat('c1')],
    })
    const { onChatSaved, unmount } = renderChat({ chatId: 'c1' })
    await screen.findByText(/Under every part of an answer/)
    await askQuestion('Where is EX-1?')
    unmount()

    await answer.send(answered(message('m1', 'Where is EX-1?', 'In room 2 [T1].')))

    expect(onChatSaved).not.toHaveBeenCalled()
  })
})

// ADR-0030: steps show while a question runs; one cut off by a restart can be continued.
describe('A running question', () => {
  const ASK = 'POST /api/chats/c1/messages'
  const RESUME = 'POST /api/chats/c1/runs/m1/resume'
  const DISCARD = 'DELETE /api/chats/c1/runs/m1'
  const REPLY = message('m1', 'Where is TR-1?', 'In the loading bay [T1].')

  function cutOff() {
    return json({
      chat: { id: 'c1', venues: ['A'] },
      messages: [],
      open_question: { id: 'm1', question: 'Where is TR-1?' },
    })
  }

  /** A stream the test writes piece by piece. */
  function live() {
    const { readable, writable } = new TransformStream<string, string>()
    const writer = writable.getWriter()
    return {
      response: eventStream(readable.pipeThrough(new TextEncoderStream())),
      write: (text: string) => act(() => writer.write(text)),
      end: () => act(() => writer.close()),
      breakOff: () => act(() => writer.abort(new Error('connection lost'))),
    }
  }

  it('shows what the assistant is doing, step by step', async () => {
    const stream = live()
    serve({ 'GET /api/chats/c1': [chat('c1')], [ASK]: [stream.response] })
    renderChat({ chatId: 'c1' })
    await screen.findByText(/Under every part of an answer/)
    await askQuestion('Where is TR-1?')
    expect(screen.getByRole('status')).toHaveTextContent('Answering…')

    await stream.write(eventText('step', 'clean') + eventText('step', 'search'))
    expect(await screen.findByText('Searching documents and records…')).toBeInTheDocument()
    // An event may arrive in pieces, and a step this page does not know is no reason to stop.
    await stream.write('event: step\nda')
    await stream.write('ta: "answer"\n\n')
    expect(await screen.findByText('Writing the answer…')).toBeInTheDocument()
    await stream.write(eventText('step', 'ponder'))
    expect(await screen.findByText('Answering…')).toBeInTheDocument()
    await stream.write(eventText('message', REPLY))

    expect(await screen.findByText('In the loading bay [T1].')).toBeInTheDocument()
    expect(screen.queryByText('Answering…')).toBeNull()
  })

  it('keeps the question when it fails after its first step', async () => {
    const failure = { status: 503, detail: 'the assistant is busy', retry_after: '30' }
    serve({
      'GET /api/chats/c1': [chat('c1')],
      [ASK]: [eventStream(eventText('step', 'clean') + eventText('error', failure))],
    })
    renderChat({ chatId: 'c1' })
    await screen.findByText(/Under every part of an answer/)
    const box = await askQuestion('Where is TR-1?')

    expect(await screen.findByRole('alert')).toHaveTextContent('unavailable right now')
    expect(box).toHaveValue('Where is TR-1?')
  })

  it.each(['restart', 'lost connection'])('finds the question again after a %s', async (cause) => {
    const stream = live()
    serve({
      'POST /api/chats': [json({ id: 'c1' }, 201)],
      [ASK]: [stream.response],
      'GET /api/chats/c1': [cutOff()],
      [RESUME]: [answered(REPLY)],
    })
    renderChat()
    const box = await askQuestion('Where is TR-1?')
    await stream.write(eventText('step', 'clean'))
    if (cause === 'restart') {
      const failure = { status: 503, detail: 'the assistant is restarting', retry_after: '10' }
      await stream.write(eventText('error', failure))
    } else {
      await stream.breakOff()
    }

    expect(await screen.findByRole('alert')).toHaveTextContent('The answer was interrupted.')
    expect(box).toHaveValue('Where is TR-1?')
    fireEvent.click(screen.getByRole('button', { name: 'Load again' }))
    fireEvent.click(await screen.findByRole('button', { name: 'Continue' }))

    expect(await screen.findByText('In the loading bay [T1].')).toBeInTheDocument()
    expect(box).toHaveValue('') // it is in the chat now, so it is no draft
    expect(screen.queryByRole('button', { name: 'Continue' })).toBeNull()
  })

  it('continues an interrupted question of an opened chat', async () => {
    const reply = later()
    const sent = serve({ 'GET /api/chats/c1': [cutOff()], [RESUME]: [reply.reply] })
    const { onChatSaved } = renderChat({ chatId: 'c1' })

    expect(await screen.findByText(/was interrupted before it was answered/)).toBeInTheDocument()
    expect(screen.getByRole('heading', { level: 1, name: 'Where is TR-1?' })).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: 'Continue' }))
    expect(screen.getByRole('status')).toHaveTextContent('Answering…')
    expect(screen.queryByRole('button', { name: 'Discard' })).toBeNull()
    await reply.send(answered(REPLY))

    expect(await screen.findByText('In the loading bay [T1].')).toBeInTheDocument()
    expect(sent.at(-1)).toMatchObject({ key: RESUME, body: { record_id: null } })
    expect(sent.at(-1)?.headers.get('X-CSRF-Token')).toBe(CSRF)
    expect(onChatSaved).toHaveBeenCalledExactlyOnceWith('c1')
  })

  const WAITING = { id: 'm1', question: 'Where is our transport?', asks: 'Which transport?' }

  it('asks for an ID and goes on with the one typed', async () => {
    const wrong = { detail: 'this is not a record ID of the kind asked for' }
    const sent = serve({
      'GET /api/chats/c1': [chat('c1')],
      [ASK]: [eventStream(eventText('input_required', WAITING))],
      [RESUME]: [json(wrong, 422), answered(REPLY)],
    })
    renderChat({ chatId: 'c1' })
    await screen.findByText(/Under every part of an answer/)
    const box = await askQuestion('Where is our transport?')

    const input = await screen.findByRole('textbox', { name: 'Record ID' })
    expect(input).toHaveFocus()
    expect(input).toHaveAccessibleDescription('Which transport?')
    fireEvent.change(input, { target: { value: 'EX-1' } })
    fireEvent.click(screen.getByRole('button', { name: 'Send ID' }))
    expect(await screen.findByRole('alert')).toHaveTextContent('not an ID of the kind asked for')
    expect(box).toHaveValue('')
    fireEvent.change(await screen.findByRole('textbox', { name: 'Record ID' }), {
      target: { value: 'TR-1' },
    })
    fireEvent.click(screen.getByRole('button', { name: 'Send ID' }))

    expect(await screen.findByText('In the loading bay [T1].')).toBeInTheDocument()
    expect(sent.at(-1)).toMatchObject({ key: RESUME, body: { record_id: 'TR-1' } })
    expect(screen.queryByRole('textbox', { name: 'Record ID' })).toBeNull()
  })

  it('goes on without an ID in a chat opened later', async () => {
    const opened = { chat: { id: 'c1', venues: ['A'] }, messages: [], open_question: WAITING }
    const sent = serve({ 'GET /api/chats/c1': [json(opened)], [RESUME]: [answered(REPLY)] })
    renderChat({ chatId: 'c1' })
    fireEvent.click(await screen.findByRole('button', { name: 'Go on without it' }))

    expect(await screen.findByText('In the loading bay [T1].')).toBeInTheDocument()
    expect(sent.at(-1)).toMatchObject({ key: RESUME, body: { record_id: null } })
  })

  it.each([
    [409, 'this question can no longer be continued; ask it again', 'Please ask it again.'],
    [404, 'no open question to continue', 'already continued or discarded'],
  ])('says why a question cannot be continued (%i)', async (status, detail, text) => {
    serve({ 'GET /api/chats/c1': [cutOff()], [RESUME]: [json({ detail }, status)] })
    renderChat({ chatId: 'c1' })
    fireEvent.click(await screen.findByRole('button', { name: 'Continue' }))

    expect(await screen.findByRole('alert')).toHaveTextContent(text)
    expect(screen.getByRole('textbox', { name: 'Your question' })).toHaveValue('Where is TR-1?')
    expect(screen.queryByRole('button', { name: 'Continue' })).toBeNull()
  })

  it('discards an interrupted question', async () => {
    const sent = serve({ 'GET /api/chats/c1': [cutOff()], [DISCARD]: [noContent()] })
    renderChat({ chatId: 'c1' })
    fireEvent.click(await screen.findByRole('button', { name: 'Discard' }))
    await settle()

    expect(screen.queryByText('Where is TR-1?')).toBeNull()
    expect(screen.queryByRole('alert')).toBeNull()
    expect(screen.getByRole('textbox', { name: 'Your question' })).toHaveFocus()
    expect(sent.at(-1)?.headers.get('X-CSRF-Token')).toBe(CSRF)
  })

  it.each([
    [404, 'no open question to continue', false],
    [500, 'internal error', true],
  ])('puts a question back when it was not discarded (%i)', async (status, detail, back) => {
    serve({ 'GET /api/chats/c1': [cutOff()], [DISCARD]: [json({ detail }, status)] })
    renderChat({ chatId: 'c1' })
    fireEvent.click(await screen.findByRole('button', { name: 'Discard' }))
    await settle()

    expect(screen.queryAllByRole('button', { name: 'Continue' })).toHaveLength(back ? 1 : 0)
    expect(screen.queryAllByRole('alert')).toHaveLength(back ? 1 : 0)
  })

  it('replaces an interrupted question with a new one', async () => {
    serve({
      'GET /api/chats/c1': [cutOff()],
      [ASK]: [answered(message('m2', 'Where is EX-1?', 'In room 2.'))],
    })
    renderChat({ chatId: 'c1' })
    await screen.findByRole('button', { name: 'Continue' })
    await askQuestion('Where is EX-1?')

    expect(await screen.findByText('In room 2.')).toBeInTheDocument()
    expect(screen.queryByText('Where is TR-1?')).toBeNull()
  })
})

// ADR-0023: an admin has every venue and picks some of them for a new chat, to test access.
describe('Chat for an admin', () => {
  it('starts a chat over the venues the admin chose', async () => {
    const sent = serve({
      'POST /api/chats': [json({ id: 'c6' }, 201)],
      'POST /api/chats/c6/messages': [answered(message('m1', 'Where is EX-1?', 'In room 2.'))],
    })
    renderChat({ venues: ['A', 'B', 'C'], admin: true })
    const menu = screen.getByRole('button', { name: 'Venues: All' })
    expect(menu).toHaveAttribute('aria-expanded', 'false')
    expect(screen.queryByRole('group', { name: 'Venues this chat searches' })).toBeNull()

    fireEvent.click(menu)

    expect(menu).toHaveAttribute('aria-expanded', 'true')
    const picker = screen.getByRole('group', { name: 'Venues this chat searches' })
    for (const venue of ['A', 'B', 'C']) {
      expect(within(picker).getByRole('checkbox', { name: `Venue ${venue}` })).toBeChecked()
    }

    fireEvent.click(within(picker).getByRole('checkbox', { name: 'Venue B' }))
    expect(menu).toHaveAccessibleName('Venues: A, C')
    await askQuestion('Where is EX-1?')

    expect(await screen.findByText('In room 2.')).toBeInTheDocument()
    expect(sent[0]?.body).toEqual({ venues: ['A', 'C'] })
    // The chat keeps its venues: no more choosing, and they are named at the top.
    expect(screen.queryByRole('button', { name: /^Venues:/ })).toBeNull()
    expect(screen.getByText('This chat searches:')).toHaveClass('sr-only')
    expect(screen.getByText('Venues A, C')).toBeInTheDocument()
  })

  it('closes the venue menu on Escape, a click outside or focus moving on', () => {
    serve({})
    renderChat({ venues: ['A', 'B'], admin: true })
    const menu = screen.getByRole('button', { name: 'Venues: All' })

    fireEvent.click(menu)
    screen.getByRole('checkbox', { name: 'Venue A' }).focus()
    fireEvent.keyDown(document, { key: 'Escape' })
    expect(menu).toHaveAttribute('aria-expanded', 'false')
    expect(menu).toHaveFocus()

    fireEvent.click(menu)
    fireEvent.pointerDown(screen.getByRole('textbox', { name: 'Your question' }))
    expect(menu).toHaveAttribute('aria-expanded', 'false')

    fireEvent.click(menu)
    fireEvent.blur(menu, { relatedTarget: screen.getByRole('textbox', { name: 'Your question' }) })
    expect(menu).toHaveAttribute('aria-expanded', 'false')
  })

  it('needs at least one venue', () => {
    serve({})
    renderChat({ venues: ['A', 'B'], admin: true })
    const box = screen.getByRole('textbox', { name: 'Your question' })
    fireEvent.change(box, { target: { value: 'Where is EX-1?' } })

    fireEvent.click(screen.getByRole('button', { name: 'Venues: All' }))
    fireEvent.click(screen.getByRole('checkbox', { name: 'Venue A' }))
    fireEvent.click(screen.getByRole('checkbox', { name: 'Venue B' }))

    expect(screen.getByRole('status')).toHaveTextContent('Choose at least one venue.')
    expect(screen.getByRole('button', { name: 'Venues: none' })).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Send' })).toBeDisabled()
  })

  it('names the venues of an opened chat', async () => {
    serve({
      'GET /api/chats/c1': [json({ chat: { id: 'c1', venues: ['B'] }, messages: [] })],
    })
    renderChat({ chatId: 'c1', venues: ['A', 'B', 'C'], admin: true })

    expect(await screen.findByText('Venue B')).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /^Venues:/ })).toBeNull()
    expect(screen.queryByRole('checkbox')).toBeNull()
  })
})

// ADR-0024: an answer can be copied, and rated with a thumb up or down.
describe('Answer actions', () => {
  const RATING = 'PUT /api/chats/c1/messages/m1/rating'

  function opened(changes: Record<string, unknown> = {}) {
    return chat('c1', { ...message('m1', 'Where is EX-1?', 'In room 2.'), ...changes })
  }

  it('rates an answer at once, changes the thumb, and takes it back', async () => {
    const sent = serve({
      'GET /api/chats/c1': [opened()],
      [RATING]: [noContent(), noContent(), noContent()],
    })
    renderChat({ chatId: 'c1' })
    const good = await screen.findByRole('button', { name: 'Good answer' })
    const bad = screen.getByRole('button', { name: 'Bad answer' })
    expect(good).toHaveAttribute('aria-pressed', 'false')
    expect(bad).toHaveAttribute('aria-pressed', 'false')

    fireEvent.click(good)
    expect(good).toHaveAttribute('aria-pressed', 'true')
    await settle()
    fireEvent.click(bad)
    expect(good).toHaveAttribute('aria-pressed', 'false')
    expect(bad).toHaveAttribute('aria-pressed', 'true')
    await settle()
    fireEvent.click(bad)
    expect(bad).toHaveAttribute('aria-pressed', 'false')
    await settle()

    const ratings = sent.filter((request) => request.key === RATING)
    expect(ratings.map((request) => request.body)).toEqual([
      { rating: 'up' },
      { rating: 'down' },
      { rating: null },
    ])
    expect(ratings.every((request) => request.headers.get('X-CSRF-Token') === CSRF)).toBe(true)
  })

  it('shows the rating a chat was saved with', async () => {
    serve({ 'GET /api/chats/c1': [opened({ rating: 'down' })] })
    renderChat({ chatId: 'c1' })

    expect(await screen.findByRole('button', { name: 'Bad answer' })).toHaveAttribute(
      'aria-pressed',
      'true',
    )
    expect(screen.getByRole('button', { name: 'Good answer' })).toHaveAttribute(
      'aria-pressed',
      'false',
    )
  })

  it('takes a rating back and says so when it cannot be saved', async () => {
    serve({
      'GET /api/chats/c1': [opened()],
      [RATING]: [json({ detail: 'internal error' }, 500)],
    })
    renderChat({ chatId: 'c1' })
    const good = await screen.findByRole('button', { name: 'Good answer' })

    fireEvent.click(good)
    await settle()

    expect(good).toHaveAttribute('aria-pressed', 'false')
    expect(screen.getByRole('status')).toHaveTextContent('Your rating could not be saved.')
  })

  it('hands a refused session back to the app when rating', async () => {
    serve({
      'GET /api/chats/c1': [opened()],
      [RATING]: [json({ detail: 'not signed in' }, 401)],
    })
    const { onSessionChanged } = renderChat({ chatId: 'c1' })

    fireEvent.click(await screen.findByRole('button', { name: 'Good answer' }))
    await settle()

    expect(onSessionChanged).toHaveBeenCalledOnce()
    expect(screen.getByRole('button', { name: 'Good answer' })).toHaveAttribute(
      'aria-pressed',
      'false',
    )
  })

  it('offers no actions for replies without an answer', async () => {
    serve({ 'GET /api/chats/c1': [opened({ outcome: 'no_answer', answer: 'I do not know.' })] })
    renderChat({ chatId: 'c1' })

    expect(await screen.findByText('I do not know.')).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Copy answer' })).toBeNull()
    expect(screen.queryByRole('button', { name: 'Good answer' })).toBeNull()
  })

  it('copies an answer without its citations', async () => {
    const parts = [
      { text: 'At most 4 hours.', cites: ['S1'] },
      { text: 'Ask the registrar first.', cites: ['T1'] },
    ]
    serve({
      'GET /api/chats/c1': [
        chat('c1', message('m1', 'How long?', 'x [S1] y [T1]', [DOCUMENT, LOOKUP], parts)),
      ],
    })
    const writeText = vi.fn<(text: string) => Promise<void>>(() => Promise.resolve())
    Object.defineProperty(navigator, 'clipboard', { value: { writeText }, configurable: true })
    try {
      renderChat({ chatId: 'c1' })
      const copy = await screen.findByRole('button', { name: 'Copy answer' })

      fireEvent.click(copy)
      await settle()

      expect(writeText).toHaveBeenCalledExactlyOnceWith(
        'At most 4 hours.\n\nAsk the registrar first.',
      )
      expect(screen.getByRole('status')).toHaveTextContent('Answer copied.')
      expect(copy).toHaveAttribute('data-tip', 'Copied')

      writeText.mockRejectedValueOnce(new Error('not allowed'))
      fireEvent.click(copy)
      await settle()

      expect(screen.getByRole('status')).toHaveTextContent('The answer could not be copied.')
    } finally {
      Reflect.deleteProperty(navigator, 'clipboard')
    }
  })
})

describe('Chat on a narrow screen', () => {
  it('has a menu and a new chat button at the top, and a shorter question box', async () => {
    const openMenu = vi.fn()
    const newChat = vi.fn()
    serve({})
    renderChat({ shell: { narrow: true, openMenu, newChat } })

    fireEvent.click(screen.getByRole('button', { name: 'Open menu' }))
    expect(openMenu).toHaveBeenCalledExactlyOnceWith(
      screen.getByRole('button', { name: 'Open menu' }),
    )
    fireEvent.click(screen.getByRole('button', { name: 'New chat' }))
    expect(newChat).toHaveBeenCalledOnce()
    expect(await screen.findByRole('textbox', { name: 'Your question' })).toHaveAttribute(
      'placeholder',
      'Ask about your venues…',
    )
    expect(screen.queryByText('Venue A')).toBeNull()
  })

  it('has neither on a wide screen, and names the venues searched instead', () => {
    serve({})
    renderChat()

    expect(screen.queryByRole('button', { name: 'Open menu' })).toBeNull()
    expect(screen.queryByRole('button', { name: 'New chat' })).toBeNull()
    expect(screen.getByRole('heading', { level: 1, name: 'New chat' })).toBeInTheDocument()
    expect(screen.getByText('Venue A')).toBeInTheDocument()
  })
})
