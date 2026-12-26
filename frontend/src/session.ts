// Copyright (C) 2016-2027 Sergree
// GPLv3, see LICENSE for more details.

import type { Input, Selection, Settings, Side, Ticket } from "./api"
import type { Track } from "./Cassette"

export type Keep = Side | "both" | "none" | "expired"
type Draft = { keep: Side | "both"; tracks: Input[]; settings: Settings }
const key = "matchering.job.v1"

export function inputs(tracks: Track[]): Input[] {
  return tracks.map(({ side, name, id, referenceCount }) => ({ side, name, id: id!, referenceCount }))
}

export function markExpired(tracks: Track[], available: string[]): Track[] {
  const valid = new Set(available)
  return tracks.map(t => t.id && !valid.has(t.id) ? { ...t, error: "File expired." } : t)
}

export function canReupload(track: Track) {
  // An expired upload still has an ID. Only the original tab may still have the file.
  return !!(track.id && track.error && track.file)
}

export function retryExpired(tracks: Track[]): Track[] {
  return tracks.map(t => canReupload(t) ? { key: t.key, side: t.side, name: t.name, file: t.file } : t)
}

export function draft(keep: Keep, tracks: Track[], settings: Settings): Draft | undefined {
  if (keep === "none" || keep === "expired") return
  const kept = tracks.filter(t => keep === "both" || t.side === keep)
  // Never restore just part of a reference blend while a replacement is uploading
  if (!kept.length || kept.some(t => !t.id)) return
  return { keep, tracks: inputs(kept), settings }
}

export function restore(): { ticket?: Ticket; retry?: Selection; draft?: Draft } {
  try {
    const saved = JSON.parse(sessionStorage.getItem(key) ?? "null")
    if (!Array.isArray(saved?.tracks) || !saved.settings || !saved.tracks.length) return {}
    if (!saved.tracks.every((t: Input) => typeof t?.id === "string" && typeof t.name === "string" &&
      (t.side === "mix" || t.side === "reference"))) return {}
    if (typeof saved.jobId === "string") return { ticket: saved }
    if (typeof saved.key === "string" && saved.key &&
      saved.tracks.some((t: Input) => t.side === "mix") && saved.tracks.some((t: Input) => t.side === "reference")) {
      return { retry: saved }
    }
    if (["mix", "reference", "both"].includes(saved.keep)) return { draft: saved }
  } catch {
    // Start fresh when the browser blocks storage
  }
  return {}
}

export function remember(value?: Selection | Ticket | Draft) {
  try {
    // Clear the old job first in case the new one exceeds the storage quota
    sessionStorage.removeItem(key)
    if (value) sessionStorage.setItem(key, JSON.stringify(value))
  } catch {
    // The current screen still works without storage
  }
}
