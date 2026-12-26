// Copyright (C) 2016-2027 Sergree
// GPLv3, see LICENSE for more details.

import { useEffect, useRef, useState } from "react"
import { createRoot } from "react-dom/client"
import { defaults } from "./api"
import type { Selection, Settings, Ticket, Versions } from "./api"
import type { Track } from "./Cassette"
import { Dialog } from "./Dialog"
import { Editor } from "./Editor"
import { Icon } from "./Icon"
import { Frame } from "./Frame"
import { Help } from "./Help"
import { Results } from "./Results"
import { remember, restore } from "./session"
import type { Keep } from "./session"
import { changeScreen } from "./transition"
import { checkForUpdates, updateGuide } from "./updates"
import s from "./App.module.css"

function LocalHelp() {
  return (
    <Help guide={
      <a href="https://github.com/sergree/matchering-web#how-it-works" target="_blank" rel="noreferrer">
        Web guide <span aria-hidden="true">&#8599;</span>
      </a>
    }>
      <p>Audio goes to the computer running Matchering Web. Save your masters before the links expire or you stop the app.</p>
    </Help>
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
  const selection = saved.retry ?? saved.draft
  const [tracks, setTracks] = useState<Track[]>(() => selection?.tracks.map(t => ({ ...t, key: t.id })) ?? [])
  const [editor, setEditor] = useState<{ keep: Keep; settings: Settings; retry?: Selection } | undefined>(() =>
    ticket ? undefined : {
      keep: saved.draft?.keep ?? "none", settings: selection?.settings ?? defaults, retry: saved.retry,
    })
  const main = useRef<HTMLElement>(null)

  useEffect(() => {
    fetch("/ui.json")
      .then(response => response.ok ? response.json() : undefined)
      .then(setVersions)
      .catch(() => setVersions(undefined))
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
    <Frame main={main} empty={!!editor && tracks.length === 0} help={<LocalHelp />}
      versions={versions && <Updates versions={versions} />}>
      {editor ? (
        <Editor keep={editor.keep} initialRetry={editor.retry} initialSettings={editor.settings} tracks={tracks} change={setTracks}
          maxFiles={versions?.max_files} submit={showJob}
          back={ticket ? () => showJob(ticket) : undefined} />
      ) : ticket && <Results key={ticket.jobId} ticket={ticket} edit={edit} />}
    </Frame>
  )
}

createRoot(document.getElementById("root")!).render(<App />)
