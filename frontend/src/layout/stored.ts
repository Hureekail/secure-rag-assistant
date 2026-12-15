/**
 * Choices kept in this browser only: the theme and whether the sidebar is closed. Storage can
 * be blocked or full; a choice then lasts until the page is left.
 */
export function stored(key: string): string | null {
  try {
    return window.localStorage.getItem(key)
  } catch {
    return null
  }
}

export function store(key: string, value: string): void {
  try {
    window.localStorage.setItem(key, value)
  } catch {
    // Kept for this visit only.
  }
}
