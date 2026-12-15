// Applies the theme the user picked before the page paints, so it never flashes the other one.
// Without a saved choice the page follows the system setting (ADR-0024).
try {
  var theme = window.localStorage.getItem('theme')
  if (theme === 'light' || theme === 'dark') {
    document.documentElement.dataset.theme = theme
  }
} catch (error) {
  // Storage can be blocked; the page then follows the system setting.
}
