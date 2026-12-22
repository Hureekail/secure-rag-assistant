import { act, fireEvent, render, screen, within } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'

import { App } from './App.tsx'
import { REPORT } from './admin/report.fixture.ts'
import { answered } from './test/events.ts'
import { setNarrowScreen } from './test/media.ts'

const SIGNED_IN = {
  authenticated: true,
  username: 'anna',
  venues: ['A'],
  tools: ['get_exhibit', 'get_transport'],
  roles: [],
  csrf_token: 'csrf-token-of-annas-session',
  expires_at: '2026-12-03T17:00:00Z',
}
const SIGNED_OUT = { authenticated: false }
const ADMIN = {
  ...SIGNED_IN,
  username: 'admin',
  venues: ['A', 'B', 'C'],
  roles: ['admin'],
}

const OLD_CHAT = '0b6f2c1e-8a4d-4f7e-9c3b-2d5e6f7a8b9c'
const NEW_CHAT = '1c7a3d2f-9b5e-4a8f-8d4c-3e6f7a8b9c0d'
const CHATS = [
  {
    id: OLD_CHAT,
    title: 'How long may a crate wait?',
    venues: ['A'],
    created_at: '2026-12-01T09:00:00Z',
    updated_at: '2026-12-01T09:05:00Z',
  },
]
const MESSAGE = {
  id: 'm1',
  question: 'How long may a crate wait?',
  answer: 'At most 12 hours.',
  outcome: 'answered',
  parts: [],
  sources: [],
  created_at: '2026-12-01T09:05:00Z',
}
const MY_STATS = {
  days: 7,
  generated_at: '2026-12-14T10:00:00Z',
  bucket: 'day',
  summary: {
    questions: 4,
    answered: 3,
    no_answer: 1,
    blocked: 0,
    i_dont_know_rate: 0.25,
    average_ms: 4200,
    p95_ms: 9100,
    input_tokens: 5120,
    output_tokens: 410,
  },
  timeline: [],
}

function json(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { 'Content-Type': 'application/json' },
  })
}

let chatList: unknown[] = []

/** Answers requests in order; the sidebar's chat list and "My stats" answer from fixtures. */
function serve(...responses: Response[]) {
  const fetchMock = vi.fn<typeof fetch>((input, init) => {
    if (input === '/api/chats' && (init?.method ?? 'GET') === 'GET') {
      return Promise.resolve(json({ items: chatList }))
    }
    if (input === '/api/me/stats?days=7') {
      return Promise.resolve(json(MY_STATS))
    }
    const response = responses.shift()
    const path = typeof input === 'string' ? input : 'a request'
    return response === undefined
      ? Promise.reject(new Error(`no response for ${path}`))
      : Promise.resolve(response)
  })
  vi.stubGlobal('fetch', fetchMock)
  return fetchMock
}

afterEach(() => {
  window.history.replaceState(null, '', '/')
  chatList = []
})

function urls(fetchMock: ReturnType<typeof serve>): unknown[] {
  return fetchMock.mock.calls.map(([url]) => url)
}

