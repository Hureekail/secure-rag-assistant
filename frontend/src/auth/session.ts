/**
 * The signed-in user, as the back end reports it.
 *
 * Tokens never reach the browser: the session lives in an HttpOnly cookie, and only the back end
 * talks to the SSO and the existing systems. Requests that change state carry the session's CSRF
 * token in a header, which a page on another site cannot read or set.
 */

export interface SignedIn {
  readonly authenticated: true
  readonly username: string
  readonly venues: readonly string[]
  readonly tools: readonly string[]
  /** Roles from the SSO groups; "admin" opens the metrics page. */
  readonly roles: readonly string[]
  readonly csrfToken: string
  readonly expiresAt: string
}

export interface SignedOut {
  readonly authenticated: false
}

export type Session = SignedIn | SignedOut

export type LoginNotice = 'failed' | 'unavailable'

export const LOGIN_URL = '/api/auth/login'
const SESSION_URL = '/api/auth/session'
const LOGOUT_URL = '/api/auth/logout'
const CSRF_HEADER = 'X-CSRF-Token'

export class AuthRequestError extends Error {
  override name = 'AuthRequestError'
}

function isStringArray(value: unknown): value is string[] {
  return Array.isArray(value) && value.every((item) => typeof item === 'string')
}

/** Check the shape of the session response; anything unexpected is an error, never a session. */
export function parseSession(body: unknown): Session {
  if (typeof body === 'object' && body !== null) {
    const data = body as Record<string, unknown>
    if (data.authenticated === false) {
      return { authenticated: false }
    }
    const { username, venues, tools, roles, csrf_token: csrfToken, expires_at: expiresAt } = data
    if (
      data.authenticated === true &&
      typeof username === 'string' &&
      isStringArray(venues) &&
      isStringArray(tools) &&
      isStringArray(roles) &&
      typeof csrfToken === 'string' &&
      typeof expiresAt === 'string'
    ) {
      return { authenticated: true, username, venues, tools, roles, csrfToken, expiresAt }
    }
  }
  throw new AuthRequestError('Unexpected session response')
}

export async function fetchSession(signal: AbortSignal): Promise<Session> {
  const response = await fetch(SESSION_URL, {
    headers: { Accept: 'application/json' },
    credentials: 'same-origin',
    cache: 'no-store',
    signal,
  })
  if (!response.ok) {
    throw new AuthRequestError(`Session check answered ${String(response.status)}`)
  }
  return parseSession(await response.json())
}

export async function signOut(csrfToken: string): Promise<void> {
  const response = await fetch(LOGOUT_URL, {
    method: 'POST',
    headers: { [CSRF_HEADER]: csrfToken },
    credentials: 'same-origin',
  })
  if (response.status !== 204) {
    throw new AuthRequestError(`Sign-out answered ${String(response.status)}`)
  }
}

/** The notice the back end added to the address after a login that did not complete. */
export function loginNotice(search: string): LoginNotice | null {
  const value = new URLSearchParams(search).get('login')
  return value === 'failed' || value === 'unavailable' ? value : null
}

/** The address without the login notice, so that reloading the page does not repeat it. */
export function withoutLoginNotice(href: string): string {
  const url = new URL(href)
  url.searchParams.delete('login')
  return `${url.pathname}${url.search}${url.hash}`
}

export function isAdmin(session: SignedIn): boolean {
  return session.roles.includes('admin')
}
