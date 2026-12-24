// Copyright (C) 2016-2027 Sergree
// GPLv3, see LICENSE for more details.

import { useId, useRef } from "react"
import type { ReactNode } from "react"
import { flushSync } from "react-dom"
import { Icon } from "./Icon"
import s from "./App.module.css"

interface Props {
  label: string
  title?: string
  className: string
  trigger: ReactNode
  onOpen?: () => void
  inert?: boolean
  children: ReactNode
}

export function Dialog({ label, title = label, className, trigger, onOpen, inert, children }: Props) {
  const heading = useId()
  const dialog = useRef<HTMLDialogElement>(null)

  async function close() {
    const panel = dialog.current!
    if (panel.dataset.closing) return
    panel.dataset.closing = "true"
    await Promise.allSettled(panel.getAnimations().map(a => a.finished))
    panel.close()
    delete panel.dataset.closing
  }

  return (
    <>
      <button className={className} aria-haspopup="dialog" aria-label={label} title={label} inert={inert}
        onClick={() => {
          // Reset the content before showModal measures the previous result.
          if (onOpen) flushSync(onOpen)
          dialog.current!.showModal()
        }}>
        {trigger}
      </button>
      <dialog ref={dialog} aria-labelledby={heading} className={s.dialog}
        onCancel={event => { event.preventDefault(); void close() }}>
        <button aria-label={"Close " + label.toLowerCase()} onClick={close}><Icon name="close" /></button>
        <h2 id={heading}>{title}</h2>
        {children}
      </dialog>
    </>
  )
}
