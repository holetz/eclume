import type { MouseEvent as ReactMouseEvent } from 'react'

const inside = (box: DOMRect, x: number, y: number) =>
  x >= box.left && x <= box.right && y >= box.top && y <= box.bottom

let forget: (() => void) | null = null

/**
 * `onMouseDown` of a screen whose content moves on its own (a notice or a late read that comes in above): a press on a
 * button counts for that button even when the page moves or covers it before the release. The browser gives that
 * `click` to the common ancestor of the two points, so the button would do nothing, in silence.
 * Only a release where the button was when pressed counts: sliding off it still gives up.
 */
export function steadyPress(event: ReactMouseEvent) {
  forget?.()
  if (event.button !== 0 || !(event.target instanceof Element)) return
  const button = event.target.closest('button')
  if (!button) return
  const pressed = button.getBoundingClientRect()
  const onRelease = (up: MouseEvent) => {
    if (up.button !== 0) return
    forget?.()
    // Released on the button, the browser's own `click` reaches it.
    const lost = !(up.target instanceof Node && button.contains(up.target))
    if (lost && inside(pressed, up.clientX, up.clientY)) button.click()
  }
  forget = () => {
    window.removeEventListener('mouseup', onRelease, true)
    forget = null
  }
  window.addEventListener('mouseup', onRelease, true)
}
