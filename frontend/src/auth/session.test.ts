import { describe, expect, it } from 'vitest'

import { loginNotice, parseSession, withoutLoginNotice } from './session.ts'

describe('parseSession', () => {
  it('reads a signed-in session', () => {
    expect(
      parseSession({
        authenticated: true,
        username: 'claire',
        venues: ['A', 'C'],
        tools: ['get_exhibit'],
        roles: ['admin'],
        csrf_token: 'token',
        expires_at: '2026-12-03T17:00:00Z',
      }),
    ).toEqual({
      authenticated: true,
      username: 'claire',
      venues: ['A', 'C'],
      tools: ['get_exhibit'],
      roles: ['admin'],
      csrfToken: 'token',
      expiresAt: '2026-12-03T17:00:00Z',
    })
  })

  it('reads a signed-out answer', () => {
    expect(parseSession({ authenticated: false })).toEqual({ authenticated: false })
  })

  it.each([
    null,
    'signed in',
    [],
    {},
    { authenticated: 'true', username: 'anna' },
    { authenticated: true },
    { authenticated: true, username: 'anna', venues: ['A', 1], tools: [], csrf_token: 't', expires_at: 'x' },
    { authenticated: true, username: 'anna', venues: ['A'], tools: [], expires_at: 'x' },
    { authenticated: true, username: 'anna', venues: [], tools: [], csrf_token: 't', expires_at: 'x' },
    { authenticated: true, username: 'a', venues: [], tools: [], roles: [1], csrf_token: 't', expires_at: 'x' },
  ])('refuses %j', (body) => {
    expect(() => parseSession(body)).toThrow('Unexpected session response')
  })
})

describe('login notices', () => {
  it.each([
    ['?login=failed', 'failed'],
    ['?login=unavailable', 'unavailable'],
    ['?login=other', null],
    ['', null],
  ])('reads %j as %j', (search, notice) => {
    expect(loginNotice(search)).toBe(notice)
  })

  it('removes only the notice from the address', () => {
    expect(withoutLoginNotice('http://localhost:8080/?login=failed&lang=fr#chat')).toBe(
      '/?lang=fr#chat',
    )
    expect(withoutLoginNotice('http://localhost:8080/?login=failed')).toBe('/')
  })
})
