// Copyright (C) 2016-2027 Sergree
// GPLv3, see LICENSE for more details.

import type { Curve, Report } from "./api.ts"

export function frequencyX(hz: number) {
  return 36 + 96 * Math.log10(hz / 20)
}

export function eqPlot(eq: Report["eq"]) {
  // Use one symmetric dB scale for both curves over the audible band.
  let peak = 0
  for (const curve of [eq.mid_db, eq.side_db]) {
    curve?.forEach((value, i) => {
      const hz = eq.frequencies_hz[i]
      if (value !== null && hz >= 20 && hz <= 20000) peak = Math.max(peak, Math.abs(value))
    })
  }
  const limit = Math.max(3, 3 * Math.ceil(peak / 3))

  function line(curve: Curve) {
    let path = ""
    let move = true
    curve?.forEach((value, i) => {
      const hz = eq.frequencies_hz[i]
      if (hz < 20 || hz > 20000) return
      if (value === null) {
        move = true
        return
      }
      const y = 55 - 43 * value / limit
      path += (move ? "M" : "L") + frequencyX(hz).toFixed(2) + " " + y.toFixed(2)
      move = false
    })
    return path
  }

  return { limit, mid: line(eq.mid_db), side: line(eq.side_db) }
}
