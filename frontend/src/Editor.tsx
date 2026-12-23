// Copyright (C) 2016-2027 Sergree
// GPLv3, see LICENSE for more details.

import { useEffect, useRef, useState } from "react"
import { ApiError, startJob, upload } from "./api"
import type { Input, Selection, Side, Ticket } from "./api"
import { Cassette } from "./Cassette"
import type { Track } from "./Cassette"
import { count } from "./status"
import { Icon } from "./Icon"
import s from "./App.module.css"

type Props = {
  tracks: Track[]
  change: React.Dispatch<React.SetStateAction<Track[]>>
  maxFiles?: number
  submit: (ticket: Ticket) => void
  back?: () => void
}

function trackFor(side: Side, file: File): Track {
  return { side, key: crypto.randomUUID(), file, name: file.name }
}

export function Editor({ tracks, change, maxFiles, submit, back }: Props) {
  const [notice, setNotice] = useState("")
  const [pending, setPending] = useState(false)
  const [retry, setRetry] = useState<Selection>()
  const [stale, setStale] = useState(false)
  const lock = useRef(false)
  const over = maxFiles !== undefined && tracks.length > maxFiles
  const active = tracks.find(t => !t.id && !t.error && t.file)
  const mixes = tracks.filter(t => t.side === "mix").length
  const refs = tracks.length - mixes
  const invalid = tracks.some(t => t.error)
  const both = mixes > 0 && refs > 0
  const album = mixes > 1 || refs > 1
  const ready = both && !active && !invalid && !over && !stale

  // Keep one upload in flight. A replacement gets a new key even if its name is unchanged
  useEffect(() => {
    if (!active?.file) return
    const controller = new AbortController()
    const update = (patch: Partial<Track>) => {
      if (!controller.signal.aborted) {
        change(all => all.map(t => t.key === active.key ? { ...t, ...patch } : t))
      }
    }
    upload(active.file, controller.signal).then(
      result => update({ id: result.file_id }),
      error => update({ error: error instanceof ApiError ? error.message : "Upload failed. Check your connection." }),
    )
    return () => controller.abort()
  }, [active, change])

  function choose(side: Side, files: File[], replace?: string) {
    if (!files.length || lock.current || retry) return
    if (!replace && maxFiles && files.length + tracks.length > maxFiles) {
      setNotice("Nothing added. Choose up to " + maxFiles + " files in total, including references.")
      return
    }
    setNotice("")
    const next = files.map(file => trackFor(side, file))
    change(all => replace
      ? all.map(t => t.key === replace ? next[0] : t)
      : [...all, ...next])
  }

  function remove(key: string) {
    if (lock.current || retry) return
    setNotice("")
    change(all => all.filter(t => t.key !== key))
  }

  function reupload() {
    setStale(false)
    setNotice("")
    change(all => all.filter(t => t.file).map(t => trackFor(t.side, t.file!)))
  }

  async function master() {
    if (!ready || lock.current) return
    lock.current = true
    const inputs: Input[] = tracks.map(({ side, name, id }) => ({ side, name, id: id! }))
    const request = retry ?? { tracks: inputs, key: crypto.randomUUID() }
    setPending(true)
    setNotice("")
    try {
      const job = await startJob(request)
      submit({ ...request, jobId: job.job_id })
    } catch (error) {
      if (error instanceof ApiError && (error.status < 500 || error.status === 507)) {
        setRetry(undefined)
        setNotice(error.message)
        setStale(error.status === 403 || error.status === 404)
      } else {
        setRetry(request)
        setNotice("No reply from the server. Retry to check the same request.")
      }
      lock.current = false
      setPending(false)
    }
  }

  return (
    <>
      <p className={s.subtitle} role="status">
        {!tracks.length ? "Master a track or a whole album."
          : over ? "Choose up to " + maxFiles + " tracks in total."
          : pending ? "Starting your job..."
          : invalid ? "Replace or remove the marked files to continue."
          : !both ? (mixes ? "Add a reference on the right." : "Add your mix on the left.")
          : album ? <>{count(mixes, "mix")} + {count(refs, "reference")} &rarr; {count(mixes, "master")}</>
          : "Get both 16-bit and 24-bit WAVs."}
      </p>
      <Cassette tracks={tracks} actions={{ choose, remove }} locked={pending || !!retry} />
      <div className={s.feedback} aria-hidden={!!tracks.length}>
        <span className={s.pointer}>Drop one or more tracks on each side, or click to choose.</span>
        <span className={s.touch}>Tap either reel to add one or more tracks.</span>
      </div>
      {notice && <p className={s.problem} role="alert">{notice}</p>}
      <div className={s.actions}>
        {stale ? (
          <button className={s.primary} onClick={reupload}>
            {tracks.every(t => t.file) ? "Upload again" : "Choose files again"}
          </button>
        ) : both && (
          <button className={s.primary} disabled={!ready || pending} onClick={master}>
            {retry ? "Retry request" : mixes === 1 ? "Master my mix" : "Master " + count(mixes, "mix")}
            <Icon name="arrow" />
          </button>
        )}
      </div>
      {back && (
        <button className={`${s.link} ${s.previous}`} onClick={back} disabled={pending || !!retry}>Back to previous results</button>
      )}
    </>
  )
}
