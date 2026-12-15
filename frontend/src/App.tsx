import { Landmark } from 'lucide-react'
import { useCallback, useEffect, useMemo, useRef, useState } from 'react'

import { Metrics } from './admin/Metrics.tsx'
import {
  LOGIN_URL,
  fetchSession,
  isAdmin,
  loginNotice,
  signOut,
  withoutLoginNotice,
  type LoginNotice,
  type SignedIn,
} from './auth/session.ts'
import { Chat } from './chat/Chat.tsx'
import { ShellContext, useShell, type Shell } from './layout/shell.ts'
import { Sidebar, type SidebarMode } from './layout/Sidebar.tsx'
import { store, stored } from './layout/stored.ts'
import { useDismissibleTooltips } from './layout/tooltips.ts'
import { TopBar } from './layout/TopBar.tsx'
import { NARROW, useMediaQuery } from './layout/useMediaQuery.ts'
import { NEW_CHAT, parseRoute, routePath, type Route } from './routes.ts'
import { MyStats } from './stats/MyStats.tsx'

type View =
  | { readonly kind: 'checking' }
  | { readonly kind: 'unreachable' }
  | { readonly kind: 'signed-out' }
  | { readonly kind: 'signed-in'; readonly session: SignedIn }

const NOTICES: Record<LoginNotice, string> = {
  failed: 'Sign-in did not complete. Please try again.',
  unavailable: 'The sign-in service is not reachable right now. Please try again in a minute.',
}

/** Whether the sidebar is closed to its rail, kept in this browser (ADR-0024). */
const SIDEBAR_KEY = 'sidebar'

