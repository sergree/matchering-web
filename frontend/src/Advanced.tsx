// Copyright (C) 2016-2027 Sergree
// GPLv3, see LICENSE for more details.

import { useEffect, useRef, useState } from "react"
import { customized } from "./api"
import type { Settings } from "./api"
import { Icon } from "./Icon"
import s from "./Advanced.module.css"

type Props = {
  settings: Settings
  change: (settings: Settings) => void
  locked: boolean
}

export function Advanced({ settings, change, locked }: Props) {
  const [open, setOpen] = useState(false)
  const trigger = useRef<HTMLButtonElement>(null)
  const close = useRef<HTMLButtonElement>(null)
  const percent = Math.round(settings.eq_strength * 100)
  const changed = customized(settings)

  useEffect(() => {
    if (!open) return
    close.current?.focus({ preventScroll: true })
    function escape(event: KeyboardEvent) {
      if (event.key === "Escape" && !document.querySelector("dialog[open]")) hide()
    }
    document.addEventListener("keydown", escape)
    return () => document.removeEventListener("keydown", escape)
  }, [open])

  function hide() {
    setOpen(false)
    requestAnimationFrame(() => trigger.current?.focus({ preventScroll: true }))
  }

  return (
    <>
      <button ref={trigger} className={s.trigger} title="Advanced settings"
        aria-label={changed ? "Advanced settings, customized" : "Advanced settings"}
        aria-expanded={open} aria-controls="advanced" data-changed={changed}
        disabled={locked} onClick={() => setOpen(true)}>
        <Icon name="sliders" />
      </button>
      <section id="advanced" className={s.options} data-settings={open} inert={!open}
        aria-labelledby="advanced-title">
        <div className={s.header}>
          <h2 id="advanced-title">Mastering options</h2>
          <button ref={close} onClick={hide} aria-label="Close settings"><Icon name="close" /></button>
        </div>
        <label className={s.eq}>
          EQ strength
          <span aria-hidden="true">{percent}%</span>
          <input type="range" min="0" max="100" step="1" value={percent}
            aria-valuetext={percent + "%"} disabled={locked}
            onChange={event => change({ ...settings, eq_strength: event.target.valueAsNumber / 100 })} />
        </label>
        <label className={s.toggle}>
          <span>Dither<small>16-bit and 24-bit WAVs.</small></span>
          <input type="checkbox" role="switch" checked={settings.dither} disabled={locked}
            onChange={event => change({ ...settings, dither: event.target.checked })} />
        </label>
        <label className={s.toggle}>
          <span>Extra 32-bit float WAV<small>No final limiter. Peaks may exceed 0&nbsp;dBFS.</small></span>
          <input type="checkbox" role="switch" checked={settings.float32} disabled={locked}
            onChange={event => change({ ...settings, float32: event.target.checked })} />
        </label>
      </section>
    </>
  )
}
