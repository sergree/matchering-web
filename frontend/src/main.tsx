// Copyright (C) 2016-2027 Sergree
// GPLv3, see LICENSE for more details.

import { useEffect, useRef, useState } from "react"
import { createRoot } from "react-dom/client"
import type { Ticket, Versions } from "./api"
import type { Track } from "./Cassette"
import { Editor } from "./Editor"
import { Icon } from "./Icon"
import { Waves } from "./Waves"
import { Results } from "./Results"
import type { Keep } from "./Results"
import s from "./App.module.css"

const key = "matchering.job.v1"

function restore(): Ticket | undefined {
  try {
    const saved = JSON.parse(sessionStorage.getItem(key) ?? "null")
    if (typeof saved?.jobId === "string" && Array.isArray(saved.tracks)) return saved
  } catch {
    // The app also works with browser storage disabled
  }
}

function Help() {
  const dialog = useRef<HTMLDialogElement>(null)
  return (
    <>
      <button className={s.help} onClick={() => dialog.current?.showModal()}>
        <Icon name="help" /> Help
      </button>
      <dialog ref={dialog} aria-labelledby="instructions" className={s.dialog}>
        <button aria-label="Close help" onClick={() => dialog.current?.close()}><Icon name="close" /></button>
        <h2 id="instructions">Two reels, one master per mix.</h2>
        <p>On the left, add the tracks you want to master. On the right, add a track with the sound you want.</p>
        <p>Making an album? Add several references. Matchering blends them equally and masters each mix in turn.</p>
        <p>Click a file name to replace it. When both sides look right, press <strong>Master</strong>.</p>
        <p>Switch between the original and the master while listening. Download a 16-bit or 24-bit WAV, or get the whole album as a ZIP.</p>
        <p>Your audio stays on the computer running Matchering Web. When the download links expire, Web clears its copies. You keep yours.</p>
        <nav>
          <a href="https://github.com/sergree/matchering/wiki/FAQ" target="_blank" rel="noreferrer">
            Matchering FAQ <span aria-hidden="true">&#8599;</span>
          </a>
          <a href="https://github.com/sergree/matchering-web#readme" target="_blank" rel="noreferrer">
            Web guide <span aria-hidden="true">&#8599;</span>
          </a>
        </nav>
      </dialog>
    </>
  )
}

function App() {
  const [versions, setVersions] = useState<Versions>()
  const [ticket, setTicket] = useState(restore)
  const [tracks, setTracks] = useState<Track[]>([])
  const [editing, setEditing] = useState(!ticket)
  const main = useRef<HTMLElement>(null)

  useEffect(() => {
    fetch("/ui.json")
      .then(response => response.ok ? response.json() : undefined)
      .then(setVersions)
      .catch(() => setVersions(undefined))
    const prevent = (event: DragEvent) => event.preventDefault()
    window.addEventListener("dragover", prevent)
    window.addEventListener("drop", prevent)
    return () => {
      window.removeEventListener("dragover", prevent)
      window.removeEventListener("drop", prevent)
    }
  }, [])

  function showJob(next: Ticket) {
    setTicket(next)
    setEditing(false)
    try {
      sessionStorage.setItem(key, JSON.stringify(next))
    } catch {
      // Only resuming after a refresh needs session storage
    }
    main.current?.focus()
  }

  function edit(keep: Keep) {
    if (!ticket) return
    const inputs = ticket.tracks.filter(t => keep === "both" || t.side === keep)
    if (keep === "expired") setTicket(undefined)
    // Start fresh keeps the previous results in memory until reload
    if (keep === "none" || keep === "expired") {
      try {
        sessionStorage.removeItem(key)
      } catch {
        // Storage may be disabled
      }
    }
    setTracks(inputs.map(t => ({ ...t, key: t.id, file: tracks.find(old => old.id === t.id)?.file })))
    setEditing(true)
    main.current?.focus()
  }

  return (
    <>
      <Waves />
      <header className={s.top}>
        <div className={s.mark}>
          <svg width="32" height="23" viewBox="0 0 32 23" fill="none" stroke="currentColor" strokeWidth="2" aria-hidden="true">
            <rect x="1.5" y="2" width="29" height="19" rx="3" />
            <rect x="6" y="6" width="20" height="7" rx="3.5" />
            <path d="m6 21 2-4h16l2 4" /><circle cx="10" cy="9.5" r=".75" /><circle cx="22" cy="9.5" r=".75" />
          </svg>
          Web
        </div>
        <a href="https://github.com/sergree/matchering" target="_blank" rel="noreferrer"
          className={s.github} aria-label="Matchering on GitHub">
          GitHub <span aria-hidden="true">&#8599;</span>
        </a>
        <Help />
      </header>
      <main className={s.main} ref={main} tabIndex={-1}
        data-empty={editing && tracks.length === 0}>
        <h1><strong>Match</strong>ering</h1>
        {editing || !ticket ? (
          <Editor tracks={tracks} change={setTracks} maxFiles={versions?.max_files} submit={showJob}
            back={ticket ? () => showJob(ticket) : undefined} />
        ) : <Results key={ticket.jobId} ticket={ticket} edit={edit} />}
      </main>
      <footer className={s.bottom}>
        <span>by <a href="https://github.com/sergree" target="_blank" rel="noreferrer">Sergree</a></span>
        {versions && <span>Core {versions.core} · Web {versions.web}</span>}
      </footer>
    </>
  )
}

createRoot(document.getElementById("root")!).render(<App />)
