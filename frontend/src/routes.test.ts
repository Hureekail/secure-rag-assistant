import { describe, expect, it } from 'vitest'

import { NEW_CHAT, parseRoute, routePath } from './routes.ts'

const ID = '0b6f2c1e-8a4d-4f7e-9c3b-2d5e6f7a8b9c'

describe('routes', () => {
  it.each([
    ['/', NEW_CHAT],
    [`/chats/${ID}`, { page: 'chat', chatId: ID }],
    [`/chats/${ID.toUpperCase()}/`, { page: 'chat', chatId: ID }],
    ['/stats', { page: 'stats' }],
    ['/stats/', { page: 'stats' }],
    ['/dashboard', { page: 'dashboard' }],
  ])('reads %s', (path, route) => {
    expect(parseRoute(path)).toEqual(route)
  })

  it.each(['/chats/1', '/chats/../api', `/chats/${ID}/x`, '/unknown', '/api/chats'])(
    'opens a new chat for any other address: %s',
    (path) => {
      expect(parseRoute(path)).toEqual(NEW_CHAT)
    },
  )

  it('writes each page back to its address', () => {
    for (const path of ['/', `/chats/${ID}`, '/stats', '/dashboard']) {
      expect(routePath(parseRoute(path))).toBe(path)
    }
  })
})
