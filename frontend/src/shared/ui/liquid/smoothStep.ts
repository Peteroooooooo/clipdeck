/** Hermite smoothstep: 0 at edge0, 1 at edge1, clamped outside (edges may be reversed). */
export function smoothStep(edge0: number, edge1: number, x: number) {
  const t = Math.max(0, Math.min(1, (x - edge0) / (edge1 - edge0)))
  return t * t * (3 - 2 * t)
}