export function App() {
  const [view, setView] = useState<View>({ kind: 'checking' })
  const [check, setCheck] = useState(0)
  const [notice] = useState(() => loginNotice(window.location.search))
  const [signingOut, setSigningOut] = useState(false)
  const [signOutFailed, setSignOutFailed] = useState(false)
  const [route, setRoute] = useState<Route>(() => parseRoute(window.location.pathname))
  // Each opened chat gets its own instance; a chat that gets its ID keeps its instance.
  const [chatKey, setChatKey] = useState(0)
  const [carriedDraft, setCarriedDraft] = useState('')
  const [chatsVersion, setChatsVersion] = useState(0)
  const narrow = useMediaQuery(NARROW)
  const [rail, setRail] = useState(() => stored(SIDEBAR_KEY) === 'rail')
  const [drawerOpen, setDrawerOpen] = useState(false)
  const [wasNarrow, setWasNarrow] = useState(narrow)
  const menuOpener = useRef<HTMLElement | null>(null)

  useDismissibleTooltips()

  // The drawer belongs to narrow screens: a window made wide closes it.
  if (wasNarrow !== narrow) {
    setWasNarrow(narrow)
    setDrawerOpen(false)
  }

  useEffect(() => {
    if (notice !== null) {
      window.history.replaceState(window.history.state, '', withoutLoginNotice(window.location.href))
    }
  }, [notice])

  useEffect(() => {
    const controller = new AbortController()
    fetchSession(controller.signal).then(
      (session) => {
        if (!controller.signal.aborted) {
          setView(session.authenticated ? { kind: 'signed-in', session } : { kind: 'signed-out' })
        }
      },
      () => {
        if (!controller.signal.aborted) {
          setView({ kind: 'unreachable' })
        }
      },
    )
    return () => {
      controller.abort()
    }
  }, [check])

  useEffect(() => {
    function followHistory() {
      setRoute(parseRoute(window.location.pathname))
      setCarriedDraft('')
      setChatKey((count) => count + 1)
      setDrawerOpen(false)
    }
    window.addEventListener('popstate', followHistory)
    return () => {
      window.removeEventListener('popstate', followHistory)
    }
  }, [])

  const drawer = narrow && drawerOpen

  // Escape closes the drawer; focus then goes back to the button that opened it.
  useEffect(() => {
    if (!drawer) {
      const opener = menuOpener.current
      menuOpener.current = null
      if (opener?.isConnected === true) {
        opener.focus()
      }
      return
    }
    function closeOnEscape(event: KeyboardEvent) {
      if (event.key === 'Escape') {
        setDrawerOpen(false)
      }
    }
    document.addEventListener('keydown', closeOnEscape)
    return () => {
      document.removeEventListener('keydown', closeOnEscape)
    }
  }, [drawer])

  const open = useCallback((next: Route, draft = '') => {
    const path = routePath(next)
    if (path !== window.location.pathname) {
      window.history.pushState(null, '', path)
    }
    setRoute(next)
    setCarriedDraft(draft)
    setChatKey((count) => count + 1)
    setDrawerOpen(false)
  }, [])

  // A new chat that got its ID takes its own address, in place of the new chat's.
  const chatSaved = useCallback((id: string) => {
    const path = routePath({ page: 'chat', chatId: id })
    if (path !== window.location.pathname) {
      window.history.replaceState(null, '', path)
      setRoute({ page: 'chat', chatId: id })
    }
    setChatsVersion((count) => count + 1)
  }, [])

  const startOver = useCallback(
    (draft: string) => {
      open(NEW_CHAT, draft)
    },
    [open],
  )

  const checkAgain = useCallback(() => {
    setView({ kind: 'checking' })
    setCheck((count) => count + 1)
  }, [])

  const openMenu = useCallback((opener: HTMLElement) => {
    menuOpener.current = opener
    setDrawerOpen(true)
  }, [])

  const shell: Shell = useMemo(
    () => ({
      narrow,
      openMenu: narrow ? openMenu : null,
      newChat: () => {
        open(NEW_CHAT)
      },
    }),
    [narrow, openMenu, open],
  )

  function toggleSidebar() {
    const next = !rail
    store(SIDEBAR_KEY, next ? 'rail' : 'open')
    setRail(next)
  }

  async function handleSignOut(session: SignedIn) {
    setSigningOut(true)
    setSignOutFailed(false)
    try {
      await signOut(session.csrfToken)
      setView({ kind: 'signed-out' })
    } catch {
      // The session may have changed in another tab: show the current one and let the user retry.
      setSignOutFailed(true)
      checkAgain()
    } finally {
      setSigningOut(false)
    }
  }

  const session = view.kind === 'signed-in' ? view.session : null

  if (session === null) {
    return (
      <main className="welcome">
        <div className="welcome__card">
          <div className="welcome__brand">
            <span className="brand-mark brand-mark--large" aria-hidden="true">
              <Landmark size={22} />
            </span>
            <h1>Safe exhibition assistant</h1>
          </div>
          <p className="welcome__tagline">
            Answers with sources, from the approved handling documents and records of your venues.
          </p>
          {notice !== null && (
            <p className="app__alert" role="alert">
              {NOTICES[notice]}
            </p>
          )}
          <section
            className="welcome__panel"
            aria-live="polite"
            aria-busy={view.kind === 'checking'}
          >
            {view.kind === 'checking' && <p>Checking your sign-in…</p>}
            {view.kind === 'unreachable' && (
              <>
                <p>The assistant is not reachable right now.</p>
                <button type="button" className="button" onClick={checkAgain}>
                  Try again
                </button>
              </>
            )}
            {view.kind === 'signed-out' && (
              <>
                <p>
                  Sign in with your organisation account to ask about the exhibits, transports and
                  handling documents of your venues.
                </p>
                <a className="button" href={LOGIN_URL}>
                  Sign in
                </a>
              </>
            )}
          </section>
        </div>
      </main>
    )
  }

  const mode: SidebarMode = narrow ? (drawer ? 'drawer' : 'hidden') : rail ? 'rail' : 'expanded'

  return (
    <ShellContext value={shell}>
      <div className="shell">
        <Sidebar
          session={session}
          route={route}
          mode={mode}
          version={chatsVersion}
          signingOut={signingOut}
          onOpen={open}
          onToggle={toggleSidebar}
          onClose={() => {
            setDrawerOpen(false)
          }}
          onSignOut={() => {
            void handleSignOut(session)
          }}
          onSessionChanged={checkAgain}
        />
        {drawer && (
          <div
            className="scrim"
            aria-hidden="true"
            onClick={() => {
              setDrawerOpen(false)
            }}
          />
        )}
        {/* While the drawer is open, the page under it can be neither clicked nor focused. */}
        <main className="shell__main" inert={drawer}>
          {(notice !== null || signOutFailed) && (
            <div className="shell__notice">
              <p className="app__alert" role="alert">
                {signOutFailed
                  ? 'Sign-out did not complete. Please try again.'
                  : notice !== null && NOTICES[notice]}
              </p>
            </div>
          )}
          {route.page === 'chat' &&
            (session.venues.length > 0 ? (
              // A session the back end stops accepting (expired, or replaced in another tab)
              // is checked again, which signs the user out or picks up the new CSRF token.
              <Chat
                key={chatKey}
                chatId={route.chatId}
                csrfToken={session.csrfToken}
                venues={session.venues}
                canChooseVenues={isAdmin(session)}
                initialDraft={carriedDraft}
                onSessionChanged={checkAgain}
                onChatSaved={chatSaved}
                onStartOver={startOver}
              />
            ) : (
              <Notice title="Chat">
                You have no venues yet. Ask your administrator for access to a venue.
              </Notice>
            ))}
          {route.page === 'stats' && <MyStats onSessionChanged={checkAgain} />}
          {route.page === 'dashboard' &&
            (isAdmin(session) ? (
              <Metrics onSessionChanged={checkAgain} />
            ) : (
              <Notice title="Dashboard">
                The dashboard is for admins. Your own numbers are under My stats.
              </Notice>
            ))}
        </main>
      </div>
    </ShellContext>
  )
}

/** A page that only explains why there is nothing to show. */
function Notice({ title, children }: { title: string; children: string }) {
  const { narrow } = useShell()
  return (
    <>
      {narrow && <TopBar title={title} />}
      <div className="page">
        <div className="page__inner">
          {!narrow && (
            <header className="page-head">
              <div className="page-head__text">
                <h1>{title}</h1>
              </div>
            </header>
          )}
          <p className="welcome__panel">{children}</p>
        </div>
      </div>
    </>
  )
}
