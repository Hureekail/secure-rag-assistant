import {
  ChartColumn,
  Landmark,
  LayoutDashboard,
  LogOut,
  MessageSquare,
  Moon,
  PanelLeftClose,
  PanelLeftOpen,
  Plus,
  Sun,
  X,
} from 'lucide-react'
import { useEffect, useId, useRef, useState, type MouseEvent, type ReactNode } from 'react'

import { isAdmin, type SignedIn } from '../auth/session.ts'
import { ChatRequestError, listChats, type ChatSummary } from '../chat/api.ts'
import { toolName, venueNames } from '../chat/labels.ts'
import { NEW_CHAT, routePath, type Route } from '../routes.ts'
import { groupChats } from './chatGroups.ts'
import { useTheme } from './theme.ts'

type Loaded = { readonly chats: readonly ChatSummary[] } | { readonly failed: true }

/**
 * How the sidebar shows: open beside the page, closed to a slim rail of icons, or, on narrow
 * screens, a drawer over the page that is hidden until its menu button opens it.
 */
export type SidebarMode = 'expanded' | 'rail' | 'drawer' | 'hidden'

interface SidebarProps {
  readonly session: SignedIn
  readonly route: Route
  readonly mode: SidebarMode
  /** Changes whenever a chat was started or asked in, to list the chats again. */
  readonly version: number
  readonly signingOut: boolean
  readonly onOpen: (route: Route) => void
  /** Opens or closes the sidebar beside the page. */
  readonly onToggle: () => void
  /** Closes the drawer. */
  readonly onClose: () => void
  readonly onSignOut: () => void
  /** Called when the back end no longer accepts the session; must keep its identity. */
  readonly onSessionChanged: () => void
}

/**
 * The signed-in user's chats and pages (ADR-0023, ADR-0024): start a chat, open a past one, see
 * one's own numbers and, for admins only, the dashboard; the account, theme and sign-out at the
 * bottom. Links stay links, so they open in a new tab too.
 */
