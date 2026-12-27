// Copyright (C) 2016-2027 Sergree
// GPLv3, see LICENSE for more details.

import { useCallback, useEffect, useRef, useState } from "react"
import type { ReactNode } from "react"
import { createRoot } from "react-dom/client"
import { defaults, newKey } from "../api"
import type { Job, Side } from "../api"
import { Cassette, Setup } from "../Cassette"
import { Frame } from "../Frame"
import { Icon } from "../Icon"
import { Again, Downloads } from "../Results"
import type { Keep } from "../session"
import { progress } from "../status"
import { changeScreen } from "../transition"
import { BrowserHelp, Local, Mode } from "./About"
import { filename, fitSelection, formats, limits, selectionHint, selectionProblem, startupSteps } from "./rules"
import type { Reply, Source, Startup } from "./rules"
import { useEngine } from "./useEngine"
import versions from "../../build/versions.json?raw"
import app from "../App.module.css"
import s from "./Browser.module.css"

const version = JSON.parse(versions)
const moreTracks = (
  <span>Add more <span className={s.wide}>in the local app</span><span className={s.narrow}>locally</span></span>
)
const capacity = {
  mix: <Local label="Install Matchering Web for free with uvx or Docker to master multiple mixes together">{moreTracks}</Local>,
  reference: <Local label={`Install Matchering Web for free with uvx or Docker to use more than ${limits.reference} references`}>{moreTracks}</Local>,
}

function SelectionMessage({ children }: { children: ReactNode }) {
  const [last, remember] = useState<ReactNode>()
  useEffect(() => {
    // oxlint-disable-next-line react/set-state-in-effect -- Keep the previous text visible as the row collapses
    if (children) remember(children)
  }, [children])

  return (
    <div className={s.message} inert={!children}>
      <div><p className={app.problem} role={children ? "alert" : undefined}>{children ?? last}</p></div>
    </div>
  )
}

// A failed measurement cannot take away downloads already held by this tab
function withUnavailableDetails(job: Job): Job {
  const item = job.items[0]
  if (item.details?.state === "done") return job
  const error = "Measurements unavailable. Your WAVs are ready."
  return { ...job, items: [{ ...item, details: { state: "failed", error } }] }
}

function StartupProgress({ startup }: { startup: Startup }) {
  if (startup.type === "download") return (
    <>
      <div role="status">Loading the audio engine…</div>
      <div className={s.download}>
        <progress value={startup.percent} max={100} aria-label="Engine download" />
        <span aria-hidden="true">{startup.percent}%</span>
      </div>
    </>
  )

  const active = startup.type === "starting" ? startup.step : undefined
  const step = active ? startupSteps.indexOf(active) + 1 : startupSteps.length
  return (
    <div role="status" aria-atomic="true">
      Starting Matchering…
      <div className={s.download}>
        <div className={s.steps} aria-hidden="true">
          {startupSteps.map(name => <span key={name} className={name === active ? s.active : undefined} />)}
        </div>
        <span>Step {step} of {startupSteps.length}</span>
      </div>
    </div>
  )
}

