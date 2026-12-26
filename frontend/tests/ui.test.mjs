// Copyright (C) 2016-2027 Sergree
// GPLv3, see LICENSE for more details.

import assert from "node:assert/strict"
import { test } from "node:test"

import { checkFiles, customized, defaults, fetchReport, requestDetails, startJob } from "../src/api.ts"
import { eqPlot, frequencyX } from "../src/eq.ts"
import { Deck, peaks } from "../src/preview.ts"
import { canReupload, draft, markExpired, remember, restore, retryExpired } from "../src/session.ts"
import { count, finished, issues, progress, selectionError, trackNotes } from "../src/status.ts"

test("one master per mix, regardless of the number of references", () => {
  assert.equal(count(1, "mix"), "1 mix")
  assert.equal(count(3, "mix"), "3 mixes")
  assert.equal(count(2, "reference"), "2 references")
  assert.equal(count(3, "master"), "3 masters")
})

test("a retry preserves both lists, the settings and the idempotency key", async t => {
  const calls = []
  t.mock.method(globalThis, "fetch", async (url, init) => {
    calls.push([url, init.headers, JSON.parse(init.body)])
    if (calls.length === 1) throw new TypeError("Lost response")
    return Response.json({ job_id: "one", state: "running" }, { status: 202 })
  })
  const request = {
    key: "key",
    settings: { eq_strength: 0.65, dither: false, float32: true },
    tracks: [
      { id: "m2", side: "mix" }, { id: "r1", side: "reference" },
      { id: "r2", side: "reference" }, { id: "m1", side: "mix" },
    ],
  }
  await assert.rejects(startJob(request), /Lost response/)
  assert.equal((await startJob(request)).job_id, "one")
  assert.deepEqual(calls[0], calls[1])
  const [url, headers, body] = calls[0]
  assert.equal(url, "/api/v1/jobs")
  assert.equal(headers["Idempotency-Key"], request.key)
  assert.equal(headers["X-Matchering"], "1")
  assert.deepEqual(body, { target_ids: ["m2", "m1"], reference_ids: ["r1", "r2"], settings: request.settings })
})

test("one profile replaces the list of references, even if it represents only one track", async t => {
  t.mock.method(globalThis, "fetch", async (_, init) => {
    assert.deepEqual(JSON.parse(init.body), {
      target_ids: ["mix"], profile_id: "profile", settings: { eq_strength: 1, dither: true, float32: false },
    })
    return Response.json({ job_id: "one" })
  })
  await startJob({
    key: "key", settings: defaults,
    tracks: [{ side: "reference", id: "profile", referenceCount: 1 }, { side: "mix", id: "mix" }],
  })
  assert.equal(customized(defaults), false)
  for (const change of [{ eq_strength: 0 }, { dither: false }, { float32: true }]) {
    assert.equal(customized({ ...defaults, ...change }), true)
  }
})

test("the tab restores a retry, an accepted job or the files kept for the next master", t => {
  const store = new Map()
  const previous = Object.getOwnPropertyDescriptor(globalThis, "sessionStorage")
  Object.defineProperty(globalThis, "sessionStorage", { configurable: true, value: {
    getItem: key => store.get(key),
    setItem: (key, value) => store.set(key, value),
    removeItem: key => store.delete(key),
  } })
  t.after(() => {
    if (previous) Object.defineProperty(globalThis, "sessionStorage", previous)
    else delete globalThis.sessionStorage
  })
  const mix = { side: "mix", id: "m", name: "Mix.wav" }
  const profile = { side: "reference", id: "p", name: "Album.mgprofile", referenceCount: 3 }
  const settings = { eq_strength: 0, dither: false, float32: true }
  const pending = { key: "key", tracks: [mix, profile], settings }
  remember(pending)
  assert.deepEqual(restore(), { retry: pending })
  const ticket = { ...pending, jobId: "done" }
  const tracks = ticket.tracks.map(t => ({ ...t, key: t.id, file: { private: true } }))
  for (const [keep, expected] of [["mix", [mix]], ["reference", [profile]], ["both", ticket.tracks]]) {
    remember(ticket)
    assert.deepEqual(restore(), { ticket })
    remember(draft(keep, tracks, settings))
    assert.deepEqual(restore(), { draft: { keep, tracks: expected, settings } })
  }
  remember(pending)
  remember(draft("none", tracks, settings))
  assert.deepEqual(restore(), {})
  remember(ticket)
  globalThis.sessionStorage.setItem = () => { throw new Error("Quota exceeded") }
  remember(pending)
  assert.deepEqual(restore(), {})
  assert.equal(draft("mix", [profile], settings), undefined)
  assert.equal(draft("mix", [mix, { side: "mix" }], settings), undefined)
})