export function Sidebar({
  session,
  route,
  mode,
  version,
  signingOut,
  onOpen,
  onToggle,
  onClose,
  onSignOut,
  onSessionChanged,
}: SidebarProps) {
  const [loaded, setLoaded] = useState<Loaded | null>(null)
  const [retry, setRetry] = useState(0)
  const toggleButton = useRef<HTMLButtonElement>(null)
  const closeButton = useRef<HTMLButtonElement>(null)
  const toggled = useRef(false)
  const shownMode = useRef<SidebarMode | null>(null)

  // A new version or a retry lists the chats again; the list shown stays until then.
  useEffect(() => {
    const controller = new AbortController()
    listChats(controller.signal).then(
      (chats) => {
        if (!controller.signal.aborted) {
          setLoaded({ chats })
        }
      },
      (error: unknown) => {
        if (controller.signal.aborted) {
          return
        }
        if (error instanceof ChatRequestError && error.status === 401) {
          onSessionChanged()
          return
        }
        setLoaded({ failed: true })
      },
    )
    return () => {
      controller.abort()
    }
  }, [version, retry, onSessionChanged])

  // The open and close buttons swap places: focus follows to the one now shown.
  useEffect(() => {
    const changed = shownMode.current !== null && shownMode.current !== mode
    shownMode.current = mode
    if (mode === 'drawer') {
      closeButton.current?.focus()
    } else if (changed && toggled.current) {
      toggleButton.current?.focus()
    }
    if (changed) {
      toggled.current = false
    }
  }, [mode])

  function toggle() {
    toggled.current = true
    onToggle()
  }

  const admin = isAdmin(session)
  const newChat = () => {
    onOpen(NEW_CHAT)
  }

  if (mode === 'rail') {
    return (
      <nav id="sidebar" className="sidebar sidebar--rail" aria-label="Chats and pages">
        <button
          ref={toggleButton}
          type="button"
          className="icon-button"
          aria-label="Open sidebar"
          data-tip="Open sidebar"
          data-tip-side="right"
          onClick={toggle}
        >
          <PanelLeftOpen size={18} aria-hidden />
        </button>
        <button
          type="button"
          className="icon-button rail-new"
          aria-label="New chat"
          data-tip="New chat"
          data-tip-side="right"
          onClick={newChat}
        >
          <Plus size={18} aria-hidden />
        </button>
        <Pages route={route} admin={admin} onOpen={onOpen} rail />
        <span className="spacer" />
        <ThemeButton side="right" />
        <SignOutButton signingOut={signingOut} onSignOut={onSignOut} side="right" />
        <span
          className={admin ? 'avatar avatar--admin' : 'avatar'}
          role="img"
          aria-label={`Signed in as ${session.username}`}
          data-tip={session.username}
          data-tip-side="right"
        >
          {initial(session.username)}
        </span>
      </nav>
    )
  }

  const drawer = mode === 'drawer'
  return (
    <nav id="sidebar" className="sidebar" aria-label="Chats and pages" hidden={mode === 'hidden'}>
      <div className="sidebar__brand">
        <span className="brand-mark" aria-hidden="true">
          <Landmark size={16} />
        </span>
        <span className="sidebar__name">Safe exhibition assistant</span>
        {drawer ? (
          <button
            ref={closeButton}
            type="button"
            className="icon-button icon-button--large"
            aria-label="Close menu"
            onClick={onClose}
          >
            <X size={20} aria-hidden />
          </button>
        ) : (
          <button
            ref={toggleButton}
            type="button"
            className="icon-button"
            aria-label="Close sidebar"
            data-tip="Close sidebar"
            onClick={toggle}
          >
            <PanelLeftClose size={18} aria-hidden />
          </button>
        )}
      </div>

      <button type="button" className="new-chat" onClick={newChat}>
        <Plus size={18} aria-hidden />
        New chat
      </button>

      <Pages route={route} admin={admin} onOpen={onOpen} />

      <ChatList
        loaded={loaded}
        route={route}
        onOpen={onOpen}
        onRetry={() => {
          setRetry((count) => count + 1)
        }}
      />

      <div className="account">
        <span className={admin ? 'avatar avatar--admin' : 'avatar'} aria-hidden="true">
          {initial(session.username)}
        </span>
        <div className="account__who">
          <p className="account__name">{session.username}</p>
          <p className="account__role" title={roleLine(session, admin)}>
            {roleLine(session, admin)}
          </p>
        </div>
        <ThemeButton />
        <SignOutButton signingOut={signingOut} onSignOut={onSignOut} />
      </div>
    </nav>
  )
}

function initial(username: string): string {
  return username.slice(0, 1).toUpperCase()
}

/** "Venue B · Exhibit records" for a user, "Admin · Venues A, B, C" for an admin. */
function roleLine(session: SignedIn, admin: boolean): string {
  const venues = venueNames(session.venues)
  if (admin) {
    return `Admin · ${venues}`
  }
  const tools = session.tools.map(toolName).join(', ')
  return tools === '' ? venues : `${venues} · ${tools}`
}

function Pages({
  route,
  admin,
  onOpen,
  rail = false,
}: {
  route: Route
  admin: boolean
  onOpen: (route: Route) => void
  rail?: boolean
}) {
  return (
    <ul className="nav-list" aria-label="Pages">
      <li>
        <PageLink
          route={{ page: 'stats' }}
          current={route.page === 'stats'}
          onOpen={onOpen}
          label={rail ? 'My stats' : undefined}
        >
          <ChartColumn size={18} aria-hidden />
          {!rail && <span className="nav-item__text">My stats</span>}
        </PageLink>
      </li>
      {admin && (
        <li>
          <PageLink
            route={{ page: 'dashboard' }}
            current={route.page === 'dashboard'}
            onOpen={onOpen}
            label={rail ? 'Dashboard' : undefined}
          >
            <LayoutDashboard size={18} aria-hidden />
            {!rail && (
              <>
                <span className="nav-item__text">Dashboard</span>
                <span className="badge" aria-hidden="true">
                  Admin
                </span>
              </>
            )}
          </PageLink>
        </li>
      )}
    </ul>
  )
}

