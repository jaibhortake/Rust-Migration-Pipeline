// Runs before the first paint so a dark page does not flash white. A file, not an inline script: the page's
// Content-Security-Policy only allows scripts served by this application.
try {
  const t = localStorage.getItem('theme')
  if (t === 'dark' || (!t && matchMedia('(prefers-color-scheme: dark)').matches)) document.documentElement.classList.add('dark')
} catch { /* storage unavailable */ }
