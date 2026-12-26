// Copyright (C) 2016-2027 Sergree
// GPLv3, see LICENSE for more details.

import assert from "node:assert/strict"
import { test } from "node:test"

const file = new File(["audio"], "mix.wav")
const success = () => Response.json({ file_id: "mix" })
const refused = code => Response.json({ code, message: code }, { status: 403 })

test("removing the first file during a failed session does not block the next upload", async t => {
  const { upload } = await import("../src/api.ts?removed")
  const controller = new AbortController()
  let opened = 0
  t.mock.method(globalThis, "fetch", async url => {
    if (url.endsWith("/files")) return success()
    if (++opened === 1) {
      controller.abort()
      throw new TypeError("Connection lost")
    }
    return Response.json({ created: true })
  })
  await assert.rejects(upload(file, controller.signal))
  assert.equal((await upload(file, new AbortController().signal)).file_id, "mix")
  assert.equal(opened, 2)
})

test("after idle expiry the same file is sent once more in a new session", async t => {
  const { upload } = await import("../src/api.ts?expired")
  const signal = new AbortController().signal
  const calls = []
  t.mock.method(globalThis, "fetch", async (url, init) => {
    calls.push(url.split("/").pop())
    if (url.endsWith("/session")) return Response.json({ created: true })
    assert.equal(init.body.get("file"), file)
    return calls.length === 3 ? refused("session_required") : success()
  })
  await upload(file, signal)
  assert.equal((await upload(file, signal)).file_id, "mix")
  assert.deepEqual(calls, ["session", "files", "files", "session", "files"])
})

for (const code of ["session_required", "origin_not_allowed"]) {
  test("a persistent " + code + " cannot trigger an upload loop", async t => {
    const { upload } = await import("../src/api.ts?" + code)
    let sent = 0
    t.mock.method(globalThis, "fetch", async url => {
      if (url.endsWith("/session")) return Response.json({ created: true })
      sent++
      return refused(code)
    })
    await assert.rejects(upload(file, new AbortController().signal), { status: 403 })
    assert.equal(sent, code === "session_required" ? 2 : 1)
  })
}

test("a removed file stays removed when the server reports an expired session", async t => {
  const { upload } = await import("../src/api.ts?cancelled")
  const controller = new AbortController()
  const fetch = t.mock.method(globalThis, "fetch", async url => {
    if (url.endsWith("/session")) return Response.json({ created: true })
    controller.abort()
    return refused("session_required")
  })
  await assert.rejects(upload(file, controller.signal))
  assert.equal(fetch.mock.callCount(), 2)
})

test("two files can share one opening even when the first is removed", async t => {
  const { upload } = await import("../src/api.ts?shared")
  const first = new AbortController()
  const fetch = t.mock.method(globalThis, "fetch", async url => {
    if (url.endsWith("/files")) return success()
    return Response.json({ created: true })
  })
  const removed = upload(file, first.signal)
  const kept = upload(file, new AbortController().signal)
  first.abort()
  await assert.rejects(removed, { name: "AbortError" })
  assert.equal((await kept).file_id, "mix")
  assert.equal(fetch.mock.callCount(), 2)
})
