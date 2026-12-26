// Copyright (C) 2016-2027 Sergree
// GPLv3, see LICENSE for more details.

import { useCallback, useState } from "react"
import type { ReactNode } from "react"
import { defaults, requestDetails } from "./api"
import { Details } from "./Details"
import { Dialog } from "./Dialog"
import { Cassette } from "./Cassette"
import { Icon } from "./Icon"
import { Player } from "./Player"
import { count, finished, issues, progress, trackNotes } from "./status"
import type { Input, Job, Settings, Ticket } from "./api"
import type { Keep } from "./session"
import { useJob } from "./useJob"
import s from "./App.module.css"

interface Props {
  ticket: Ticket
  edit: (keep: Keep, applied: Settings) => void
}

function DownloadTime({ expires }: { expires: string }) {
  const end = new Date(expires)
  const time = end.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" })
  // oxlint-disable-next-line react/purity -- A tab can stay open past midnight
  const day = end.toDateString() === new Date().toDateString()
    ? "" : end.toLocaleDateString([], { month: "short", day: "numeric" }) + ", "
  return <p className={s.expiry}>Download links work until <time dateTime={expires}>{day}{time}</time>.</p>
}

type DownloadProps = {
  tracks: Input[]
  job: Job
  refresh?: () => void
  measure: (id: string, signal: AbortSignal) => Promise<unknown>
  filenames?: { mix: string; profile?: string }
  children: ReactNode
}

export function Downloads({ tracks, job, refresh, measure, filenames, children }: DownloadProps) {
  const [expanded, setExpanded] = useState(false)
  const [picked, setPicked] = useState("")
  const mixes = tracks.filter(t => t.side === "mix")
  const ready = job.items.filter(t => t.state === "done")
  const current = ready.find(t => t.target_id === picked) ?? ready[0]
  if (!current) return children
  const hasNotes = ready.some(item => item.warnings?.length)
  const notes = trackNotes(current.warnings)
  const label = (id: string) => {
    const index = mixes.findIndex(t => t.id === id)
    return (mixes.length > 1 ? (index + 1) + ". " : "") + mixes[index].name
  }

  return (
    <div className={s.workspace} data-expanded={expanded}>
      <div className={s.downloads} data-album={mixes.length > 1}>
        <div className={s.track} data-notes={hasNotes}>
          {ready.length === 1 ? (
            <h2 title={label(current.target_id)}><bdi>{label(current.target_id)}</bdi></h2>
          ) : (
            <label className={s.pick}>Preview
              <select value={current.target_id} onChange={event => setPicked(event.target.value)}>
                {ready.map(item => <option key={item.target_id} value={item.target_id}>{label(item.target_id)}</option>)}
              </select>
            </label>
          )}
          {hasNotes && (
            <Dialog label="Track notes" className={notes?.info ? s.info : s.notice} inert={!notes}
              trigger={<><Icon name="notice" /><Icon name="info" /></>}>
              <div className={s.file}><bdi>{label(current.target_id)}</bdi></div>
              {notes?.entries.map(note => <p key={note.title}><strong>{note.title}</strong><br />{note.text}</p>)}
            </Dialog>
          )}
        </div>
        {current.preview_target && current.preview_result && (
          <Player original={current.preview_target} master={current.preview_result} />
        )}
        <div className={s.wav}>
          <a className={s.primary} href={current.wav16} download={filenames ? filenames.mix + " (Matchering 16-bit).wav" : true}><Icon name="download" />16-bit WAV</a>
          <a className={s.primary} href={current.wav24} download={filenames ? filenames.mix + " (Matchering 24-bit).wav" : true}><Icon name="download" />24-bit WAV</a>
          {current.wav32 && (
            <a className={s.primary} href={current.wav32} download={filenames ? filenames.mix + " (Matchering 32-bit float).wav" : true}
              title="For editing. No final limiter or normalization. Peaks may exceed 0 dBFS.">
              <Icon name="download" />
              <span>32-bit float<small>No limiter</small></span>
            </a>
          )}
        </div>
        <div className={s.tools}>
          {job.zip && (
            <a className={s.zip} href={job.zip} download>
              <Icon name="download" />Download {count(ready.length, "master")} (.zip)
            </a>
          )}
          <button className={s.link} aria-expanded={expanded} aria-controls="details"
            onClick={() => setExpanded(!expanded)}>
            <Icon name="graph" /> Details <Icon name="down" />
          </button>
        </div>
        {job.expires_at && <DownloadTime expires={job.expires_at} />}
      </div>
      <div id="details" className={s.drawer} inert={!expanded}>
        <div>
          <Details key={current.target_id} open={expanded} measure={measure} profileName={filenames?.profile} item={current}
            eqOff={job.settings?.eq_strength === 0} profile={job.profile}
            imported={tracks.some(t => t.referenceCount !== undefined)} refresh={refresh} />
        </div>
      </div>
      {children}
    </div>
  )
}

