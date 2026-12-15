/**
 * jsdom has no media queries. This stand-in matches only the narrow-screen query, and only
 * while a test asks for a narrow screen; the colour scheme stays light.
 */
type Listener = () => void

const listeners = new Set<Listener>()
let narrow = false

function matches(query: string): boolean {
  return narrow && query.includes('max-width')
}

export function installMatchMedia(): void {
  window.matchMedia = (query: string): MediaQueryList => {
    const list = {
      media: query,
      onchange: null,
      get matches() {
        return matches(query)
      },
      addEventListener: (_type: string, listener: Listener) => {
        listeners.add(listener)
      },
      removeEventListener: (_type: string, listener: Listener) => {
        listeners.delete(listener)
      },
      addListener: (listener: Listener) => {
        listeners.add(listener)
      },
      removeListener: (listener: Listener) => {
        listeners.delete(listener)
      },
      dispatchEvent: () => false,
    }
    return list as unknown as MediaQueryList
  }
}

/** Makes the screen narrow, as on a phone, or wide again; listening pages follow. */
export function setNarrowScreen(value: boolean): void {
  narrow = value
  for (const listener of [...listeners]) {
    listener()
  }
}

export function resetMedia(): void {
  narrow = false
  listeners.clear()
}
