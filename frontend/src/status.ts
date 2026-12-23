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

export function issues(job: Job, tracks: Input[]) {
  const name = (id?: string) => tracks.find(t => t.id === id)?.name
  const errors = []
  if (job.error) errors.push({ file: name(job.error.reference_id), ...job.error })
  for (const item of job.items) {
    if (!item.error) continue
    // A single pair takes the direct path, so even reference errors belong to its only item
    const reference = tracks.length === 2 && Math.floor((item.error.code ?? 0) / 100) === 41
    const file = reference ? tracks.find(t => t.side === "reference")?.name : name(item.target_id)
    errors.push({ file, ...item.error })
  }
  return errors
}

export function clock(seconds: number) {
  return Math.floor(seconds / 60) + ":" + String(Math.floor(seconds % 60)).padStart(2, "0")
}
