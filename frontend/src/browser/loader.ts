// Copyright (C) 2016-2027 Sergree
// GPLv3, see LICENSE for more details.

import core from "../../build/core.zip?url"
import versions from "../../build/versions.json?raw"
import Processor from "./worker.ts?worker&inline"
import { download } from "./download"
import type { Bundle } from "./download"

const info = JSON.parse(versions)
let bundle: Bundle
let processor: Worker | undefined

function fail(message: string) {
  self.postMessage({ type: "failed", message })
}

// Only the immutable engine files live here. Each processor talks directly to the UI on its own
// port. Replacing it interrupts synchronous Python without downloading anything again.
async function connect(port: MessagePort) {
  processor?.terminate()
  if (!bundle) {
    try {
      bundle = await download(core, [info.size, info.integrity], percent => {
        self.postMessage({ type: "download", percent })
      })
      self.postMessage({ type: "starting" })
    } catch (error) {
      fail(error instanceof Error ? error.message : "Couldn’t load the audio engine.")
      return
    }
  }
  try {
    const worker = new Processor()
    processor = worker
    worker.onerror = () => {
      if (worker === processor) fail("The audio engine stopped. Try again or run locally.")
    }
    worker.postMessage({ port, bundle }, [port])
  } catch {
    fail("Couldn’t start a worker in this browser.")
  }
}

self.onmessage = ({ data }: MessageEvent<MessagePort>) => { void connect(data) }
