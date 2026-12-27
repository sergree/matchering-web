// Copyright (C) 2016-2027 Sergree
// GPLv3, see LICENSE for more details.

import assert from "node:assert/strict"
import { test } from "node:test"

import { base, download, readVerified } from "../src/browser/download.ts"
import { defaults } from "../src/api.ts"
import {
  errorSource, filename, fitSelection, measurementResult, selectionProblem, startupProgress, startupSteps, validSettings, validSources,
} from "../src/browser/rules.ts"

test("engine progress counts streamed bytes and rejects damaged or substituted files", async () => {
  const pin = [3, "sha256-ungWv48Bz+pBQUDeXa4iI7ADYaOWF3qctBD/YfIAFa0="]
  const stream = new ReadableStream({
    start(controller) {
      controller.enqueue(new TextEncoder().encode("ab"))
      controller.enqueue(new TextEncoder().encode("c"))
      controller.close()
    },
  })
  const sizes = []
  const result = await readVerified(new Response(stream), pin, n => sizes.push(n))
  assert.deepEqual(sizes, [2, 1])
  assert.equal(await result.text(), "abc")
  for (const data of ["", "ab", "abd", "abcd"]) {
    await assert.rejects(readVerified(new Response(data), pin, () => {}))
  }
  await assert.rejects(readVerified(new Response("abc", { status: 404 }), pin, () => {}))
})

test("the last byte switches the download percentage to startup steps", () => {
  let state = { type: "download", percent: 0 }
  state = startupProgress(state, { type: "download", percent: 99 })
  assert.deepEqual(state, { type: "download", percent: 99 })
  state = startupProgress(state, { type: "download", percent: 100 })
  assert.deepEqual(state, { type: "starting", step: startupSteps[0] })
  for (const step of startupSteps.slice(1)) {
    state = startupProgress(state, { type: "starting", step })
    assert.deepEqual(state, { type: "starting", step })
  }
  assert.deepEqual(startupProgress(state, { type: "ready" }), { type: "ready" })
})

test("restarting the processor after cancel keeps the editor on screen", () => {
  const ready = { type: "ready" }
  for (const step of startupSteps) {
    assert.equal(startupProgress(ready, { type: "starting", step }), ready)
  }
})

test("a failed engine download identifies the component and the host", async t => {
  let failing
  t.mock.method(globalThis, "fetch", url => url === failing ? Promise.resolve(new Response("", { status: 503 }))
    : new Promise(() => {}))
  for (const [file, description] of [
    ["core.zip", /Matchering from this site/],
    [base + "python_stdlib.zip", /Python standard library from jsDelivr/],
  ]) {
    failing = file
    await assert.rejects(download("core.zip", [1, ""], () => {}), description)
  }
})

function source(side, name) {
  return { id: name, name, side, file: new File(["sample"], name) }
}

const mix = source("mix", "Mix.wav")
const refs = ["One.flac", "Two.mp3", "Three.WAV"].map(name => source("reference", name))
const profile = source("reference", "Saved.MGPROFILE")
const full = [mix, ...refs]

test("adding past either limit points to Local, replacing a file keeps its slot", () => {
  for (const track of full) {
    const { side, file, id } = track
    assert.ok(selectionProblem(full, side, [file]).local)
    assert.equal(selectionProblem(full, side, [file], id), undefined)
  }
  assert.ok(selectionProblem([], "mix", [mix.file, mix.file]).local)
  assert.ok(selectionProblem([], "reference", [...refs.map(t => t.file), refs[0].file]).local)
  assert.equal(selectionProblem([mix, profile], "reference", refs.map(t => t.file), profile.id), undefined)
  assert.match(selectionProblem(full.slice(0, 2), "reference", [profile.file]), /Remove/)
})

