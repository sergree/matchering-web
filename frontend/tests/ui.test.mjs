// Copyright (C) 2016-2027 Sergree
// GPLv3, see LICENSE for more details.

import assert from "node:assert/strict"
import { test } from "node:test"

import { startJob } from "../src/api.ts"
import { Deck, peaks } from "../src/preview.ts"
import { count, finished, issues, progress } from "../src/status.ts"

test("one master per mix, regardless of the number of references", () => {
  assert.equal(count(1, "mix"), "1 mix")
  assert.equal(count(3, "mix"), "3 mixes")
  assert.equal(count(2, "reference"), "2 references")
  assert.equal(count(3, "master"), "3 masters")
})

test("a retry preserves both lists and the idempotency key", async t => {
  const calls = []
  t.mock.method(globalThis, "fetch", async (url, init) => {
    calls.push([url, init.headers, JSON.parse(init.body)])
    if (calls.length === 1) throw new TypeError("Lost response")
    return Response.json({ job_id: "one", state: "running" }, { status: 202 })
  })
  const request = {
    key: "key",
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
  assert.deepEqual(body, { target_ids: ["m2", "m1"], reference_ids: ["r1", "r2"] })
})

test("progress counts the running mix even when the previous mix failed", () => {
  const job = { state: "running", items: [{state: "failed"}, {state: "running", stage: "matching_eq"}] }
  assert.equal(progress(job), "Mix 2 of 2 / Matching EQ")
  assert.equal(progress({ ...job, stage: "packaging" }), "Packing the ZIP")
  assert.equal(finished({ state: "cancelling" }), false)
  assert.equal(finished({ state: "partial" }), true)
})

test("the failing reference is identified for a pair and for an album", () => {
  const tracks = [
    { side: "mix", id: "m", name: "Mix.wav" },
    { side: "reference", id: "r", name: "Quiet.wav" },
  ]
  const error = { code: 4109, message: "Invalid reference" }
  const item = { target_id: "m", state: "failed", error }
  assert.equal(issues({ items: [item] }, tracks)[0].file, "Quiet.wav")
  const album = { items: [], error: { ...error, reference_id: "r" } }
  assert.equal(issues(album, [...tracks, { id: "r2" }])[0].file, "Quiet.wav")
  assert.equal(issues({ items: [{...item, error: { code: 4005 }}] }, tracks)[0].file, "Mix.wav")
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