type AgainProps = {
  edit: (keep: Keep) => void
  failed?: boolean
  ready: number
  single?: boolean
}

export function Again({ edit, failed, ready, single }: AgainProps) {
  const [again, setAgain] = useState(false)
  return (
    <div className={s.again}>
      {failed && (
        <button className={ready ? s.link : s.primary} onClick={() => edit("both")}>Edit tracks</button>
      )}
      <button className={s.link} aria-expanded={again} aria-controls="choices" onClick={() => setAgain(!again)}>
        Master another <Icon name="down" />
      </button>
      <div id="choices" className={s.choices} inert={!again}>
        <div>
          <button onClick={() => edit("reference")}>Keep references</button>
          <button onClick={() => edit("mix")}>{single ? "Keep mix" : "Keep mixes"}</button>
          <button onClick={() => edit("none")}>Start fresh</button>
        </div>
      </div>
      {ready > 0 && <a className={s.star} href="https://github.com/sergree/matchering" target="_blank" rel="noreferrer">
        <Icon name="star" /> Star on GitHub
      </a>}
    </div>
  )
}

export function Results({ ticket, edit: onEdit }: Props) {
  const { job, expired, offline, retry, stopping, cancel, cancelError } = useJob(ticket.jobId)
  const edit = (keep: Keep) => onEdit(keep, job?.settings ?? ticket.settings ?? defaults)
  const measure = useCallback((id: string, signal: AbortSignal) =>
    requestDetails(ticket.jobId, id, signal), [ticket.jobId])
  const name = (id?: string) => ticket.tracks.find(track => track.id === id)?.name
  const done = job && finished(job)
  const ready = job?.items.filter(t => t.state === "done").length ?? 0
  const current = job?.items.find(t => t.state === "running")
  const reference = job?.stage === "analyzing"
  const file = name(reference ? job?.reference_id : current?.target_id)
  const title = job?.state === "cancelled" ? "Mastering cancelled."
    : job?.state === "failed" ? "Could not finish mastering."
    : ready === 1 ? "Your master is ready." : count(ready, "master") + " are ready."
  const errors = job ? issues(job, ticket.tracks) : []

  if (expired) return (
    <>
      <p role="status" className={s.subtitle}>This job is no longer available.</p>
      <button className={s.primary} onClick={() => edit("expired")}>Choose tracks</button>
    </>
  )
  return (
    <>
      <p className={s.subtitle} role="status">{done ? title : "Mastering in progress…"}</p>
      {!done && (
        <>
          {!ready && <Cassette tracks={ticket.tracks.map(t => ({ ...t, key: t.id }))} spinning={job?.state === "running"} />}
          <div className={s.progress} data-preview={ready > 0}>
            <h2 role="status">{job ? progress(job) : "Getting job status…"}</h2>
            <p title={file}><bdi>{file}</bdi></p>
            {job && job.stage !== "packaging" && (
              <button className={s.link} disabled={stopping || job.state === "cancelling"} onClick={cancel}>
                {stopping || job.state === "cancelling" ? "Cancelling…" : "Cancel"}
              </button>
            )}
            {cancelError && <p role="alert">Could not confirm cancellation. Check the job status and try again.</p>}
          </div>
        </>
      )}
      {offline && <p role="status" className={s.problem}>
        Connection lost. Reconnecting… <button className={s.link} onClick={retry}>Retry now</button>
      </p>}
      {errors.length > 0 && (
        <div className={s.issues} role="alert">
          {errors.map((error, index) => (
            <p key={index} className={s.problem}>
              {error.file && <strong><bdi>{error.file}</bdi> · </strong>}
              {error.message}{error.code && " (" + error.code + ")"}
            </p>
          ))}
        </div>
      )}
      {job && <Downloads tracks={ticket.tracks} job={job} measure={measure} refresh={retry}>
        {done && <Again edit={edit} failed={job.state !== "done"} ready={ready} />}
      </Downloads>}
    </>
  )
}
