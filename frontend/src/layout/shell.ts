import { createContext, useContext } from 'react'

/** What a page needs from the frame around it. */
export interface Shell {
  /** A narrow screen: each page has a top bar, and the sidebar opens over it as a drawer. */
  readonly narrow: boolean
  /** Opens the drawer, returning focus to the given button when it closes; null without one. */
  readonly openMenu: ((opener: HTMLElement) => void) | null
  /** Starts a new chat; null outside the app's frame. */
  readonly newChat: (() => void) | null
}

export const ShellContext = createContext<Shell>({ narrow: false, openMenu: null, newChat: null })

export function useShell(): Shell {
  return useContext(ShellContext)
}