test("one request checks the saved side without sending file names or starting a job", async t => {
  const signal = new AbortController().signal
  t.mock.method(globalThis, "fetch", async (url, init) => {
    assert.equal(url, "/api/v1/files/check")
    assert.equal(init.method, "POST")
    assert.equal(init.headers["X-Matchering"], "1")
    assert.equal(init.signal, signal)
    assert.deepEqual(JSON.parse(init.body), { file_ids: ["a", "b"] })
    return Response.json(["b"])
  })
  assert.deepEqual(await checkFiles(["a", "b"], signal), ["b"])
})

test("an expired upload never drops a reference or reuploads a valid file", () => {
  const saved = { key: "a", side: "reference", id: "a", name: "Orbit.wav" }
  const kept = { key: "b", side: "reference", id: "b", name: "Water.wav" }
  const added = { key: "c", side: "reference", id: "c", name: "Forest.wav", file: new File([], "Forest.wav") }
  const mix = { key: "m", side: "mix", id: "m", name: "Mix.wav", file: new File([], "Mix.wav") }
  const tracks = [saved, kept, added, mix]
  const checked = markExpired(tracks, ["b", "c", "m"])
  assert.ok(checked[0].error)
  assert.equal(checked.some(canReupload), false)
  assert.deepEqual(checked.slice(1), [kept, added, mix])

  const expired = markExpired(tracks, ["b", "c"])
  assert.deepEqual(expired.filter(canReupload).map(t => t.name), ["Mix.wav"])
  const next = retryExpired(expired)
  assert.deepEqual(next.slice(0, 3), checked.slice(0, 3))
  assert.equal(next[3].file, mix.file)
  assert.equal(next[3].id, undefined)
  assert.equal(next[3].error, undefined)
  assert.equal(next.some(canReupload), false)
  assert.equal(canReupload({ ...mix, id: undefined, error: "Upload failed." }), false)
})

test("reject a mixed drop before uploading, including while a profile is still uploading", () => {
  const profile = { name: "Saved.MGPROFILE" }
  const audio = { name: "Reference.wav" }
  assert.ok(selectionError("mix", [audio, profile], []))
  assert.ok(selectionError("reference", [profile, audio], []))
  assert.ok(selectionError("reference", [profile, profile], []))
  assert.ok(selectionError("reference", [profile], [audio]))
  assert.ok(selectionError("reference", [audio], [profile]))
  assert.equal(selectionError("reference", [audio], [audio]), "")
  assert.equal(selectionError("reference", [profile], []), "")
  assert.equal(selectionError("mix", [audio], [profile]), "")
})

test("Details uses the report link and requests measurements for just the selected mix", async t => {
  const signal = new AbortController().signal
  const calls = []
  t.mock.method(globalThis, "fetch", async (url, init) => {
    assert.equal(init.signal, signal)
    assert.equal(init.body, undefined)
    calls.push([url, init.method ?? "GET", init.headers?.["X-Matchering"]])
    return Response.json({})
  })
  await fetchReport("/reports/opaque", signal)
  await requestDetails("album", "mix 2", signal)
  assert.deepEqual(calls, [
    ["/reports/opaque", "GET", undefined],
    ["/api/v1/jobs/album/items/mix%202/details", "POST", "1"],
  ])
})

test("EQ uses a shared log axis, honours gaps and leaves muted channels out", () => {
  const eq = { frequencies_hz: [0, 20, 200, 2000, 20000, 22050], mid_db: [99, -3, null, 0, 3, 99], side_db: null }
  const { mid, side, limit } = eqPlot(eq)
  assert.equal(limit, 3)
  assert.equal(side, "")
  assert.equal(mid.split("M").length, 3)
  assert.equal(frequencyX(2000) - frequencyX(200), frequencyX(200) - frequencyX(20))
  const stereo = eqPlot({ ...eq, side_db: [0, 0, 0, -12, 0, 0] })
  assert.equal(stereo.limit, 12)
  assert.notEqual(stereo.mid, mid)
  assert.ok(!stereo.side.includes("NaN"))
})

