/**
 * The pages of the signed-in app and their addresses (ADR-0023). The back end's web server
 * answers every path with the app, so each page can be opened, reloaded and shared by address.
 */

export type Route =
  | { readonly page: 'chat'; readonly chatId: string | null } // null: a new chat
  | { readonly page: 'stats' }
  | { readonly page: 'dashboard' }

export const NEW_CHAT: Route = { page: 'chat', chatId: null }

// Chat IDs are UUIDs; any other address opens a new chat.
const CHAT_PATH = /^\/chats\/([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})\/?$/i

export function parseRoute(pathname: string): Route {
  const chat = CHAT_PATH.exec(pathname)
  if (chat?.[1] !== undefined) {
    return { page: 'chat', chatId: chat[1].toLowerCase() }
  }
  switch (pathname.replace(/\/+$/, '')) {
    case '/stats':
      return { page: 'stats' }
    case '/dashboard':
      return { page: 'dashboard' }
    default:
      return NEW_CHAT
  }
}

export function routePath(route: Route): string {
  switch (route.page) {
    case 'chat':
      return route.chatId === null ? '/' : `/chats/${encodeURIComponent(route.chatId)}`
    case 'stats':
      return '/stats'
    case 'dashboard':
      return '/dashboard'
  }
}
