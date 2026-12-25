// Copyright (C) 2016-2027 Sergree
// GPLv3, see LICENSE for more details.

import type { Input, Job, Side } from "./api.ts"

const stages: Record<string, string> = {
  loading: "Loading audio",
  matching_levels: "Matching levels",
  matching_eq: "Matching EQ",
  correcting_levels: "Adjusting levels",
  finalizing: "Applying the limiter",
  exporting: "Exporting WAV files",
  making_previews: "Creating previews",
}

export function count(n: number, noun: Side | "master" | "track") {
  return n + " " + noun + (n === 1 ? "" : noun === "mix" ? "es" : "s")
}

type NamedFile = { name: string }

export function isProfile(file: NamedFile) {
  return file.name.toLowerCase().endsWith(".mgprofile")
}

export function selectionError(side: Side, files: NamedFile[], keptReferences: NamedFile[]) {
  const profile = files.some(isProfile)
  if (side === "mix") {
    return profile ? "Drop the profile on the right and audio on the left." : ""
  }
  if (profile && files.length > 1) return "Choose one profile or a set of audio tracks on the right."
  if (keptReferences.some(isProfile)) return "Replace or remove the current profile first."
  if (profile && keptReferences.length) return "Remove the current references before adding a profile."
  return ""
}

export function finished(job: Job) {
  return ["done", "partial", "failed", "cancelled"].includes(job.state)
}

export function progress(job: Job) {
  if (job.state === "queued") return "Waiting in the queue"
  if (job.state === "cancelling") return "Stopping the current job"
  if (job.stage === "packaging") return "Packing the ZIP"
  if (job.stage === "analyzing") {
    return job.reference_index
      ? "Analyzing reference " + job.reference_index + " of " + job.reference_count
      : "Preparing references"
  }
  const i = job.items.findIndex(item => item.state === "running")
  const step = stages[job.items[i]?.stage ?? ""] ?? "Mastering"
  return job.items.length > 1 && i >= 0 ? "Mix " + (i + 1) + " of " + job.items.length + " / " + step : step
}

export function masteringError(code: number | undefined, message: string) {
  return code === 4005 ? "This track is on both reels. Choose a different mix or remove the matching reference." : message
}

export function issues(job: Job, tracks: Input[]) {
  const name = (id?: string) => tracks.find(t => t.id === id)?.name
  const errors = []
  if (job.error) errors.push({ file: name(job.error.reference_id), ...job.error })
  for (const item of job.items) {
    if (!item.error) continue
    // A single pair takes the direct path, so even reference errors belong to its only item
    const reference = tracks.length === 2 && tracks.every(t => t.referenceCount === undefined) &&
      Math.floor((item.error.code ?? 0) / 100) === 41
    const file = reference ? tracks.find(t => t.side === "reference")?.name : name(item.target_id)
    errors.push({ file, ...item.error, message: masteringError(item.error.code, item.error.message) })
  }
  return errors
}

const notes: Record<number, { title: string; text: string }> = {
  3001: {
    title: "Possible clipping",
    text: "Some peaks in your mix may be clipped. If you hear distortion, try a version with more headroom.",
  },
  3002: {
    title: "Possible limiting",
    text: "Your mix may already have a limiter on it. If you can, try exporting it without the limiter.",
  },
  3003: {
    title: "Sample rate changed",
    text: "Matchering resampled your mix for processing. No action needed.",
  },
  3004: {
    title: "Possible lossy compression",
    text: "If you have the original lossless mix, try using that WAV or FLAC instead.",
  },
  3005: {
    title: "Wider stereo image",
    text: "Widening can bring out background noise. If you hear it, try lowering EQ strength.",
  },
}

export function trackNotes(codes: number[] = []) {
  if (!codes.length) return
  return {
    info: codes.every(code => code === 3003),
    entries: codes.map(code => notes[code] ?? { title: "Matchering warning " + code, text: "" }),
  }
}

export function clock(seconds: number) {
  return Math.floor(seconds / 60) + ":" + String(Math.floor(seconds % 60)).padStart(2, "0")
}
