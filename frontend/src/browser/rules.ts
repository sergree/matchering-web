// Copyright (C) 2016-2027 Sergree
// GPLv3, see LICENSE for more details.

import type { Input, Item, Settings, Side } from "../api.ts"
import { isProfile, selectionError } from "../status.ts"

export type Source = Input & { file: File }

export const formats = ".wav,.mp3,.flac"
export const limits = { mix: 1, reference: 3 }
export const selectionHint = `Choose one mix and up to ${limits.reference} references.`

export function validSettings(settings: Settings) {
  return settings != null && Object.keys(settings).length === 3 &&
    Number.isFinite(settings.eq_strength) && settings.eq_strength >= 0 && settings.eq_strength <= 1 &&
    typeof settings.dither === "boolean" && typeof settings.float32 === "boolean"
}

// Fill the free slots in picker order when the selection exceeds the reel limit
export function fitSelection(tracks: Input[], side: Side, files: File[], replace?: string) {
  const used = tracks.filter(t => t.id !== replace && t.side === side).length
  const room = limits[side] - used
  // Leave incompatible profiles and additions to a full reel intact for selectionProblem
  if (room <= 0 || files.some(isProfile)) return files
  return files.slice(0, room)
}

export function selectionProblem(tracks: Input[], side: Side, files: File[], replace?: string) {
  const kept = tracks.filter(t => t.id !== replace)
  const conflict = selectionError(side, files, kept.filter(t => t.side === "reference"))
  if (conflict) return conflict
  if (kept.filter(t => t.side === side).length + files.length > limits[side]) {
    return { local: side === "mix" ? "Run locally for multiple mixes." : `Run locally for more than ${limits.reference} references.` }
  }
  for (const file of files) {
    if (!file.size) return "This file is empty."
    const profile = isProfile(file)
    if (!profile && !formats.split(",").some(ext => file.name.toLowerCase().endsWith(ext))) {
      return "Choose a WAV, FLAC or MP3."
    }
    if (file.size > (profile ? 5 : 256) * 1024 ** 2) {
      if (profile) return "Choose a profile up to 5 MiB."
      return {
        local: "This file exceeds 256 MiB. For mono or stereo tracks up to 15 minutes, raise",
        setting: "MGW_MAX_UPLOAD_MB",
      }
    }
  }
}

export function validSources(files: Source[], inspect: boolean) {
  if (!Array.isArray(files) || !files.length || files.length > limits.mix + limits.reference) return false
  if (files.some(t => !(t?.file instanceof File) || t.name !== t.file.name)) return false
  const mixes = files.filter(t => t.side === "mix").map(t => t.file)
  const refs = files.filter(t => t.side === "reference").map(t => t.file)
  return mixes.length + refs.length === files.length &&
    (inspect ? !mixes.length || !refs.length : !!mixes.length && !!refs.length) &&
    !selectionProblem([], "mix", mixes) && !selectionProblem([], "reference", refs)
}

// Checking a reference for duplicates reads both files. Code 4005 identifies the matching reference.
export function errorSource(files: Source[], current?: Source, code?: number) {
  if (code === undefined || code === 4005) return current
  if (code >= 4000 && code < 4100) return files.find(t => t.side === "mix")
  if (code >= 4100 && code < 4200 && !current) {
    const refs = files.filter(t => t.side === "reference")
    return refs.length === 1 ? refs[0] : undefined
  }
  return current
}

type Measurement = NonNullable<Item["details"]>

export function measurementResult(levels: Omit<Measurement, "state">, profileFailed: boolean): Measurement {
  const error = [profileFailed && "The reference profile could not be saved.", levels.error].filter(Boolean).join(" ")
  return error ? { ...levels, state: "failed", error } : { ...levels, state: "done" }
}

export function filename(name: string) {
  const chars = Array.from(name.replace(/\.[^.]*$/, "").replace(/[\\/:*?"<>|\p{C}]/gu, "")).slice(0, 80)
  const encoder = new TextEncoder()
  while (encoder.encode(chars.join("")).length > 212) chars.pop()
  return chars.join("").replace(/^[ .]+|[ .]+$/g, "") || "track"
}

export type Request =
  | { type: "inspect"; files: Source[] }
  | { type: "master"; files: Source[]; settings: Settings }
  | { type: "measure" }
  | { type: "clear" }

type Audio = Record<"wav16" | "wav24" | "preview_target" | "preview_result", ArrayBuffer> & { wav32?: ArrayBuffer }

export const startupSteps = ["runtime", "packages", "core"] as const
export type StartupStep = typeof startupSteps[number]
export type Startup =
  | { type: "download"; percent: number }
  | { type: "starting"; step: StartupStep }
  | { type: "ready" }

export function startupProgress(current: Startup, update: Startup): Startup {
  // After a cancellation the replacement worker starts behind the editor.
  if (current.type === "ready") return current
  if (update.type === "download" && update.percent === 100) return { type: "starting", step: "runtime" }
  return update
}

export type Reply =
  | Startup
  | { type: "failed"; message: string }
  | { type: "invalid"; id?: string; local?: boolean; message: string }
  | { type: "checked"; count?: number }
  | { type: "reference"; index: number }
  | { type: "progress"; stage: string }
  | { type: "finished"; audio: Audio; report: string; warnings: number[] }
  | { type: "profile"; profile: ArrayBuffer; tag: string }
  | { type: "measured"; levels: Item["details"] }
