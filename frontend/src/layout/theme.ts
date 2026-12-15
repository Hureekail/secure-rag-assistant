import { useCallback, useState } from 'react'

import { store } from './stored.ts'
import { useMediaQuery } from './useMediaQuery.ts'

export type Theme = 'light' | 'dark'

/** The same key public/theme-init.js reads, to apply the choice before the page paints. */
const THEME_KEY = 'theme'

function chosenTheme(): Theme | null {
  const theme = document.documentElement.dataset.theme
  return theme === 'light' || theme === 'dark' ? theme : null
}

/**
 * The theme shown and a switch to the other one (ADR-0024). Until the user picks one, the
 * page follows the system setting.
 */
export function useTheme(): [Theme, () => void] {
  const systemDark = useMediaQuery('(prefers-color-scheme: dark)')
  const [chosen, setChosen] = useState(chosenTheme)
  const theme = chosen ?? (systemDark ? 'dark' : 'light')
  const toggle = useCallback(() => {
    const next = theme === 'dark' ? 'light' : 'dark'
    document.documentElement.dataset.theme = next
    store(THEME_KEY, next)
    setChosen(next)
  }, [theme])
  return [theme, toggle]
}
