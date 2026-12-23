// Copyright (C) 2016-2027 Sergree
// GPLv3, see LICENSE for more details.

export type Side = "mix" | "reference"

export interface Input {
  side: Side
  name: string
  id: string
}

export interface Selection {
  key: string
  tracks: Input[]
}

export interface Ticket extends Selection {
  jobId: string
}

export type Versions = { core: string; web: string; max_files: number }
type Problem = { code?: number; message: string; reference_id?: string }

export interface Item {
  target_id: string
  state: "queued" | "running" | "done" | "failed" | "cancelled"
  stage?: string
  error?: Problem
  wav16?: string
  wav24?: string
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

async function request<T>(path: string, init: RequestInit = {}): Promise<T> {
  const response = await fetch("/api/v1/" + path, { cache: "no-store", ...init })
  if (!response.ok) {
    const error = await response.json().catch(() => null)
    let message = error?.message ?? "The server could not complete the request."
    if (response.status === 413 && !error?.message) message = "This file is too large."
    if (error?.code === "not_audio") message = "Can't read this file. Try a WAV or FLAC file."
    if (response.status === 403) {
      session = undefined
      message = "Your session has expired. Add your files again."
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

export async function upload(file: File, signal: AbortSignal) {
  try {
    await (session ??= openSession())
    const body = new FormData()
    body.set("file", file)
    return await request<{ file_id: string }>("files", { ...post, signal, body })
  } catch (error) {
    if (!signal.aborted) session = undefined
    throw error
  }
}

export function startJob(selection: Selection) {
  const ids = (side: Side) => selection.tracks.filter(t => t.side === side).map(t => t.id)
  return request<{ job_id: string }>("jobs", {
    ...post,
    headers: { ...post.headers, "Idempotency-Key": selection.key, "Content-Type": "application/json" },
    body: JSON.stringify({ target_ids: ids("mix"), reference_ids: ids("reference") }),
    signal: AbortSignal.timeout(20000),
  })
}

export function getJob(id: string, signal: AbortSignal) {
  return request<Job>("jobs/" + encodeURIComponent(id), { signal })
}

export function cancelJob(id: string) {
  return request<Job>("jobs/" + encodeURIComponent(id) + "/cancel", { ...post, signal: AbortSignal.timeout(15000) })
}
