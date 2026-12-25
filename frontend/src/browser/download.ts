// Copyright (C) 2016-2027 Sergree
// GPLv3, see LICENSE for more details.

// The Pyodide release and the five wheels reachable from its lock. Keep these in sync with Core CI.
export const base = "https://cdn.jsdelivr.net/pyodide/v314.0.8/full/"
type Pin = [size: number, integrity: string]
export const pins: Record<string, Pin> = {
  "pyodide.js": [18726, "sha256-1OHg8GwpFi6t8MPzI8dGiEJCslfR+qlHYEQqSskp6aE="],
  "pyodide.asm.mjs": [1250259, "sha256-IlFLi+aYDiigLIsdY4fOjf5mb8Tt+NVHz/Xc4p/02XI="],
  "pyodide.asm.wasm": [9597892, "sha256-4U1JzsqbSg4nTqkY86iY3i04gLblVzps/hoiZ+zHAyk="],
  "pyodide-lock.json": [119077, "sha256-XcL8EZEIvBSMdFfchudnW1yH4cr9QgucNMHq73s2wBA="],
  "python_stdlib.zip": [2545550, "sha256-K9M5ShRb+75bvJ2darkTaru5hsb+9sFCs6KWIieqXCg="],
  "numpy-2.4.6-cp314-cp314-pyemscripten_2026_0_wasm32.whl": [2960568, "sha256-opLB9dfYoiCM1elPxGdgTBMcq80vwU/tbu/eEh5/q98="],
  "scipy-1.18.0-cp314-cp314-pyemscripten_2026_0_wasm32.whl": [14029750, "sha256-F+4ympV4Y1FtG7amqqDGBXb6wCfpzT1D3if1i1tZm1A="],
  "soundfile-0.12.1-cp314-cp314-pyemscripten_2026_0_wasm32.whl": [708334, "sha256-WhlCYgRQr17es7SyheDpkQS/vieRKip1wmDRbU69p2U="],
  "cffi-2.0.0-cp314-cp314-pyemscripten_2026_0_wasm32.whl": [148947, "sha256-muGmEJYyHO9ySOAik/QtAA+oe3Oj55VwWiREKQWQRZ0="],
  "pycparser-3.0-py3-none-any.whl": [48172, "sha256-C0y8EsQuJd9VNDNC+w2kWxiRgeTzYGAvlyHbIBb8Oks="],
}

export type Bundle = Map<string, Blob>

// Content-Length may be missing or reflect HTTP compression. Count decoded bytes against the pins.
export async function readVerified(response: Response, [size, integrity]: Pin, received: (bytes: number) => void) {
  if (!response.ok || !response.body) throw new Error("Missing resource")
  const reader = response.body.getReader()
  const bytes = new Uint8Array(size)
  let offset = 0
  while (true) {
    const { value, done } = await reader.read()
    if (done) break
    if (value.length > size - offset) {
      await reader.cancel()
      throw new Error("Oversized resource")
    }
    bytes.set(value, offset)
    offset += value.length
    received(value.length)
  }
  if (offset !== size) throw new Error("Incomplete resource")
  const digest = new Uint8Array(await crypto.subtle.digest("SHA-256", bytes))
  if ("sha256-" + btoa(String.fromCharCode(...digest)) !== integrity) throw new Error("Invalid digest")
  return new Blob([bytes])
}

export async function download(archive: string, core: Pin, report: (percent: number) => void): Promise<Bundle> {
  const assets = { ...pins, core }
  const total = Object.values(assets).reduce((sum, [size]) => sum + size, 0)
  let loaded = 0
  let percent = 0
  function received(bytes: number) {
    loaded += bytes
    const next = Math.floor(100 * loaded / total)
    if (next !== percent) {
      percent = next
      report(next)
    }
  }
  async function load(name: string, pin: Pin): Promise<[string, Blob]> {
    try {
      const response = await fetch(name === "core" ? archive : base + name, {
        credentials: "omit", redirect: "error", referrerPolicy: "no-referrer",
      })
      return [name, await readVerified(response, pin, received)]
    } catch {
      const names: Record<string, string> = {
        core: "Matchering", pyodide: "Pyodide", python_stdlib: "the Python standard library",
        scipy: "SciPy", numpy: "NumPy", soundfile: "SoundFile", cffi: "CFFI", pycparser: "pycparser",
      }
      const component = names[name.split(/[.-]/)[0]] ?? "a Python dependency"
      const host = name === "core" ? "this site" : "jsDelivr"
      throw new Error(`Couldn't download or verify ${component} from ${host}. Check your connection or run locally.`)
    }
  }
  return new Map(await Promise.all(Object.entries(assets).map(([name, pin]) => load(name, pin))))
}
