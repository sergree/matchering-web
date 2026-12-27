// Copyright (C) 2016-2027 Sergree
// GPLv3, see LICENSE for more details.

import type { Bundle } from "./download"
import { initialize } from "./runtime"
import type { Python } from "./runtime"
import { isProfile, masteringError } from "../status"
import { errorSource, measurementResult, selectionHint, validSettings, validSources } from "./rules"
import type { Source, Reply, Request } from "./rules"

let port: MessagePort
const send = (reply: Reply, transfer: ArrayBuffer[] = []) => port.postMessage(reply, transfer)
let py: Python

function call(expression: string) {
  // Expressions are constants. All settings cross the boundary as data via py.globals.
  const result = JSON.parse(py.runPython("call(lambda: " + expression + ")"))
  if (result.error) {
    const message = masteringError(result.code, result.error)
    throw new InvalidInput(message + (result.code ? " (" + result.code + ")" : ""), result.local, result.code)
  }
  return result
}

class InvalidInput extends Error {
  readonly local: boolean
  readonly code?: number

  constructor(message: string, local = false, code?: number) {
    super(message)
    this.local = local
    this.code = code
  }
}

function inspect(file: File) {
  // Let SoundFile seek on the original File. Only copy a full track when Master is pressed.
  const fs = py.FS
  fs.mount(fs.filesystems.WORKERFS, { blobs: [{ name: "check", data: file }] }, "audio")
  try {
    return call(isProfile(file) ? "inspect_file(True)" : "inspect_file(False)").count
  } finally {
    fs.unmount("audio")
  }
}

async function stage(path: string, file: File) {
  const data = new Uint8Array(await file.arrayBuffer())
  py.FS.writeFile("audio/" + path, data, { canOwn: true })
}

function extract(name: string, keep = false) {
  const path = "audio/" + name
  const buffer = py.FS.readFile(path).buffer
  if (!keep) py.FS.unlink(path)
  return buffer
}

async function processFiles(request: Extract<Request, { files: Source[] }>) {
  let current: Source | undefined
  try {
    const { files } = request
    if (!validSources(files, request.type === "inspect")) {
      throw new InvalidInput(selectionHint)
    }
    if (request.type === "inspect") {
      let count: number | undefined
      for (current of files) count = inspect(current.file)
      send({ type: "checked", count })
      return
    }

    if (!validSettings(request.settings)) throw new InvalidInput("Invalid mastering settings.")
    const references = files.filter(t => t.side === "reference")
    current = files.find(t => t.side === "mix")!
    await stage("mix", current.file)
    call("check_audio(MIX)")
    for (const [index, ref] of references.entries()) {
      current = ref
      if (references.length > 1) send({ type: "reference", index })
      await stage(isProfile(ref.file) ? "reference.mgprofile" : "ref", ref.file)
      if (references.length > 1) call("session.append()")
    }
    current = undefined
    py.globals.set("options", JSON.stringify(request.settings))
    const { warnings, report } = call("session.master(options, progress)")
    const audio = {
      wav16: extract("wav16.wav"),
      wav24: extract("wav24.wav", true),
      ...(request.settings.float32 && { wav32: extract("wav32.wav") }),
      preview_target: extract("preview_target.wav"),
      preview_result: extract("preview_result.wav"),
    }
    send({ type: "finished", audio, report: JSON.stringify(report), warnings }, Object.values(audio))
  } catch (error) {
    py.runPython("session.clear()")
    if (!(error instanceof InvalidInput || error instanceof DOMException)) throw error
    const problem = error instanceof InvalidInput ? error : new InvalidInput("Could not read the file. Choose it again.")
    const source = errorSource(request.files, current, problem.code)
    send({ type: "invalid", id: source?.id, local: problem.local, message: problem.message })
  }
}

async function measure() {
  let profileFailed = false
  try {
    if (call("session.prepare_profile()").available) {
      const profile = extract("reference.mgprofile")
      const digest = await crypto.subtle.digest("SHA-256", profile)
      const tag = Array.from(new Uint8Array(digest, 0, 3), n => n.toString(16).padStart(2, "0")).join("")
      send({ type: "profile", profile, tag }, [profile])
    }
  } catch {
    profileFailed = true
  }
  let levels
  try {
    levels = call("session.details()").levels
  } catch {
    levels = { error: "Could not measure this track." }
  } finally {
    py.runPython("session.clear()")
  }
  send({ type: "measured", levels: measurementResult(levels, profileFailed) })
}

self.onmessage = async ({ data }: MessageEvent<{ port: MessagePort; bundle: Bundle }>) => {
  port = data.port
  try {
    py = await initialize(data.bundle, step => send({ type: "starting", step }))
    py.globals.set("progress", (stage: string) => send({ type: "progress", stage }))
  } catch {
    send({ type: "failed", message: "Couldn’t start the audio engine." })
    return
  }
  // Serialize all access to MEMFS, including reset during a measurement
  let pending = Promise.resolve()
  port.onmessage = ({ data }: MessageEvent<Request>) => {
    pending = pending.then(async () => {
      if (data.type === "measure") await measure()
      else if (data.type === "clear") py.runPython("session.clear()")
      else if (data.type === "inspect" || data.type === "master") await processFiles(data)
      else send({ type: "invalid", message: "Unsupported command." })
    }).catch(() => send({ type: "failed", message: "The audio engine stopped. Try a shorter track or run locally." }))
  }
  send({ type: "ready" })
}
