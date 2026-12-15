import type { ChatSummary } from '../chat/api.ts'

export interface ChatGroup {
  readonly label: string
  readonly chats: readonly ChatSummary[]
}

const DAY_MS = 86_400_000

/**
 * The chats under "Today", "Previous 7 days", "Previous 30 days" and "Older", by the day they
 * were last asked in, here; the order within a group stays as given, newest first.
 */
export function groupChats(chats: readonly ChatSummary[], now: Date = new Date()): ChatGroup[] {
  const today = new Date(now.getFullYear(), now.getMonth(), now.getDate()).getTime()
  const bounds = [
    { label: 'Today', from: today },
    { label: 'Previous 7 days', from: today - 7 * DAY_MS },
    { label: 'Previous 30 days', from: today - 30 * DAY_MS },
    { label: 'Older', from: -Infinity },
  ]
  const grouped = bounds.map((bound) => ({ label: bound.label, chats: [] as ChatSummary[] }))
  for (const chat of chats) {
    const at = new Date(chat.updatedAt).getTime()
    const index = Number.isNaN(at) ? bounds.length - 1 : bounds.findIndex(({ from }) => at >= from)
    grouped[index]?.chats.push(chat)
  }
  return grouped.filter((group) => group.chats.length > 0)
}
