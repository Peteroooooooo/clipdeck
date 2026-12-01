let query: MediaQueryList | null | undefined

/** The live prefers-reduced-motion query, or null where matchMedia is missing (jsdom). */
export function reducedMotionQuery() {
  if (query === undefined) {
    query = typeof window.matchMedia === 'function' ? window.matchMedia('(prefers-reduced-motion: reduce)') : null
  }
  return query
}

/** Motion is off when the user turned animations off (no-motion) or the system asks for reduced motion. */
export function motionOff() {
  return document.documentElement.classList.contains('no-motion') || Boolean(reducedMotionQuery()?.matches)
}
