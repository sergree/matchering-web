// Copyright (C) 2016-2027 Sergree
// GPLv3, see LICENSE for more details.

import { flushSync } from "react-dom"
import app from "./App.module.css"
import tape from "./Cassette.module.css"

// Measure children after the parent has started moving so they only travel the remaining distance.
const parts = [
  "main h1", "." + app.subtitle, "." + app.waves, "." + tape.shell,
  "." + app.workspace, "." + app.tools + " button", "." + app.drawer + ":not([inert])",
]
const motion = { duration: 320, easing: "ease", composite: "add" } as const

// The WAV row keeps its position relative to the player when the ZIP and expiry appear.
function bounds(element: Element) {
  return (element.querySelector("." + app.wav) ?? element).getBoundingClientRect()
}

export function changeScreen(update: () => void) {
  if (document.hidden || !Element.prototype.animate || matchMedia("(prefers-reduced-motion: reduce)").matches) {
    update()
    return
  }
  // Commit before animating so an immediate reload resumes the new screen.
  const before = parts.map(selector => {
    const element = document.querySelector(selector)
    return element && bounds(element)
  })
  flushSync(update)
  parts.forEach((selector, i) => {
    const element = document.querySelector(selector)
    if (!element) return
    const from = before[i]
    if (!from) {
      if (element.closest("." + app.workspace)) return
      element.animate([{ opacity: 0, translate: "0 12px" }, { opacity: 1, translate: "none" }],
        { duration: 280, easing: "ease" })
      return
    }
    const to = bounds(element)
    const x = from.left - to.left + (from.width - to.width) / 2
    const y = from.top - to.top + (from.height - to.height) / 2
    const scale = element.classList.contains(tape.shell) && to.width ? from.width / to.width : 1
    if (x || y || scale !== 1) {
      element.animate([{ translate: `${x}px ${y}px`, scale }, { translate: "none", scale: 1 }], motion)
    }
  })
}