test("progress counts the running mix even when the previous mix failed", () => {
  const job = { state: "running", items: [{state: "failed"}, {state: "running", stage: "matching_eq"}] }
  assert.equal(progress(job), "Mix 2 of 2 / Matching EQ")
  assert.equal(progress({ ...job, stage: "packaging" }), "Packing the ZIP")
  assert.equal(finished({ state: "cancelling" }), false)
  assert.equal(finished({ state: "partial" }), true)
})

test("track notes are optional and resampling alone is informational", () => {
  assert.equal(trackNotes(), undefined)
  assert.equal(trackNotes([]), undefined)
  assert.equal(trackNotes([3003]).info, true)
  const notes = trackNotes([3001, 3002, 3003, 3004, 3005])
  assert.equal(notes.info, false)
  for (const [i, topic] of [/clipping/i, /limit/i, /sample rate/i, /lossy/i, /stereo/i].entries()) {
    assert.match(notes.entries[i].title, topic)
  }
  assert.match(trackNotes([3099]).entries[0].title, /3099/)
})

test("the failing reference is identified for a pair and for an album", () => {
  const tracks = [
    { side: "mix", id: "m", name: "Mix.wav" },
    { side: "reference", id: "r", name: "Quiet.wav" },
  ]
  const error = { code: 4109, message: "Invalid reference" }
  const item = { target_id: "m", state: "failed", error }
  assert.equal(issues({ items: [item] }, tracks)[0].file, "Quiet.wav")
  const imported = [tracks[0], { ...tracks[1], referenceCount: 2 }]
  assert.equal(issues({ items: [{ ...item, error: { code: 4107 } }] }, imported)[0].file, "Mix.wav")
  const album = { items: [], error: { ...error, reference_id: "r" } }
  assert.equal(issues(album, [...tracks, { id: "r2" }])[0].file, "Quiet.wav")
  const duplicate = { ...item, error: { code: 4005, message: "Same audio" } }
  const [problem] = issues({ items: [duplicate] }, [...tracks, { ...tracks[1], id: "r2" }])
  assert.equal(problem.file, "Mix.wav")
  assert.equal(problem.code, 4005)
  assert.match(problem.message, /both reels.*matching reference/)
})

test("the waveform includes peaks from both channels and the final sample", () => {
  const channels = [[0, 0.75, 0, 0, 0], [0, 0, 0, 0, -1]]
  const bars = peaks({ numberOfChannels: 2, getChannelData: i => channels[i] }, 2)
  assert.deepEqual(bars, [0.75, 1])
})

test("A and B start together, switch without restarting and stop together", async t => {
  const starts = [], stops = [], gains = []
  class Context {
    currentTime = 0
    async resume() {}
    createBufferSource() {
      return {
        connect(out) { return out },
        start(at, offset) { starts.push([at, offset, this.loopEnd]) },
        stop(at) { stops.push(at) },
      }
    }
    createGain() {
      const gain = {
        setValueAtTime(value) { this.value = value },
        linearRampToValueAtTime(value) { this.value = value },
        cancelScheduledValues() {},
      }
      gains.push(gain)
      return { gain, connect() {} }
    }
  }
  globalThis.AudioContext = Context
  t.after(() => { delete globalThis.AudioContext })
  const player = new Deck([{ duration: 7 }, { duration: 7.1 }])
  await player.play()
  assert.equal(starts.length, 2)
  assert.deepEqual(starts[0], starts[1])
  assert.equal(starts[0][2], 7)
  assert.deepEqual(gains.map(g => g.value), [0, 1])
  player.select(0)
  assert.deepEqual(gains.map(g => g.value), [1, 0])
  assert.equal(starts.length, 2)
  player.pause()
  assert.equal(stops.length, 2)
  assert.equal(stops[0], stops[1])
  assert.deepEqual(gains.map(g => g.value), [0, 0])
  player.seek(3)
  await player.play()
  assert.equal(starts[2][1], 3)
  assert.deepEqual(starts[2], starts[3])
})
