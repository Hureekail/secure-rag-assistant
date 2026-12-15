import { describe, expect, it } from 'vitest'

import type { ChatSummary } from '../chat/api.ts'
import { groupChats } from './chatGroups.ts'

const NOW = new Date(2026, 11, 14, 15, 30)

function chat(id: string, updatedAt: string): ChatSummary {
  return { id, title: id, venues: ['A'], updatedAt }
}

describe('groupChats', () => {
  it('groups chats by the day they were last asked in, keeping their order', () => {
    const chats = [
      chat('this morning', new Date(2026, 11, 14, 8, 0).toISOString()),
      chat('just after midnight', new Date(2026, 11, 14, 0, 5).toISOString()),
      chat('yesterday', new Date(2026, 11, 13, 23, 55).toISOString()),
      chat('a week ago', new Date(2026, 11, 7, 9, 0).toISOString()),
      chat('eight days ago', new Date(2026, 11, 6, 9, 0).toISOString()),
      chat('last month', new Date(2026, 10, 14, 9, 0).toISOString()),
      chat('last year', new Date(2025, 11, 1, 9, 0).toISOString()),
    ]

    expect(groupChats(chats, NOW)).toEqual([
      { label: 'Today', chats: [chats[0], chats[1]] },
      { label: 'Previous 7 days', chats: [chats[2], chats[3]] },
      { label: 'Previous 30 days', chats: [chats[4], chats[5]] },
      { label: 'Older', chats: [chats[6]] },
    ])
  })

  it('leaves out empty groups and puts an unreadable date last', () => {
    const chats = [chat('today', NOW.toISOString()), chat('broken', 'not a date')]

    expect(groupChats(chats, NOW).map((group) => group.label)).toEqual(['Today', 'Older'])
    expect(groupChats([], NOW)).toEqual([])
  })
})
