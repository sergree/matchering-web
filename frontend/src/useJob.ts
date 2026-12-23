// Copyright (C) 2016-2027 Sergree
// GPLv3, see LICENSE for more details.

import { useEffect, useState } from "react"
import { ApiError, cancelJob, getJob } from "./api"
import type { Job } from "./api"
import { finished } from "./status"

export function useJob(id: string) {
  const [job, setJob] = useState<Job>()
  const [offline, setOffline] = useState(false)
  const [expired, setExpired] = useState(false)
  const [stopping, setStopping] = useState(false)
  const [cancelError, setCancelError] = useState(false)
  const [refresh, setRefresh] = useState(0)

  useEffect(() => {
    if (expired || stopping) return
    const controller = new AbortController()
    let timer: number
    async function poll() {
      try {
        const signal = AbortSignal.any([controller.signal, AbortSignal.timeout(15000)])
        const next = await getJob(id, signal)
        if (controller.signal.aborted) return
        setJob(next)
        setOffline(false)
        if (!finished(next)) {
          timer = window.setTimeout(poll, 650)
        } else if (next.expires_at) {
          const until = Date.parse(next.expires_at) - Date.now()
          timer = window.setTimeout(poll, Math.max(10000, Math.min(until + 100, 2147483647)))
        }
      } catch (error) {
        if (controller.signal.aborted) return
        if (error instanceof ApiError && (error.status === 403 || error.status === 404)) {
          setExpired(true)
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
  }, [id, expired, stopping, refresh])

  async function cancel() {
    if (stopping) return
    setStopping(true)
    setCancelError(false)
    try {
      setJob(await cancelJob(id))
    } catch {
      setCancelError(true)
    } finally {
      setStopping(false)
    }
  }

  return { job, offline, expired, stopping, cancel, cancelError, retry: () => setRefresh(n => n + 1) }
}
