import { Menu } from 'lucide-react'
import type { ReactNode } from 'react'

import { useShell } from './shell.ts'

/** Opens the sidebar as a drawer on narrow screens; nothing where there is no drawer. */
export function MenuButton() {
  const { openMenu } = useShell()
  if (openMenu === null) {
    return null
  }
  return (
    <button
      type="button"
      className="icon-button icon-button--large"
      aria-label="Open menu"
      aria-controls="sidebar"
      onClick={(event) => {
        openMenu(event.currentTarget)
      }}
    >
      <Menu size={20} aria-hidden />
    </button>
  )
}

/** A page's top bar on narrow screens: the menu, the page's heading and its own buttons. */
export function TopBar({
  title,
  titleId,
  children,
}: {
  title: string
  titleId?: string
  children?: ReactNode
}) {
  return (
    <header className="topbar topbar--page">
      <MenuButton />
      <h1 id={titleId} className="topbar__title">
        {title}
      </h1>
      {children}
    </header>
  )
}
