// Copyright (C) 2016-2027 Sergree
// GPLv3, see LICENSE for more details.

import { useCallback, useEffect, useRef, useState } from "react"
import { ApiError, SessionExpired, cancelJob, getJob } from "./api"
import type { Job } from "./api"
import { finished } from "./status"
import { changeScreen } from "./transition"

export function useJob(id: string) {
  const [job, setJob] = useState<Job>()
  const [offline, setOffline] = useState(false)
  const [expired, setExpired] = useState(false)
  const [stopping, setStopping] = useState(false)
  const [cancelError, setCancelError] = useState(false)
  const [refresh, setRefresh] = useState(0)
  const retry = useCallback(() => setRefresh(n => n + 1), [])
  const screen = useRef("progress")

  const publish = useCallback((next: Job) => {
    const view = finished(next) ? "results" : next.items.some(item => item.state === "done") ? "preview" : "progress"
    if (screen.current === view) setJob(next)
    else changeScreen(() => setJob(next))
    screen.current = view
  }, [])

  useEffect(() => {
    if (expired || stopping) return
    const controller = new AbortController()
    let timer: number
    async function poll() {
      try {
        const signal = AbortSignal.any([controller.signal, AbortSignal.timeout(15000)])
        const next = await getJob(id, signal)
        if (controller.signal.aborted) return
        publish(next)
        setOffline(false)
        const measuring = next.items.some(item => item.details?.state === "queued" || item.details?.state === "running")
        if (!finished(next) || measuring) {
          // Poll faster until the server publishes the profile, then wait for loudness as usual
          const waitingForProfile = !next.profile && next.items.length === 1 && next.items[0].details?.state === "running"
          timer = window.setTimeout(poll, waitingForProfile ? 200 : 650)
        } else if (next.expires_at) {
          const until = Date.parse(next.expires_at) - Date.now()
          timer = window.setTimeout(poll, Math.max(10000, Math.min(until + 100, 2147483647)))
        }
      } catch (error) {
        if (controller.signal.aborted) return
        if (error instanceof SessionExpired || (error instanceof ApiError && error.status === 404)) {
          changeScreen(() => setExpired(true))
        } else {
          setOffline(true)
          timer = window.setTimeout(poll, 2500)
        }
      }
    }
    void poll()
    return () => {
      controller.abort()
      window.clearTimeout(timer)
    }
  }, [id, expired, stopping, refresh, publish])

  async function cancel() {
    if (stopping) return
    setStopping(true)
    setCancelError(false)
    try {
      publish(await cancelJob(id))
    } catch {
      setCancelError(true)
    } finally {
      setStopping(false)
    }
  }

  return { job, offline, expired, stopping, cancel, cancelError, retry }
}
