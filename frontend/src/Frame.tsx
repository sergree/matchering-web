// Copyright (C) 2016-2027 Sergree
// GPLv3, see LICENSE for more details.

import { useEffect } from "react"
import type { ReactNode, Ref } from "react"
import { Waves } from "./Waves"
import s from "./App.module.css"

type Props = {
  main: Ref<HTMLElement>
  empty: boolean
  mode?: ReactNode
  help: ReactNode
  versions: ReactNode
  children: ReactNode
}

export function Frame({ main, empty, mode, help, versions, children }: Props) {
  useEffect(() => {
    const prevent = (event: DragEvent) => event.preventDefault()
    window.addEventListener("dragover", prevent)
    window.addEventListener("drop", prevent)
    return () => {
      window.removeEventListener("dragover", prevent)
      window.removeEventListener("drop", prevent)
    }
  }, [])

  return (
    <>
      <header className={s.top}>
        <div className={s.mark}>Web</div>
        {mode}
        <a href="https://github.com/sergree/matchering" target="_blank" rel="noreferrer"
          className={s.github} aria-label="Matchering on GitHub">
          GitHub <span aria-hidden="true">&#8599;</span>
        </a>
        {help}
      </header>
      <main className={s.main} ref={main} tabIndex={-1} data-empty={empty}>
        <Waves />
        <h1><strong>Match</strong>ering</h1>
        {children}
      </main>
      <footer className={s.bottom}>
        <span>by <a href="https://github.com/sergree" target="_blank" rel="noreferrer">Sergree</a></span>
        {versions}
      </footer>
    </>
  )
}
