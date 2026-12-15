import '@testing-library/jest-dom/vitest'
import { cleanup } from '@testing-library/react'
import { afterEach } from 'vitest'

import { installMatchMedia, resetMedia } from './media.ts'

// jsdom lays nothing out, so it has no scrolling; the chat scrolls to its newest message.
Element.prototype.scrollIntoView = () => undefined

installMatchMedia()

afterEach(() => {
  cleanup()
  resetMedia()
  window.localStorage.clear()
  delete document.documentElement.dataset.theme
  document.documentElement.classList.remove('tips-off')
})