function Browser() {
  const [tracks, setTracks] = useState<Source[]>([])
  const [settings, configure] = useState(defaults)
  const [notice, setNotice] = useState<ReactNode>()
  const [checking, setChecking] = useState(false)
  const [job, setJob] = useState<Job>()
  const [profileName, setProfileName] = useState<string>()
  const main = useRef<HTMLElement>(null)
  const boot = useRef<HTMLDivElement>(null)
  const [entered, setEntered] = useState(false)
  const selection = useRef<{ files: Source[]; total: number; replace?: string } | null>(null)
  const urls = useRef<string[]>([])
  const { startup, preparing, failure, send, restart, cancel } = useEngine(receive)
  const booting = startup.type !== "ready"
  const mix = tracks.find(t => t.side === "mix")
  const refs = tracks.filter(t => t.side === "reference")
  const deck = tracks.map(t => ({ ...t, key: t.id }))
  const ready = mix && refs.length > 0
  const measure = useCallback(async () => {
    send({ type: "measure" })
    setJob(current => current && { ...current, items: [{ ...current.items[0], details: { state: "running" } }] })
  }, [send])

  useEffect(() => {
    if (booting || !boot.current) return
    if (document.hidden || !boot.current.animate || matchMedia("(prefers-reduced-motion: reduce)").matches) {
      setEntered(true)
      return
    }
    const fade = boot.current.animate([{ opacity: 1 }, { opacity: 0 }], { duration: 200, fill: "forwards" })
    fade.onfinish = () => setEntered(true)
    return () => fade.cancel()
  }, [booting])

  function release() {
    urls.current.forEach(url => URL.revokeObjectURL(url))
    urls.current = []
  }
  useEffect(() => release, [])

  function link(data: BlobPart, type = "audio/wav") {
    const url = URL.createObjectURL(new Blob([data], { type }))
    urls.current.push(url)
    return url
  }

  function receive(reply: Reply) {
    switch (reply.type) {
      case "checked": {
        const pending = selection.current
        if (!pending) return
        const { files, total, replace } = pending
        if (files.length < total) {
          const label = files[0].side === "mix" ? "mixes" : "references"
          setNotice(<span className={s.notice}>
            Added {files.length} of {total} {label}.
          </span>)
        }
        if (reply.count) files[0].referenceCount = reply.count
        setTracks(replace ? tracks.flatMap(t => t.id === replace ? files : t) : [...tracks, ...files])
        selection.current = null
        setChecking(false)
        break
      }
      case "invalid": {
        const name = (selection.current?.files ?? tracks).find(t => t.id === reply.id)?.name
        selection.current = null
        setChecking(false)
        changeScreen(() => {
          setJob(undefined)
          setNotice(<>{name && <><bdi>{name}</bdi> · </>}{reply.message}
            {reply.local && <> <Local /></>}</>)
        })
        break
      }
      case "reference":
        if (job) setJob({ ...job, stage: "analyzing", reference_count: refs.length,
          reference_id: refs[reply.index].id, reference_index: reply.index + 1 })
        break
      case "progress":
        if (job) setJob({ ...job, stage: "mastering", items: [{ ...job.items[0], stage: reply.stage }] })
        break
      case "finished": {
        if (!mix || !job) return
        const { audio, report, warnings } = reply
        const result: Job = {
          settings, state: "done",
          items: [{
            state: "done", target_id: mix.id, warnings, report: link(report, "application/json"),
            wav16: link(audio.wav16), wav24: link(audio.wav24), wav32: audio.wav32 && link(audio.wav32),
            preview_target: link(audio.preview_target), preview_result: link(audio.preview_result),
          }],
        }
        changeScreen(() => setJob(result))
        break
      }
      case "profile": {
        if (job?.state !== "done" || refs[0].referenceCount) return
        const profile = link(reply.profile, "application/octet-stream")
        const suffix = refs.length === 1 ? "" : " + " + (refs.length - 1) + " more [" + reply.tag + "]"
        setProfileName(filename(refs[0].name) + suffix + ".mgprofile")
        setJob(current => current && { ...current, profile })
        break
      }
      case "measured":
        setJob(current => current?.state === "done"
          ? { ...current, items: [{ ...current.items[0], details: reply.levels }] } : current)
        break
    }
  }

  function referenceLimit() {
    setNotice(<span className={s.notice}>
      Select a file name to replace one of the {limits.reference} references.
    </span>)
  }

  function choose(side: Side, selected: File[], replace?: string) {
    if (!selected.length || selection.current) return
    const files = fitSelection(tracks, side, selected, replace)
    const problem = selectionProblem(tracks, side, files, replace)
    if (problem) {
      if (typeof problem === "string") setNotice(problem)
      else setNotice(
        <span className={s.notice}>
          {problem.local} {problem.setting && <>
            <a href="https://github.com/sergree/matchering-web/blob/master/API.md#limits-and-temporary-files"
              target="_blank" rel="noreferrer">{problem.setting} <span aria-hidden="true">↗</span></a>{" "}
            before you <Local>run locally</Local>.
          </>}
        </span>
      )
      return
    }
    const inputs = files.map(file => ({ id: newKey(), name: file.name, side, file }))
    selection.current = { files: inputs, total: selected.length, replace }
    setChecking(true)
    setNotice(undefined)
    send({ type: "inspect", files: inputs })
  }

  function remove(key: string) {
    setNotice(undefined)
    setTracks(tracks.filter(track => track.id !== key))
    if (tracks.length === 1) configure(defaults)
  }

  function master() {
    if (!mix || !ready || preparing || selection.current || job) return
    changeScreen(() => {
      setNotice(undefined)
      setJob({ settings, state: "running", items: [{ state: "running", target_id: mix.id, stage: "loading" }] })
      main.current?.focus({ preventScroll: true })
    })
    send({ type: "master", files: tracks, settings })
  }

  function edit(keep: Keep) {
    changeScreen(() => {
      if (keep !== "both") setTracks(tracks.filter(t => t.side === keep))
      if (keep === "none") configure(defaults)
      setJob(undefined)
      setProfileName(undefined)
      setNotice(undefined)
      main.current?.focus({ preventScroll: true })
    })
    if (failure) reset()
    else {
      release()
      // Keep the verified runtime ready for the next pair, including offline
      send({ type: "clear" })
    }
  }

  function cancelMaster() {
    cancel()
    changeScreen(() => {
      setJob(undefined)
      main.current?.focus({ preventScroll: true })
    })
  }

  function reset() {
    selection.current = null
    setChecking(false)
    setJob(undefined)
    setProfileName(undefined)
    setNotice(undefined)
    release()
    setEntered(false)
    restart()
  }

  if (failure && job?.state !== "done") return (
    <main className={s.failure}>
      <h2>Audio engine unavailable</h2>
      <p role="alert">{failure}</p>
      <nav><button className={app.primary} onClick={reset}>Try again</button><Local /></nav>
    </main>
  )
  if (booting || !entered) return (
    <div className="boot" ref={boot}>
      <StartupProgress startup={startup} />
      <p className={s.privacy}>No installation. Your audio stays on your device.</p>
    </div>
  )

  return (
    <Frame main={main} empty={!tracks.length} help={<BrowserHelp />} mode={!failure && <Mode />}
      versions={<span>Core {version.core} · Web {version.web}</span>}>
      {!job ? (
        <Setup tracks={deck} actions={{ choose, remove, settings, configure }} locked={checking}
          mode={{ formats, max: limits, hint: selectionHint,
            onFull: referenceLimit, capacity }}
          afterActions={<SelectionMessage>{notice}</SelectionMessage>}
          subtitle={
            checking ? "Checking audio and profiles…"
              : !tracks.length ? "Master a track in your browser."
              : !ready ? mix ? "Add a reference on the right." : "Add your mix on the left."
              : settings.float32 ? "Get 16-bit, 24-bit and 32-bit float WAVs."
              : "Get both 16-bit and 24-bit WAVs."
          }>
          {ready && <button className={`${app.primary} ${s.master}`} disabled={checking || preparing} onClick={master}>
            <span aria-hidden={preparing}>Master my mix <Icon name="arrow" /></span>
            <span aria-hidden={!preparing}>Preparing…</span>
          </button>}
        </Setup>
      ) : job.state === "running" ? (
        <>
          <p className={app.subtitle} role="status">Mastering in progress…</p>
          <Cassette tracks={deck} spinning />
          <div className={app.progress} data-preview="false">
            <h2 role="status">{progress(job)}</h2>
            <p><bdi>{job.stage === "analyzing" ? refs[job.reference_index! - 1].name : mix?.name}</bdi></p>
            <button className={app.link} onClick={cancelMaster}>Cancel</button>
          </div>
        </>
      ) : (
        <>
          <p className={app.subtitle} role="status">Your master is ready.</p>
          <Downloads tracks={tracks} job={failure ? withUnavailableDetails(job) : job} measure={measure}
            filenames={{ mix: filename(mix!.name), profile: profileName }}>
            <Again edit={edit} ready={1} single />
          </Downloads>
        </>
      )}
    </Frame>
  )
}

createRoot(document.getElementById("root")!).render(<Browser />)