test("a large selection fills free slots in order without dropping existing files or splitting profiles", () => {
  const five = [...refs, ...refs.slice(0, 2)].map(t => t.file)
  assert.deepEqual(fitSelection([], "mix", five), five.slice(0, 1))
  assert.deepEqual(fitSelection([], "reference", five), five.slice(0, 3))
  assert.deepEqual(fitSelection(refs.slice(0, 2), "reference", five), five.slice(0, 1))
  assert.deepEqual(fitSelection([profile], "reference", five, profile.id), five.slice(0, 3))
  const mixed = fitSelection([], "reference", [...five, profile.file])
  assert.match(selectionProblem([], "reference", mixed), /one profile/)
  for (const side of ["mix", "reference"]) {
    assert.ok(selectionProblem(full, side, fitSelection(full, side, five)).local)
  }
})

test("check byte limits before copying, including profile files", () => {
  for (const [name, mib] of [["a.Wav", 256], ["p.mgprofile", 5]]) {
    const size = mib * 1024 ** 2
    assert.equal(selectionProblem([], "reference", [{ name, size }]), undefined)
    const problem = selectionProblem([], "reference", [{ name, size: size + 1 }])
    if (mib === 256) {
      assert.match(problem.local, /15 minutes/)
      assert.equal(problem.setting, "MGW_MAX_UPLOAD_MB")
    } else assert.match(problem, /5 MiB/)
  }
  assert.ok(selectionProblem([], "mix", [{ name: "empty.wav", size: 0 }]))
  assert.ok(selectionProblem([], "mix", [{ name: "bad.ogg", size: 12 }]))
})

test("the worker independently checks every input and the complete request", () => {
  assert.ok(validSources(refs, true))
  assert.ok(validSources(full, false))
  assert.ok(validSources([profile, mix], false))
  assert.ok(validSources([mix, refs[0]], false))
  for (const invalid of [[], [mix], refs, [mix, { ...profile, side: "mix" }, refs[0]],
    [mix, ...refs, refs[0]], [mix, profile, refs[0]], [mix, mix, refs[0]],
    [mix, { ...profile, name: "fake.wav" }], [mix, { ...profile, side: "other" }]]) {
    assert.equal(validSources(invalid, false), false)
  }
  for (const settings of [defaults, { eq_strength: 0, dither: false, float32: true }]) {
    assert.ok(validSettings(settings))
  }
  for (const patch of [{ eq_strength: NaN }, { eq_strength: -1 }, { eq_strength: 1.01 },
    { dither: 0 }, { float32: "false" }, { limiter: false }, { normalize: false }]) {
    assert.equal(validSettings({ ...defaults, ...patch }), false)
  }
})

test("a reference check can fail while reading the mix or the reference", () => {
  const sources = [...refs, mix]
  assert.equal(errorSource(sources, refs[1], 4001), mix)
  assert.equal(errorSource(sources, refs[1], 4101), refs[1])
  assert.equal(errorSource(sources, refs[1], 4005), refs[1])
  assert.equal(errorSource(sources, refs[1]), refs[1])
  assert.equal(errorSource([mix, refs[0]], undefined, 4109), refs[0])
  assert.equal(errorSource(sources, undefined, 4109), undefined)
  assert.equal(errorSource(sources, undefined, 4203), undefined)
})

test("Details keeps successful readings and reports profile and measurement failures independently", () => {
  const before = { integrated_lufs: -19, true_peak_db: -1 }
  const after = { integrated_lufs: -12, true_peak_db: -0.5 }
  assert.deepEqual(measurementResult({ before, after }, false), { before, after, state: "done" })
  const failed = measurementResult({ before, after }, true)
  assert.equal(failed.state, "failed")
  assert.equal(failed.before, before)
  assert.equal(failed.after, after)
  assert.match(failed.error, /profile/i)
  const error = "Some measurements are unavailable."
  assert.deepEqual(measurementResult({ before, error }, false), { state: "failed", before, error })
  const both = measurementResult({ error }, true)
  assert.match(both.error, /profile/i)
  assert.ok(both.error.includes(error))
})

test("suggested download names preserve Unicode and leave room for the format or profile tag", () => {
  assert.equal(filename("A.B.wav"), "A.B")
  assert.equal(filename('.<:>.wav'), "track")
  assert.equal(filename("Étoile — 星.flac"), "Étoile — 星")
  assert.ok(Buffer.byteLength(filename("星".repeat(90) + ".wav")) <= 212)
})