describe('App', () => {
  it('shows the product name as the page heading', async () => {
    serve(json(SIGNED_OUT))
    render(<App />)

    expect(
      screen.getByRole('heading', { level: 1, name: 'Safe exhibition assistant' }),
    ).toBeInTheDocument()
    await screen.findByRole('link', { name: 'Sign in' })
  })

  it('offers sign-in through the back end when nobody is signed in', async () => {
    const fetchMock = serve(json(SIGNED_OUT))
    render(<App />)

    const link = await screen.findByRole('link', { name: 'Sign in' })

    expect(link).toHaveAttribute('href', '/api/auth/login')
    expect(fetchMock).toHaveBeenCalledOnce()
    expect(fetchMock.mock.lastCall?.[0]).toBe('/api/auth/session')
  })

  it('shows who is signed in with their venues and lookups', async () => {
    serve(json(SIGNED_IN))
    render(<App />)

    expect(await screen.findByText('anna')).toBeInTheDocument()
    expect(screen.getByText('Venue A · Exhibit records, Transport records')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Sign out' })).toBeEnabled()
    expect(screen.queryByRole('link', { name: 'Sign in' })).not.toBeInTheDocument()
  })

  it('opens the chat once signed in', async () => {
    serve(json(SIGNED_IN))
    render(<App />)

    expect(await screen.findByRole('textbox', { name: 'Your question' })).toBeEnabled()
    expect(await screen.findByText(/Under every part of an answer/)).toBeInTheDocument()
  })

  it('tells a user without venues to ask for access and offers no chat', async () => {
    serve(json({ ...SIGNED_IN, venues: [], tools: [] }))
    render(<App />)

    expect(await screen.findByText(/Ask your administrator/)).toBeInTheDocument()
    expect(screen.queryByRole('textbox', { name: 'Your question' })).not.toBeInTheDocument()
  })

  it('lets an admin chat over chosen venues and open the dashboard', async () => {
    serve(json(ADMIN), json(REPORT))
    render(<App />)

    // ADR-0023: the admin works with the assistant like any user, choosing venues to test.
    expect(await screen.findByRole('button', { name: 'Venues: All' })).toBeInTheDocument()
    expect(screen.getByRole('textbox', { name: 'Your question' })).toBeEnabled()
    expect(screen.getByText('Admin · Venues A, B, C')).toBeInTheDocument()

    fireEvent.click(screen.getByRole('link', { name: 'Dashboard' }))

    expect(await screen.findByRole('heading', { level: 1, name: 'Dashboard' })).toBeInTheDocument()
    expect(await screen.findByText('Limit reached')).toBeInTheDocument()
    expect(window.location.pathname).toBe('/dashboard')
    expect(screen.getByRole('link', { name: 'Dashboard' })).toHaveAttribute('aria-current', 'page')
    expect(screen.queryByRole('textbox', { name: 'Your question' })).not.toBeInTheDocument()
  })

  it('opens the dashboard by its address for an admin', async () => {
    window.history.replaceState(null, '', '/dashboard')
    serve(json(ADMIN), json(REPORT))
    render(<App />)

    expect(await screen.findByRole('tab', { name: 'Overview' })).toBeInTheDocument()
  })

  it('shows other users no dashboard, not even by its address', async () => {
    window.history.replaceState(null, '', '/dashboard')
    const fetchMock = serve(json(SIGNED_IN))
    render(<App />)

    expect(await screen.findByText(/The dashboard is for admins/)).toBeInTheDocument()
    expect(screen.queryByRole('link', { name: 'Dashboard' })).not.toBeInTheDocument()
    expect(screen.queryByRole('tab', { name: 'Overview' })).not.toBeInTheDocument()
    expect(urls(fetchMock)).not.toContain('/api/admin/metrics?days=7')
  })

  it('lists past chats and opens one by its address', async () => {
    chatList = CHATS
    const fetchMock = serve(json(SIGNED_IN), json({ chat: CHATS[0], messages: [MESSAGE] }))
    render(<App />)

    const chats = await screen.findByRole('group', { name: 'Chats' })
    fireEvent.click(await within(chats).findByRole('link', { name: /How long may a crate wait/ }))

    expect(await screen.findByText('At most 12 hours.')).toBeInTheDocument()
    expect(window.location.pathname).toBe(`/chats/${OLD_CHAT}`)
    expect(within(chats).getByRole('link')).toHaveAttribute('aria-current', 'page')
    expect(urls(fetchMock)).toContain(`/api/chats/${OLD_CHAT}`)
  })

  it('starts a new chat from the sidebar and follows the browser history', async () => {
    window.history.replaceState(null, '', `/chats/${OLD_CHAT}`)
    chatList = CHATS
    serve(json(SIGNED_IN), json({ chat: CHATS[0], messages: [MESSAGE] }))
    render(<App />)
    expect(await screen.findByText('At most 12 hours.')).toBeInTheDocument()

    fireEvent.click(screen.getByRole('button', { name: 'New chat' }))

    expect(window.location.pathname).toBe('/')
    expect(screen.queryByText('At most 12 hours.')).not.toBeInTheDocument()
    expect(screen.getByText(/Under every part of an answer/)).toBeInTheDocument()

    serve(json({ chat: CHATS[0], messages: [MESSAGE] }))
    act(() => {
      window.history.back()
    })

    expect(await screen.findByText('At most 12 hours.')).toBeInTheDocument()
    expect(window.location.pathname).toBe(`/chats/${OLD_CHAT}`)
  })

  it('gives a new chat its address and lists it once asked', async () => {
    const fetchMock = serve(
      json(SIGNED_IN),
      json({ id: NEW_CHAT, title: null, venues: ['A'] }, 201),
      answered({ ...MESSAGE, id: 'm2' }),
    )
    render(<App />)
    const box = await screen.findByRole('textbox', { name: 'Your question' })
    chatList = [{ ...CHATS[0], id: NEW_CHAT }]

    fireEvent.change(box, { target: { value: 'How long may a crate wait?' } })
    fireEvent.click(screen.getByRole('button', { name: 'Send' }))

    expect(await screen.findByText('At most 12 hours.')).toBeInTheDocument()
    expect(window.location.pathname).toBe(`/chats/${NEW_CHAT}`)
    const chats = screen.getByRole('group', { name: 'Chats' })
    expect(await within(chats).findByRole('link')).toHaveAttribute('aria-current', 'page')
    // The chat stays on screen as it is: it is not loaded again.
    expect(urls(fetchMock)).not.toContain(`/api/chats/${NEW_CHAT}`)
  })

  it('shows users their own stats', async () => {
    const fetchMock = serve(json(SIGNED_IN))
    render(<App />)

    fireEvent.click(await screen.findByRole('link', { name: 'My stats' }))

    expect(await screen.findByRole('heading', { name: 'My stats' })).toBeInTheDocument()
    expect(await screen.findByRole('group', { name: '“I don’t know” rate' })).toHaveTextContent(
      '25 %',
    )
    expect(screen.getByRole('group', { name: 'Average answer time' })).toHaveTextContent('4.2 s')
    expect(window.location.pathname).toBe('/stats')
    expect(urls(fetchMock)).not.toContain('/api/admin/metrics?days=7')
  })

  // ADR-0024: the sidebar closes to a rail of icons, and stays so in this browser.
  it('closes the sidebar to a rail and opens it again, remembering the choice', async () => {
    serve(json(SIGNED_IN))
    const { unmount } = render(<App />)

    fireEvent.click(await screen.findByRole('button', { name: 'Close sidebar' }))

    const open = screen.getByRole('button', { name: 'Open sidebar' })
    expect(open).toHaveFocus()
    expect(window.localStorage.getItem('sidebar')).toBe('rail')
    expect(screen.queryByRole('group', { name: 'Chats' })).not.toBeInTheDocument()
    expect(screen.getByRole('link', { name: 'My stats' })).toHaveAttribute('data-tip', 'My stats')
    expect(screen.getByRole('img', { name: 'Signed in as anna' })).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Sign out' })).toBeEnabled()
    unmount()

    serve(json(SIGNED_IN))
    render(<App />)
    fireEvent.click(await screen.findByRole('button', { name: 'Open sidebar' }))

    expect(screen.getByRole('button', { name: 'Close sidebar' })).toHaveFocus()
    expect(window.localStorage.getItem('sidebar')).toBe('open')
    expect(await screen.findByRole('group', { name: 'Chats' })).toBeInTheDocument()
  })

  it('switches between light and dark and keeps the choice', async () => {
    serve(json(SIGNED_IN))
    render(<App />)

    fireEvent.click(await screen.findByRole('button', { name: 'Switch to dark mode' }))

    expect(document.documentElement.dataset.theme).toBe('dark')
    expect(window.localStorage.getItem('theme')).toBe('dark')
    fireEvent.click(screen.getByRole('button', { name: 'Switch to light mode' }))
    expect(document.documentElement.dataset.theme).toBe('light')
    expect(window.localStorage.getItem('theme')).toBe('light')
  })

  it('opens the sidebar as a drawer over the page on a narrow screen', async () => {
    setNarrowScreen(true)
    serve(json(SIGNED_IN))
    render(<App />)

    const menu = await screen.findByRole('button', { name: 'Open menu' })
    expect(screen.queryByRole('navigation')).not.toBeInTheDocument()

    fireEvent.click(menu)

    expect(screen.getByRole('navigation', { name: 'Chats and pages' })).toBeVisible()
    expect(screen.getByRole('button', { name: 'Close menu' })).toHaveFocus()
    expect(document.querySelector('main')).toHaveAttribute('inert')

    fireEvent.keyDown(document, { key: 'Escape' })

    expect(screen.queryByRole('navigation')).not.toBeInTheDocument()
    expect(document.querySelector('main')).not.toHaveAttribute('inert')
    expect(menu).toHaveFocus()

    // A page opened from the drawer closes it.
    fireEvent.click(menu)
    fireEvent.click(screen.getByRole('link', { name: 'My stats' }))

    expect(screen.queryByRole('navigation')).not.toBeInTheDocument()
    expect(await screen.findByRole('heading', { level: 1, name: 'My stats' })).toBeInTheDocument()

    // A window made wide shows the sidebar beside the page again.
    fireEvent.click(screen.getByRole('button', { name: 'Open menu' }))
    act(() => {
      setNarrowScreen(false)
    })

    expect(screen.getByRole('button', { name: 'Close sidebar' })).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Open menu' })).not.toBeInTheDocument()
    expect(document.querySelector('main')).not.toHaveAttribute('inert')
  })

  it('signs out with the session CSRF token', async () => {
    const fetchMock = serve(json(SIGNED_IN), new Response(null, { status: 204 }))
    render(<App />)

    fireEvent.click(await screen.findByRole('button', { name: 'Sign out' }))

    expect(await screen.findByRole('link', { name: 'Sign in' })).toBeInTheDocument()
    const [url, init] = fetchMock.mock.lastCall ?? []
    expect(url).toBe('/api/auth/logout')
    expect(init?.method).toBe('POST')
    expect(init?.headers).toEqual({ 'X-CSRF-Token': 'csrf-token-of-annas-session' })
  })

  it('stays signed in and says so when sign-out fails', async () => {
    serve(json(SIGNED_IN), json({ detail: 'missing or invalid CSRF token' }, 403), json(SIGNED_IN))
    render(<App />)

    fireEvent.click(await screen.findByRole('button', { name: 'Sign out' }))

    expect(await screen.findByRole('alert')).toHaveTextContent('Sign-out did not complete')
    expect(await screen.findByRole('button', { name: 'Sign out' })).toBeEnabled()
  })

  it.each([
    ['failed', 'Sign-in did not complete'],
    ['unavailable', 'The sign-in service is not reachable'],
  ])('explains a %s sign-in and removes the notice from the address', async (value, text) => {
    window.history.replaceState(null, '', `/?login=${value}&lang=de#top`)
    serve(json(SIGNED_OUT))
    render(<App />)

    expect(screen.getByRole('alert')).toHaveTextContent(text)
    await screen.findByRole('link', { name: 'Sign in' })
    expect(`${window.location.search}${window.location.hash}`).toBe('?lang=de#top')
  })

  it('ignores an unknown sign-in notice', async () => {
    window.history.replaceState(null, '', '/?login=%3Cscript%3E')
    serve(json(SIGNED_OUT))
    render(<App />)

    await screen.findByRole('link', { name: 'Sign in' })
    expect(screen.queryByRole('alert')).not.toBeInTheDocument()
  })

  it('offers a retry when the back end is unreachable', async () => {
    serve(json({ detail: 'sign-in service unavailable' }, 503), json(SIGNED_IN))
    render(<App />)

    fireEvent.click(await screen.findByRole('button', { name: 'Try again' }))

    expect(await screen.findByText('anna')).toBeInTheDocument()
  })

  it('never treats a malformed session response as signed in', async () => {
    serve(json({ ...SIGNED_IN, venues: 'A' }))
    render(<App />)

    expect(await screen.findByText('The assistant is not reachable right now.')).toBeInTheDocument()
    expect(screen.queryByText('anna')).not.toBeInTheDocument()
  })
})
