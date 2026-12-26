// Copyright (C) 2016-2027 Sergree
// GPLv3, see LICENSE for more details.

import assert from "node:assert/strict"
import { test } from "node:test"

import { checkForUpdates, updateGuide } from "../src/updates.ts"

const release = { tag_name: "1.10.0", draft: false, prerelease: false }

test("one public request checks Web without sending the installed version or following redirects", async t => {
  const fetch = t.mock.method(globalThis, "fetch", async () => Response.json(release))
  assert.equal(await checkForUpdates("1.9.9"), "1.10.0")
  assert.equal(fetch.mock.callCount(), 1)
  assert.ok(fetch.mock.calls[0].arguments[1].signal instanceof AbortSignal)
  const request = new Request(...fetch.mock.calls[0].arguments)
  assert.equal(request.url, "https://api.github.com/repos/sergree/matchering-web/releases/latest")
  assert.equal(request.method, "GET")
  assert.deepEqual([...request.headers], [])
  assert.equal(request.credentials, "omit")
  assert.equal(request.referrerPolicy, "no-referrer")
  assert.equal(request.redirect, "error")
  assert.equal(request.cache, "no-store")
})

test("compare all three version numbers and offer the final release to an RC or a development build", async t => {
  t.mock.method(globalThis, "fetch", async () => Response.json(release))
  for (const installed of ["0.12.1", "1.10.0rc1", "1.10.0.dev0"]) {
    assert.equal(await checkForUpdates(installed), "1.10.0", installed)
  }
  for (const installed of ["1.10.0", "1.10.1", "1.11.0rc1", "2.0.0.dev0"]) {
    assert.equal(await checkForUpdates(installed), null, installed)
  }
})

test("a missing or invalid stable release cannot give the all clear", async t => {
  let response
  t.mock.method(globalThis, "fetch", async () => response)
  for (const status of [404, 403, 429]) {
    response = Response.json(release, { status })
    await assert.rejects(checkForUpdates("1.10.0"))
  }
  for (const change of [
    { draft: true }, { prerelease: true }, { prerelease: undefined },
    { tag_name: "v1.11.0" }, { tag_name: "1.11" }, { tag_name: "1.11.0-rc1" },
    { tag_name: "1.11.0/path" }, { tag_name: ["1.11.0"] }, { tag_name: "1.011.0" },
  ]) {
    response = Response.json({ ...release, ...change })
    await assert.rejects(checkForUpdates("1.10.0"))
  }
  response = Response.json(release)
  await assert.rejects(checkForUpdates("unknown"))
})

test("the launch method selects a fixed section of the Web guide", () => {
  const guide = "https://github.com/sergree/matchering-web#"
  assert.equal(updateGuide("python"), guide + "update-with-python")
  assert.equal(updateGuide("docker"), guide + "update-with-docker")
  assert.equal(updateGuide(null), guide + "updating")
})
