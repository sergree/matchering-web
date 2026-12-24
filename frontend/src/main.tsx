// Copyright (C) 2016-2027 Sergree
// GPLv3, see LICENSE for more details.

import { useEffect, useRef, useState } from "react"
import { createRoot } from "react-dom/client"
import { defaults } from "./api"
import type { Settings, Ticket, Versions } from "./api"
import type { Track } from "./Cassette"
import { Dialog } from "./Dialog"
import { Editor } from "./Editor"
import { Icon } from "./Icon"
import { Waves } from "./Waves"
import { Results } from "./Results"
import { remember, restore } from "./session"
import type { Keep } from "./session"
import { changeScreen } from "./transition"
import { checkForUpdates, updateGuide } from "./updates"
import s from "./App.module.css"

function Help() {
  return (
    <Dialog label="Help" title="Two reels, one master per mix." className={s.help} trigger={<><Icon name="help" /> Help</>}>
      <p>Add <strong>your mixes</strong> on the left and a <strong>reference</strong> with the sound you want on the right. Multiple references get equal weight.</p>
      <p>Select a file name to replace it. For a gentler match, open the sliders beside the cassette and lower <strong>EQ strength</strong>.</p>
      <p>Press <strong>Master</strong>. Compare <strong>A</strong> (original) and <strong>B</strong> (mastered), then download individual WAVs or the whole album as a ZIP.</p>
      <p>Open <strong>Details</strong> to compare loudness and see the EQ applied to your mix. Max limiter reduction shows the biggest volume cut the limiter made.</p>
      <p>Save a reference profile in Details to reuse that sound. Next time, drop the .mgprofile file on the right.</p>
      <p>Your audio stays on the computer running Matchering Web. Uploads can expire before the download links do.</p>
      <nav>
        <a href="https://github.com/sergree/matchering/wiki/FAQ" target="_blank" rel="noreferrer">
          Matchering FAQ <span aria-hidden="true">&#8599;</span>
        </a>
        <a href="https://github.com/sergree/matchering-web#readme" target="_blank" rel="noreferrer">
          Web guide <span aria-hidden="true">&#8599;</span>
        </a>
      </nav>
    </Dialog>
  )
}

function Updates({ versions }: { versions: Versions }) {
  const [result, setResult] = useState<"checking" | "current" | "failed" | { version: string }>("checking")
  const pending = useRef(false)
  const available = typeof result === "object"

  async function check() {
    if (pending.current) return
    pending.current = true
    setResult("checking")
    try {
      const version = await checkForUpdates(versions.web)
      setResult(version ? { version } : "current")
    } catch {
      setResult("failed")
    } finally {
      pending.current = false
    }
  }

  return (
    <div className={s.versions}>
      Core {versions.core} · Web {versions.web}
      <Dialog label="Check for updates" title="Web updates" className={s.check}
        trigger={<Icon name="refresh" />} onOpen={check}>
        <p role="status">
          {result === "checking" && <><Icon name="refresh" /> Checking GitHub…</>}
          {result === "current" && "You're up to date."}
          {result === "failed" && "Couldn't check for updates."}
          {available && <><strong>Web {result.version}</strong> is available.</>}
        </p>
        <div className={s.updateGuide} inert={!available && result !== "failed"}>
          <div>
            {available && <p>You're using Web {versions.web}. Save your masters before restarting the app.</p>}
            <nav>
              <a href={updateGuide(versions.installation)} target="_blank" rel="noreferrer">
                How to update <span aria-hidden="true">↗</span>
              </a>
              {result === "failed" && <button type="button" onClick={check}>Try again</button>}
            </nav>
          </div>
        </div>
      </Dialog>
    </div>
  )
}

function App() {
  const [versions, setVersions] = useState<Versions>()
  const [saved] = useState(restore)
  const [ticket, setTicket] = useState(saved.ticket)
  const [tracks, setTracks] = useState<Track[]>(() => saved.draft?.tracks.map(t => ({ ...t, key: t.id })) ?? [])
  const [editor, setEditor] = useState<{ keep: Keep; settings: Settings } | undefined>(() =>
    ticket ? undefined : { keep: saved.draft?.keep ?? "none", settings: saved.draft?.settings ?? defaults })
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
    remember(next)
    changeScreen(() => {
      setTicket(next)
      setEditor(undefined)
      main.current?.focus({ preventScroll: true })
    })
  }

  function edit(keep: Keep, applied: Settings) {
    if (!ticket) return
    const inputs = ticket.tracks.filter(t => keep === "both" || t.side === keep)
    changeScreen(() => {
      if (keep === "expired") setTicket(undefined)
      setTracks(inputs.map(t => ({ ...t, key: t.id, file: tracks.find(old => old.id === t.id)?.file })))
      setEditor({ keep, settings: inputs.length ? applied : defaults })
      main.current?.focus({ preventScroll: true })
    })
  }

  return (
    <>
      <header className={s.top}>
        <div className={s.mark}>Web</div>
        <a href="https://github.com/sergree/matchering" target="_blank" rel="noreferrer"
          className={s.github} aria-label="Matchering on GitHub">
          GitHub <span aria-hidden="true">&#8599;</span>
        </a>
        <Help />
      </header>
      <main className={s.main} ref={main} tabIndex={-1}
        data-empty={!!editor && tracks.length === 0}>
        <Waves />
        <h1><strong>Match</strong>ering</h1>
        {editor ? (
          <Editor keep={editor.keep} initialSettings={editor.settings} tracks={tracks} change={setTracks}
            maxFiles={versions?.max_files} submit={showJob}
            back={ticket ? () => showJob(ticket) : undefined} />
        ) : ticket && <Results key={ticket.jobId} ticket={ticket} edit={edit} />}
      </main>
      <footer className={s.bottom}>
        <span>by <a href="https://github.com/sergree" target="_blank" rel="noreferrer">Sergree</a></span>
        {versions && <Updates versions={versions} />}
      </footer>
    </>
  )
}

createRoot(document.getElementById("root")!).render(<App />)
