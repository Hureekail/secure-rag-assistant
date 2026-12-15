import { useEffect } from 'react'

/**
 * Escape hides the tooltip under the pointer or on the focused button until the pointer or the
 * focus moves (WCAG 1.4.13: content on hover or focus can be dismissed).
 */
export function useDismissibleTooltips(): void {
  useEffect(() => {
    const root = document.documentElement
    function hide(event: KeyboardEvent) {
      if (event.key === 'Escape') {
        root.classList.add('tips-off')
      }
    }
    function show() {
      root.classList.remove('tips-off')
    }
    document.addEventListener('keydown', hide)
    document.addEventListener('pointermove', show)
    document.addEventListener('focusin', show)
    return () => {
      document.removeEventListener('keydown', hide)
      document.removeEventListener('pointermove', show)
      document.removeEventListener('focusin', show)
    }
  }, [])
}
