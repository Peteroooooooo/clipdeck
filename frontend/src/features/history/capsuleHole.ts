import { cancelFrame, frame } from 'motion/react'

// The active row's highlight leaves a hole exactly where its action capsule is, so the capsule's
// glass only ever has the window behind it and looks the same as the title bar capsules.
//
// The capsule leans and stretches towards the pointer (the hover magnet, a 520 ms transition), so
// while the pointer works on it, and until the transition has settled, the hole is placed again
// every frame. That runs in Motion's postRender step, after Motion has written that frame's
// transforms, so it moves in the same frame as the capsule.

const OFF = '-9999px'
// Placed for this long after the capsule appears, and after each pointer event on it: the hover
// magnet's transition (.liquid.is-magnetic) settles about 520 ms after each move.
const TRACK_MS = 650

let capsule: HTMLElement | null = null
let trackUntil = 0
let tracking = false
const written = new WeakMap<HTMLElement, string>()

function write(highlight: HTMLElement, key: string, apply: () => void) {
  if (written.get(highlight) === key) return
  written.set(highlight, key)
  apply()
}

function highlightOf(element: HTMLElement | null) {
  return element?.closest('.panel-card')?.querySelector<HTMLElement>('.panel-card-highlight') ?? null
}

function placeHole() {
  const highlight = highlightOf(capsule)
  // The glass itself: it also leans and stretches towards the pointer.
  const glass = capsule?.querySelector<HTMLElement>('.liquid') ?? capsule
  if (!highlight || !glass?.isConnected || !highlight.offsetWidth) return
  // All measuring first, then writing: a read after a write would make the browser redo layout.
  const box = glass.getBoundingClientRect()
  const rect = highlight.getBoundingClientRect()
  // The capsule's own width (3 or 4 buttons), before any transform: picks the hole's shape.
  const wide = capsule && capsule.offsetWidth > 111 ? '4' : '3'
  // The row's own scale (a press squeezes it slightly): the mask lives in its untransformed space.
  const k = rect.width / highlight.offsetWidth || 1
  const x = ((box.left - rect.left) / k).toFixed(2)
  const y = ((box.top - rect.top) / k).toFixed(2)
  const w = (box.width / k).toFixed(2)
  const h = (box.height / k).toFixed(2)
  write(highlight, `${wide} ${x} ${y} ${w} ${h}`, () => {
    highlight.dataset.hole = wide
    highlight.style.setProperty('--hole-x', `${x}px`)
    highlight.style.setProperty('--hole-y', `${y}px`)
    highlight.style.setProperty('--hole-w', `${w}px`)
    highlight.style.setProperty('--hole-h', `${h}px`)
  })
}

function tick() {
  placeHole()
  if (performance.now() > trackUntil) {
    cancelFrame(tick)
    tracking = false
  }
}

function trackCapsule(ms = TRACK_MS) {
  trackUntil = Math.max(trackUntil, performance.now() + ms)
  if (!tracking) {
    tracking = true
    frame.postRender(tick, true)
  }
}

const follow = () => trackCapsule()
const POINTER_EVENTS = ['pointerenter', 'pointermove', 'pointerleave', 'pointerdown', 'pointerup'] as const

/** Ref callback for the active row's capsule element. */
export function capsuleRef(element: HTMLElement | null) {
  if (!element) return undefined
  capsule = element
  const highlight = highlightOf(element)
  // The pointer events the hover magnet follows (LiquidGlass magnetize).
  const target = element.closest<HTMLElement>('.magnet-target') ?? element
  for (const type of POINTER_EVENTS) target.addEventListener(type, follow, { passive: true })
  // The row can change width while it stays active (the list's scrollbar gutter comes or goes).
  const resizes = typeof ResizeObserver === 'undefined' || !highlight ? null : new ResizeObserver(() => trackCapsule(0))
  if (highlight) resizes?.observe(highlight)
  trackCapsule()
  return () => {
    for (const type of POINTER_EVENTS) target.removeEventListener(type, follow)
    resizes?.disconnect()
    // The row it leaves keeps no hole: its highlight could otherwise show one if it lights again
    // before its new capsule is placed.
    if (highlight) write(highlight, 'off', () => highlight.style.setProperty('--hole-y', OFF))
    if (capsule === element) {
      capsule = null
      trackCapsule(0)
    }
  }
}
