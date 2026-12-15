import { useCallback, useSyncExternalStore } from 'react'

/** Narrow screens: the sidebar becomes a drawer (styles.css uses the same width). */
export const NARROW = '(max-width: 47.99rem)'

/** Whether a media query matches, following changes such as a resized window. */
export function useMediaQuery(query: string): boolean {
  const subscribe = useCallback(
    (onChange: () => void) => {
      const list = window.matchMedia(query)
      list.addEventListener('change', onChange)
      return () => {
        list.removeEventListener('change', onChange)
      }
    },
    [query],
  )
  return useSyncExternalStore(
    subscribe,
    () => window.matchMedia(query).matches,
    () => false,
  )
}