function ChatList({
  loaded,
  route,
  onOpen,
  onRetry,
}: {
  loaded: Loaded | null
  route: Route
  onOpen: (route: Route) => void
  onRetry: () => void
}) {
  const id = useId()
  const groups = loaded !== null && 'chats' in loaded ? groupChats(loaded.chats) : []
  const activeChat = route.page === 'chat' ? route.chatId : undefined

  return (
    <div className="sidebar__chats" role="group" aria-labelledby={`${id}-chats`}>
      <h2 id={`${id}-chats`} className={groups.length > 0 ? 'sr-only' : 'sidebar__label'}>
        Chats
      </h2>
      {loaded === null ? (
        <p className="sidebar__note">Loading your chats…</p>
      ) : 'failed' in loaded ? (
        <div className="sidebar__note">
          <p>Your chats could not be loaded.</p>
          <button
            type="button"
            className="button button--secondary button--small"
            onClick={onRetry}
          >
            Try again
          </button>
        </div>
      ) : groups.length === 0 ? (
        <p className="sidebar__empty">
          <MessageSquare size={16} aria-hidden />
          <span>No chats yet. Your questions will be kept here.</span>
        </p>
      ) : (
        groups.map((group, index) => (
          <div key={group.label} className="sidebar__group">
            <h3 id={`${id}-group-${String(index)}`} className="sidebar__label">
              {group.label}
            </h3>
            <ul className="nav-list" aria-labelledby={`${id}-group-${String(index)}`}>
              {group.chats.map((chat) => (
                <li key={chat.id}>
                  <PageLink
                    route={{ page: 'chat', chatId: chat.id }}
                    current={chat.id === activeChat}
                    onOpen={onOpen}
                  >
                    <span className="nav-item__text">{chat.title ?? 'New chat'}</span>
                  </PageLink>
                </li>
              ))}
            </ul>
          </div>
        ))
      )}
    </div>
  )
}

function ThemeButton({ side }: { side?: 'right' }) {
  const [theme, toggle] = useTheme()
  const dark = theme === 'dark'
  return (
    <button
      type="button"
      className="icon-button"
      aria-label={dark ? 'Switch to light mode' : 'Switch to dark mode'}
      data-tip={dark ? 'Light mode' : 'Dark mode'}
      data-tip-side={side}
      onClick={toggle}
    >
      {dark ? <Sun size={18} aria-hidden /> : <Moon size={18} aria-hidden />}
    </button>
  )
}

function SignOutButton({
  signingOut,
  onSignOut,
  side,
}: {
  signingOut: boolean
  onSignOut: () => void
  side?: 'right'
}) {
  return (
    <button
      type="button"
      className="icon-button"
      aria-label="Sign out"
      data-tip="Sign out"
      data-tip-side={side}
      data-tip-align={side === undefined ? 'end' : undefined}
      disabled={signingOut}
      onClick={onSignOut}
    >
      <LogOut size={18} aria-hidden />
    </button>
  )
}

function PageLink({
  route,
  current,
  onOpen,
  label,
  children,
}: {
  route: Route
  current: boolean
  onOpen: (route: Route) => void
  /** The link's name when it shows only an icon, also shown as its tooltip. */
  label?: string | undefined
  children: ReactNode
}) {
  function open(event: MouseEvent<HTMLAnchorElement>) {
    // A modified or middle click keeps its usual meaning, such as a new tab.
    if (event.button !== 0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) {
      return
    }
    event.preventDefault()
    onOpen(route)
  }
  return (
    <a
      href={routePath(route)}
      className="nav-item"
      aria-current={current ? 'page' : undefined}
      aria-label={label}
      data-tip={label}
      data-tip-side={label === undefined ? undefined : 'right'}
      onClick={open}
    >
      {children}
    </a>
  )
}
