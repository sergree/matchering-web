// Copyright (C) 2016-2027 Sergree
// GPLv3, see LICENSE for more details.

import { useEffect, useRef } from "react"
import styles from "./App.module.css"

// The same two ribbons as on the Matchering site. Only redraw when the canvas resizes
function draw(canvas: HTMLCanvasElement) {
  const scale = Math.min(2, window.devicePixelRatio || 1)
  const w = canvas.clientWidth
  const h = canvas.clientHeight
  const ctx = canvas.getContext("2d")
  if (!ctx || !w || !h) return
  canvas.width = Math.round(w * scale)
  canvas.height = Math.round(h * scale)
  ctx.scale(scale, scale)
  let seed = 231
  function random() {
    seed = seed * 16807 % 2147483647
    return seed / 2147483647
  }
  ctx.globalCompositeOperation = "lighter"
  // On phones, keep the folds in proportion to the width of the wordmark.
  const narrow = w < 780
  const length = narrow ? w * .53 : w / 2 - 80
  const wave = narrow ? Math.min(.55, .24 * w / h) : Math.min(1, w / 870 + .1)
  const lines = narrow ? 52 : 80
  const dots = narrow ? 12 : 21
  for (const right of [false, true]) {
    ctx.save()
    if (right) {
      ctx.translate(w, 0)
      ctx.scale(-1, 1)
    }
    const gradient = ctx.createLinearGradient(0, 0, length, 0)
    const color = right ? "161,192,226" : "255,191,34"
    for (const [stop, alpha] of [[0, .65], [.35, 1], [.6, .48], [.81, .08], [1, 0]]) {
      gradient.addColorStop(stop, "rgba(" + color + "," + alpha + ")")
    }
    ctx.strokeStyle = ctx.fillStyle = gradient
    for (let i = 0; i < lines; i++) {
      const t = i / (lines - 1)
      const amp = (.62 + .38 * Math.sin(t * Math.PI)) * wave
      const twist = (right ? -.5 : 0) + 2.45 * t
      const y = (x: number) => h * (right ? .48 : .46) + h * amp * (
        .23 * Math.sin(7 * x + twist) * Math.cos(2.2 * x) +
        .15 * Math.sin(13 * x - twist * 1.65 + .8) * (1 - .7 * x) +
        (t - .5) * .29 * Math.sin(10 * x - 1.5)
      ) * (right ? -1 : 1)
      ctx.lineWidth = i % 11 === 0 ? 1.1 : .65
      ctx.globalAlpha = i % 11 === 0 ? .52 : .24
      ctx.beginPath()
      for (let x = 0; x <= length; x += narrow ? 1 : 2) ctx.lineTo(x, y(x / length))
      ctx.stroke()
      for (let n = 0; n < dots; n++) {
        const x = random()
        const radius = random() ** 3 * 1.5 + .25
        ctx.globalAlpha = random() * .68
        ctx.fillRect(x * length, y(x) + (random() - .5) * h * random(), radius, radius)
      }
    }
    ctx.restore()
  }
}

export function Waves() {
  const canvas = useRef<HTMLCanvasElement>(null)
  useEffect(() => {
    const element = canvas.current!
    const observer = new ResizeObserver(() => draw(element))
    observer.observe(element)
    return () => observer.disconnect()
  }, [])
  return <canvas aria-hidden="true" ref={canvas} className={styles.waves} />
}
