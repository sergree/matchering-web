// Copyright (C) 2016-2027 Sergree
// GPLv3, see LICENSE for more details.

import { useCallback, useEffect, useLayoutEffect, useRef, useState } from "react"
import { ApiError, SessionExpired, checkFiles, defaults, newKey, startJob, upload } from "./api"
import type { Selection, Settings, Side, Ticket } from "./api"
import { Setup } from "./Cassette"
import type { Track } from "./Cassette"
import { canReupload, draft, inputs, markExpired, remember, retryExpired } from "./session"
import type { Keep } from "./session"
import { count, selectionError } from "./status"
import { Icon } from "./Icon"
import s from "./App.module.css"

type Props = {
  keep: Keep
  initialRetry?: Selection
  initialSettings: Settings
  tracks: Track[]
  change: React.Dispatch<React.SetStateAction<Track[]>>
  maxFiles?: number
  submit: (ticket: Ticket) => void
  back?: () => void
}

function trackFor(side: Side, file: File): Track {
  return { side, key: newKey(), file, name: file.name }
}

export function Editor({ keep: initialKeep, tracks, change, initialRetry, initialSettings, maxFiles, submit, back }: Props) {
  const [keep, setKeep] = useState(initialKeep)
  const [settings, configure] = useState(initialSettings)
  const [notice, setNotice] = useState("")
  const [pending, setPending] = useState(false)
  const [retry, setRetry] = useState(initialRetry)
  const [check, setCheck] = useState<"pending" | "retry" | undefined>(() =>
    !initialRetry && tracks.some(t => !t.file) ? "pending" : undefined)
  const lock = useRef(false)
  const over = maxFiles !== undefined && tracks.length > maxFiles
  const active = tracks.find(t => !t.id && !t.error && t.file)
  const mixes = tracks.filter(t => t.side === "mix").length
  const refs = tracks.length - mixes
  const profile = tracks.some(t => t.referenceCount !== undefined)
  const invalid = tracks.some(t => t.error)
  const hasExpiredUploads = tracks.some(canReupload)
  const both = mixes > 0 && refs > 0
  const album = mixes > 1 || refs > 1
  const ready = !!retry || both && !active && !invalid && !over && !check

  const reset = useCallback(() => {
    setRetry(undefined)
    setNotice("")
    setKeep("none")
    configure(defaults)
    setCheck(undefined)
    change([])
  }, [change])

  // A job can outlive its input files. Recover its key before checking any uploads.
  useLayoutEffect(() => {
    if (!pending) remember(retry ?? draft(keep, tracks, settings))
  }, [pending, retry, keep, tracks, settings])

  useEffect(() => {
    if (check !== "pending") return
    const controller = new AbortController()
    const signal = AbortSignal.any([controller.signal, AbortSignal.timeout(10000)])
    async function verify() {
      let available: string[]
      try {
        available = await checkFiles(tracks.map(t => t.id!), signal)
      } catch (error) {
        if (controller.signal.aborted) return
        if (!(error instanceof SessionExpired)) {
          setCheck("retry")
          return
        }
        available = []
      }
      if (controller.signal.aborted) return
      if (!available.length && !tracks.some(t => t.file)) {
        reset()
        setNotice("Saved files are no longer available. Choose them again.")
        return
      }
      if (available.length < tracks.length) change(markExpired(tracks, available))
      setCheck(undefined)
    }
    void verify()
    return () => controller.abort()
  }, [check, tracks, change, reset])

  // Keep one upload in flight. A replacement gets a new key even if its name is unchanged.
  useEffect(() => {
    if (!active?.file) return
    const controller = new AbortController()
    const update = (patch: Partial<Track>) => {
      if (!controller.signal.aborted) {
        change(all => all.map(t => t.key === active.key ? { ...t, ...patch } : t))
      }
    }
    upload(active.file, controller.signal).then(
      result => update({ id: result.file_id, referenceCount: result.reference_count }),
      error => update({ error: error instanceof ApiError ? error.message : "Upload failed. Check your connection." }),
    )
    return () => controller.abort()
  }, [active, change])

  function choose(side: Side, files: File[], replace?: string) {
    if (!files.length || lock.current || retry) return
    const kept = tracks.filter(t => t.side === "reference" && t.key !== replace)
    const error = selectionError(side, files, kept)
    if (error) {
      setNotice("Nothing added. " + error)
      return
    }
    if (maxFiles && files.length + tracks.length - (replace ? 1 : 0) > maxFiles) {
      setNotice("Nothing added. Choose up to " + maxFiles + " files in total, including references.")
      return
    }
    setNotice("")
    const next = files.map(file => trackFor(side, file))
    change(all => replace
      ? all.flatMap(t => t.key === replace ? next : t)
      : [...all, ...next])
  }

  function remove(key: string) {
    if (lock.current || retry) return
    setNotice("")
    if (tracks.length === 1) reset()
    else change(all => all.filter(t => t.key !== key))
  }

  async function master() {
    if (!ready || lock.current) return
    lock.current = true
    const request = retry ?? { tracks: inputs(tracks), key: newKey(), settings }
    remember(request)
    setPending(true)
    setNotice("")
    try {
      const job = await startJob(request)
      submit({ ...request, jobId: job.job_id })
    } catch (error) {
      if (error instanceof ApiError && (error.status < 500 || error.status === 507)) {
        setRetry(undefined)
        if (error instanceof SessionExpired || error.status === 404) setCheck("pending")
        else setNotice(error.message)
      } else {
        setRetry(request)
      }
      lock.current = false
      setPending(false)
    }
  }

  return (
    <Setup tracks={tracks} actions={{ choose, remove, settings, configure }} locked={pending || !!retry || !!check}
      notice={notice}
      afterActions={retry ? (
        <button className={s.link} onClick={reset} disabled={pending}>Start fresh</button>
      ) : back && (
        <button className={`${s.link} ${s.previous}`} onClick={back} disabled={pending}>Back to previous results</button>
      )}
      subtitle={
        !tracks.length ? "Master a track or a whole album."
          : check === "pending" ? "Checking saved files…"
          : check === "retry" ? "Could not check the saved files."
          : pending ? "Starting your job…"
          : retry ? "No reply yet. Retry to check the same request."
          : over ? "Choose up to " + maxFiles + " tracks in total."
          : hasExpiredUploads ? "Resend the expired files still in this tab."
          : invalid ? "Replace or remove the marked files to continue."
          : !both ? (mixes ? "Add a reference on the right." : "Add your mix on the left.")
          : album ? <>{count(mixes, "mix")} + {profile ? "1 profile" : count(refs, "reference")} &rarr; {count(mixes, "master")}</>
          : settings.float32 ? "Get 16-bit, 24-bit and 32-bit float WAVs."
          : "Get both 16-bit and 24-bit WAVs."
      }>
      {check === "retry" ? (
        <>
          <button className={s.primary} onClick={() => setCheck("pending")}>Retry</button>
          <button className={s.link} onClick={reset}>Start fresh</button>
        </>
      ) : hasExpiredUploads ? (
        <button className={s.primary} onClick={() => {
          setNotice("")
          change(retryExpired)
        }}>Upload again</button>
      ) : both && (
        <button className={s.primary} disabled={!ready || pending} onClick={master}>
          {retry ? "Retry request" : mixes === 1 ? "Master my mix" : "Master " + count(mixes, "mix")}
          <Icon name="arrow" />
        </button>
      )}
    </Setup>
  )
}
