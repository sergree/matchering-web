// Copyright (C) 2016-2027 Sergree
// GPLv3, see LICENSE for more details.

import { useCallback, useEffect, useEffectEvent, useRef, useState } from "react"
import type { Request, Reply } from "./rules"

const loading = "Loading the audio engine…"

export function useEngine(receive: (reply: Reply) => void) {
  const [attempt, setAttempt] = useState(0)
  const [status, setStatus] = useState(loading)
  const [failure, setFailure] = useState("")
  const [percent, setPercent] = useState(0)
  const [preparing, setPreparing] = useState(false)
  const port = useRef<MessagePort | null>(null)
  const reconnect = useRef<(() => void) | null>(null)
  const deliver = useEffectEvent(receive)

  useEffect(() => {
    if (!window.isSecureContext || !window.Worker || !window.WebAssembly || !crypto.subtle) {
      // oxlint-disable-next-line react/set-state-in-effect -- Check browser support on each startup attempt
      setFailure("Use a desktop browser with WebAssembly and a secure connection, or run locally.")
      return
    }
    let worker: Worker
    try {
      worker = new Worker(new URL("./loader.ts", import.meta.url), { type: "module" })
    } catch {
      setFailure("Couldn’t start a worker in this browser.")
      return
    }
    let timeout: number
    let stopped = false

    function stop() {
      clearTimeout(timeout)
      stopped = true
      reconnect.current = null
      port.current?.close()
      port.current = null
      worker.terminate()
    }
    function fail(message: string) {
      if (stopped) return
      stop()
      setFailure(message)
    }
    function waitForProgress() {
      clearTimeout(timeout)
      timeout = window.setTimeout(() => fail("The engine took too long to start. Try again or run locally."), 120000)
    }
    worker.onerror = () => fail("The audio engine stopped. Try again or run locally.")
    const unreadable = () => fail("Couldn’t read the result. Try again or run locally.")
    worker.onmessageerror = unreadable
    function onReply({ data }: MessageEvent<Reply>) {
      if (stopped) return
      switch (data.type) {
        case "download": waitForProgress(); setPercent(data.percent); break
        case "starting": waitForProgress(); setStatus("Starting Matchering…"); break
        case "ready": clearTimeout(timeout); setStatus(""); setPreparing(false); break
        case "failed": fail(data.message); break
        default: deliver(data)
      }
    }
    worker.onmessage = onReply

    function connect() {
      port.current?.close()
      const { port1, port2 } = new MessageChannel()
      port.current = port1
      port1.onmessage = event => {
        if (port.current === port1) onReply(event)
      }
      port1.onmessageerror = unreadable
      worker.postMessage(port2, [port2])
      waitForProgress()
    }
    reconnect.current = connect
    connect()
    return stop
  }, [attempt])

  const send = useCallback((request: Request) => {
    port.current?.postMessage(request)
  }, [])

  function cancel() {
    setPreparing(true)
    reconnect.current?.()
  }

  function restart() {
    setPreparing(false)
    setPercent(0)
    setFailure("")
    setStatus(loading)
    setAttempt(n => n + 1)
  }

  return { status, percent, preparing, failure, send, restart, cancel }
}
