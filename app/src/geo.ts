import type { Point } from './api'

export function metres(a: Point, b: Point): number {
  const r = 6371000, rad = Math.PI / 180
  const dLat = (b.lat - a.lat) * rad, dLng = (b.lng - a.lng) * rad
  const h = Math.sin(dLat / 2) ** 2 + Math.cos(a.lat * rad) * Math.cos(b.lat * rad) * Math.sin(dLng / 2) ** 2
  return 2 * r * Math.asin(Math.sqrt(h))
}

export const mapsLink = (p: Point) => `https://www.google.com/maps/dir/?api=1&destination=${p.lat},${p.lng}`
