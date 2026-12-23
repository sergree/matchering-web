// Copyright (C) 2016-2027 Sergree
// GPLv3, see LICENSE for more details.

import { useState } from "react"
import { Cassette } from "./Cassette"
import { Icon } from "./Icon"
import { Player } from "./Player"
import { count, finished, issues, progress } from "./status"
import type { Job, Side, Ticket } from "./api"
import { useJob } from "./useJob"
import s from "./App.module.css"

export type Keep = Side | "both" | "none" | "expired"

interface Props {
  ticket: Ticket
  edit: (keep: Keep) => void
}

function DownloadTime({ expires }: { expires: string }) {
  const end = new Date(expires)
  const time = end.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" })
  const day = end.toDateString() === new Date().toDateString()
    ? "" : end.toLocaleDateString([], { month: "short", day: "numeric" }) + ", "
  return <p className={s.expiry}>Download links work until <time dateTime={expires}>{day}{time}</time>.</p>
}

function Downloads({ ticket, job }: { ticket: Ticket; job: Job }) {
  const [picked, setPicked] = useState("")
  const mixes = ticket.tracks.filter(t => t.side === "mix")
  const ready = job.items.filter(t => t.state === "done")
  const current = ready.find(t => t.target_id === picked) ?? ready[0]
  if (!current) return null
  const label = (id: string) => {
    const index = mixes.findIndex(t => t.id === id)
    return (mixes.length > 1 ? (index + 1) + ". " : "") + mixes[index].name
  }

  return (
    <div className={s.downloads}>
      {ready.length === 1 ? (
        <h2 title={label(current.target_id)}><bdi>{label(current.target_id)}</bdi></h2>
      ) : (
        <label className={s.pick}>Preview
          <select value={current.target_id} onChange={event => setPicked(event.target.value)}>
            {ready.map(item => <option key={item.target_id} value={item.target_id}>{label(item.target_id)}</option>)}
          </select>
        </label>
      )}
      {current.preview_target && current.preview_result && (
        <Player key={current.target_id} original={current.preview_target} master={current.preview_result} />
      )}
      <div className={s.exports}>
        {job.zip && (
          <a className={s.zip} href={job.zip} download>
            <Icon name="download" />Download {count(ready.length, "master")} (.zip)
          </a>
        )}
        <div className={s.wav}>
          <a className={s.primary} href={current.wav16} download><Icon name="download" />16-bit WAV</a>
          <a className={s.primary} href={current.wav24} download><Icon name="download" />24-bit WAV</a>
        </div>
      </div>
      {job.expires_at && <DownloadTime expires={job.expires_at} />}
    </div>
  )
}

export function Results({ ticket, edit }: Props) {
  const { job, expired, offline, retry, stopping, cancel, cancelError } = useJob(ticket.jobId)
  const [again, setAgain] = useState(false)
  const name = (id?: string) => ticket.tracks.find(track => track.id === id)?.name
  const done = job && finished(job)
  const ready = job?.items.filter(t => t.state === "done").length ?? 0
  const current = job?.items.find(t => t.state === "running")
  const reference = job?.stage === "analyzing"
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
      <p className={s.subtitle} role="status">{done ? title : "Mastering in progress"}</p>
      {!done && (
        <>
          {!ready && <Cassette tracks={ticket.tracks.map(t => ({ ...t, key: t.id }))} spinning={job?.state === "running"} />}
          <div className={s.progress} data-preview={ready > 0}>
            <h2 role="status">{job ? progress(job) : "Getting job status..."}</h2>
            <p><bdi>{name(reference ? job?.reference_id : current?.target_id)}</bdi></p>
            {job && job.stage !== "packaging" && (
              <button className={s.link} disabled={stopping || job.state === "cancelling"} onClick={cancel}>
                {stopping || job.state === "cancelling" ? "Cancelling..." : "Cancel"}
              </button>
            )}
            {cancelError && <p role="alert">Could not confirm cancellation. Check the job status and try again.</p>}
          </div>
        </>
      )}
      {offline && <p role="status" className={s.problem}>
        Connection lost. Reconnecting... <button className={s.link} onClick={retry}>Retry now</button>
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
      {job && <Downloads ticket={ticket} job={job} />}
      {done && (
        <div className={s.again}>
          {job.state !== "done" && (
            <button className={ready ? s.link : s.primary} onClick={() => edit("both")}>Edit tracks</button>
          )}
          <button className={s.link} aria-expanded={again} onClick={() => setAgain(!again)}>
            Master another <Icon name="down" />
          </button>
          {again && <div className={s.choices}>
            <button onClick={() => edit("reference")}>Keep references</button>
            <button onClick={() => edit("mix")}>Keep mixes</button>
            <button onClick={() => edit("none")}>Start fresh</button>
          </div>}
          {ready > 0 && <a className={s.star} href="https://github.com/sergree/matchering" target="_blank" rel="noreferrer">
            <Icon name="star" /> Star on GitHub
          </a>}
        </div>
      )}
    </>
  )
}
