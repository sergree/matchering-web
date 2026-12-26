// Copyright (C) 2016-2027 Sergree
// GPLv3, see LICENSE for more details.

export type Side = "mix" | "reference"

export interface Input {
  side: Side
  name: string
  id: string
  referenceCount?: number
}

export type Settings = { eq_strength: number; dither: boolean; float32: boolean }
export const defaults: Settings = { eq_strength: 1, dither: true, float32: false }

export function customized(settings: Settings) {
  return settings.eq_strength !== defaults.eq_strength || settings.dither !== defaults.dither ||
    settings.float32 !== defaults.float32
}

// A browser connecting over plain HTTP on a LAN may not have randomUUID
export function newKey() {
  const bytes = crypto.getRandomValues(new Uint8Array(16))
  return Array.from(bytes, byte => byte.toString(16).padStart(2, "0")).join("")
}

export interface Selection {
  key: string
  tracks: Input[]
  settings: Settings
}

export interface Ticket extends Selection {
  jobId: string
}

export type Versions = {
  core: string
  web: string
  max_files: number
  installation: "python" | "docker" | null
}
type Problem = { code?: number; message: string; reference_id?: string }

type Levels = { integrated_lufs: number | null; true_peak_db: number | null }
type Measurement = {
  state: "queued" | "running" | "done" | "failed"
  before?: Levels
  after?: Levels
  error?: string
}

export type Curve = (number | null)[] | null
export type Report = {
  eq: { frequencies_hz: number[]; mid_db: Curve; side_db: Curve; bypassed: boolean }
  limiter: { reduction_db: number | null } | null
}

export interface Item {
  target_id: string
  state: "queued" | "running" | "done" | "failed" | "cancelled"
  stage?: string
  error?: Problem
  warnings?: number[]
  wav16?: string
  wav24?: string
  wav32?: string
  report?: string
  details?: Measurement
  preview_target?: string
  preview_result?: string
}

export interface Job {
  state: Item["state"] | "cancelling" | "partial"
  stage?: "analyzing" | "mastering" | "packaging"
  reference_index?: number
  reference_count?: number
  reference_id?: string
  items: Item[]
  settings: Settings
  profile?: string
  error?: Problem
  expires_at?: string
  zip?: string
}

export class ApiError extends Error {
  readonly status: number

  constructor(status: number, message: string) {
    super(message)
    this.status = status
  }
}

export class SessionExpired extends ApiError {}

async function request<T>(path: string, init: RequestInit = {}): Promise<T> {
  const current = session
  const response = await fetch("/api/v1/" + path, { cache: "no-store", ...init })
  if (!response.ok) {
    const error = await response.json().catch(() => null)
    let message = error?.message ?? "The server could not complete the request."
    if (response.status === 413 && !error?.message) message = "This file is too large."
    if (error?.code === "4107") message = "Can't read this profile. Choose another or recreate it from the audio."
    if (error?.code === "4108") message = "Different sample rate or FFT size. Try the original reference tracks."
    if (error?.code === "not_audio") message = "Can't read this file. Try a WAV or FLAC file."
    if (response.status === 403 && error?.code === "session_required") {
      if (session === current) session = undefined
      throw new SessionExpired(403, "Your session has expired. Add your files again.")
    }
    throw new ApiError(response.status, message)
  }
  return response.json()
}

const post = { method: "POST", headers: { "X-Matchering": "1" } }
let session: Promise<unknown> | undefined

function openSession() {
  const open = () => request("session", { ...post, signal: AbortSignal.timeout(15000) })
  // Two new tabs must agree on the same cookie before either uploads a file
  return navigator.locks ? navigator.locks.request("matchering-session", open) : open()
}

async function ensureSession() {
  const opening = session ??= openSession()
  try {
    await opening
  } catch (error) {
    // The session belongs to every waiting upload, even if the first one was cancelled
    if (session === opening) session = undefined
    throw error
  }
}

export async function upload(file: File, signal: AbortSignal) {
  async function send() {
    signal.throwIfAborted()
    await ensureSession()
    signal.throwIfAborted()
    const body = new FormData()
    body.set("file", file)
    return request<{ file_id: string; reference_count?: number }>("files", { ...post, signal, body })
  }
  try {
    return await send()
  } catch (error) {
    if (!(error instanceof SessionExpired)) throw error
    return send()
  }
}

export function checkFiles(ids: string[], signal: AbortSignal) {
  return request<string[]>("files/check", {
    ...post,
    headers: { ...post.headers, "Content-Type": "application/json" },
    body: JSON.stringify({ file_ids: ids }),
    signal,
  })
}

export function startJob(selection: Selection) {
  const ids = (side: Side) => selection.tracks.filter(t => t.side === side).map(t => t.id)
  const profile = selection.tracks.find(t => t.referenceCount !== undefined)
  const sources = profile ? { profile_id: profile.id } : { reference_ids: ids("reference") }
  return request<{ job_id: string }>("jobs", {
    ...post,
    headers: { ...post.headers, "Idempotency-Key": selection.key, "Content-Type": "application/json" },
    body: JSON.stringify({ target_ids: ids("mix"), ...sources, settings: selection.settings }),
    signal: AbortSignal.timeout(20000),
  })
}

export function getJob(id: string, signal: AbortSignal) {
  return request<Job>("jobs/" + encodeURIComponent(id), { signal })
}

export function requestDetails(id: string, target: string, signal: AbortSignal) {
  const path = "jobs/" + encodeURIComponent(id) + "/items/" + encodeURIComponent(target) + "/details"
  return request<Job>(path, { ...post, signal })
}

export async function fetchReport(url: string, signal: AbortSignal): Promise<Report> {
  const response = await fetch(url, { signal, cache: "no-store" })
  if (!response.ok) throw new Error("Report unavailable")
  return response.json()
}

export function cancelJob(id: string) {
  return request<Job>("jobs/" + encodeURIComponent(id) + "/cancel", { ...post, signal: AbortSignal.timeout(15000) })
}
