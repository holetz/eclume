// After a deploy, an open tab requests chunks with an old hash: it reloads once and reaches the new
// version. If the chunk fails again right after, the error goes on to `RouteError`, with no loop.

const KEY = 'eclume-recarga-chunk'
const WINDOW_MS = 60_000

function readStamp(): number {
  try {
    return Number(window.sessionStorage.getItem(KEY)) || 0
  } catch {
    return 0
  }
}

function writeStamp(value: number): boolean {
  try {
    window.sessionStorage.setItem(KEY, String(value))
    return true
  } catch {
    return false
  }
}

const guards = new Set<() => boolean>()

/**
 * Registers a reason not to reload the page on its own: while `blocks()` is true (unsent files in the import queue, a
 * form with unsaved text), a failed chunk is left to the screen that asked for it, with its error, so the person
 * chooses when to reload. Returns the removal.
 */
export function guardChunkReload(blocks: () => boolean): () => void {
  guards.add(blocks)
  return () => {
    guards.delete(blocks)
  }
}

// One rule for every field, instead of a guard per form: whatever the person typed in or changed holds the reload while
// it is on the page. A field inside a form stands for the form (a tag input turns its text into a chip and empties
// the field, so the field alone would show nothing); the form is released when it is submitted. A field with no form
// holds it only while not empty. Leaving the screen removes both. Nothing is held by reference: the page is searched.
const NOT_TEXT = new Set(['checkbox', 'radio', 'file', 'range', 'color', 'button', 'submit', 'reset', 'image', 'hidden'])
const touched = new WeakSet<Element>()

function ownerOf(event: Event): Element | null {
  const field = event.target
  if (field instanceof HTMLTextAreaElement || (field instanceof HTMLInputElement && !NOT_TEXT.has(field.type))) {
    return field.form ?? field
  }
  // A select, a checkbox or a radio stands for its form only.
  if (field instanceof HTMLSelectElement || field instanceof HTMLInputElement) return field.form
  return null
}

function rememberTouched(event: Event): void {
  const owner = ownerOf(event)
  if (owner) touched.add(owner)
}

function forgetSubmitted(event: Event): void {
  if (event.target instanceof HTMLFormElement) touched.delete(event.target)
}

function hasTypedText(): boolean {
  for (const element of document.querySelectorAll('form, textarea, input')) {
    if (!touched.has(element)) continue
    if (element instanceof HTMLFormElement || (element as HTMLInputElement).value !== '') return true
  }
  return false
}

/**
 * Reloads the page from a button the person pressed on a live page: with typed text still on it, the browser's own
 * leave prompt asks first (only on this reload, so no screen starts asking on its own).
 */
export function reloadAsking(reload = () => window.location.reload()): void {
  window.addEventListener(
    'beforeunload',
    (event) => {
      if (hasTypedText()) event.preventDefault()
    },
    { once: true },
  )
  reload()
}

/** Whether a failed chunk message is the dynamic `import()` one of Chromium, Firefox or WebKit, or Vite's preload one. */
export function isChunkError(error: unknown): boolean {
  return error instanceof Error && CHUNK_FAILURE.test(error.message)
}

const CHUNK_FAILURE =
  /Failed to fetch dynamically imported module|error loading dynamically imported module|Importing a module script failed|Unable to preload CSS/i

/** Handles a `vite:preloadError`: reloads if there was no chunk reload in the last 60 s and nothing is guarded. */
export function handlePreloadError(event: Event, now = Date.now(), reload = () => window.location.reload()): void {
  // Whatever chunk failed (a route's, or one a library loads inside the import), a reload would drop what is unsent.
  for (const blocks of guards) if (blocks()) return
  if (hasTypedText()) return
  // Without `sessionStorage` there is no way to prove it is not a loop: the error goes on to the screen.
  if (now - readStamp() <= WINDOW_MS || !writeStamp(now)) return
  event.preventDefault()
  reload()
}

export function watchChunkReload(): () => void {
  const listener = (event: Event) => handlePreloadError(event)
  window.addEventListener('vite:preloadError', listener)
  document.addEventListener('input', rememberTouched, true)
  document.addEventListener('change', rememberTouched, true)
  document.addEventListener('submit', forgetSubmitted, true)
  return () => {
    window.removeEventListener('vite:preloadError', listener)
    document.removeEventListener('input', rememberTouched, true)
    document.removeEventListener('change', rememberTouched, true)
    document.removeEventListener('submit', forgetSubmitted, true)
  }
}
