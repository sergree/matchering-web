// Copyright (C) 2016-2027 Sergree
// GPLv3, see LICENSE for more details.

import code from "./mastering.py?raw"
import { base } from "./download"
import type { Bundle } from "./download"
import type { StartupStep } from "./rules"

export interface Python {
  loadPackage: (names: string[]) => Promise<void>
  unpackArchive: (data: ArrayBuffer, format: string) => void
  globals: { set: (key: string, value: unknown) => void }
  runPython: (source: string) => string
  FS: {
    filesystems: { WORKERFS: unknown }
    mount: (fs: unknown, options: { blobs: { name: string; data: Blob }[] }, path: string) => void
    unmount: (path: string) => void
    writeFile: (name: string, data: Uint8Array, options: { canOwn: boolean }) => void
    readFile: (name: string) => Uint8Array<ArrayBuffer>
    unlink: (name: string) => void
  }
}

// Nothing in the runtime is imported until the entire bundle passes verification
async function verifiedModule(bytes: Blob) {
  const url = URL.createObjectURL(new Blob([bytes], { type: "text/javascript" }))
  try {
    return await import(/* @vite-ignore */ url)
  } finally {
    URL.revokeObjectURL(url)
  }
}

export async function initialize(bundle: Bundle, starting: (step: StartupStep) => void): Promise<Python> {
  // Pyodide requests its own packages by URL. Serve only the already verified bytes.
  globalThis.fetch = async input => {
    const url = input instanceof Request ? input.url : String(input)
    const blob = url.startsWith(base) && bundle.get(url.slice(base.length))
    if (!blob) throw new Error("Unexpected engine resource")
    const mime = url.endsWith(".wasm") ? "application/wasm" : "application/octet-stream"
    return new Response(blob, { headers: { "Content-Type": mime } })
  }
  const [, module] = await Promise.all([
    verifiedModule(bundle.get("pyodide.js")!), verifiedModule(bundle.get("pyodide.asm.mjs")!),
  ])
  const { loadPyodide } = globalThis as typeof globalThis & {
    loadPyodide: (options: { indexURL: string; createPyodideModule: unknown }) => Promise<Python>
  }
  const py = await loadPyodide({ indexURL: base, createPyodideModule: module.default })
  starting("packages")
  await py.loadPackage(["numpy", "scipy", "soundfile"])
  starting("core")
  py.unpackArchive(await bundle.get("core")!.arrayBuffer(), "zip")
  bundle.clear()
  py.runPython(code + "\nsession = Session()")
  return py
}
