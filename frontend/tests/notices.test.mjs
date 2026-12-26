// Copyright (C) 2016-2027 Sergree
// GPLv3, see LICENSE for more details.

import assert from "node:assert/strict"
import { readFileSync } from "node:fs"
import { test } from "node:test"

import { checkBrowserLibraries, formatLicenses, sourceRef } from "../notices.ts"
import { base, pins } from "../src/browser/download.ts"

const notices = readFileSync(new URL("../browser-libraries.txt", import.meta.url), "utf8").replaceAll("\r\n", "\n")

test("source links in the notices use the same tags as Docker and GitHub", () => {
  assert.equal(sourceRef("1.0.0.dev0"), "develop")
  assert.equal(sourceRef("1.0.0rc1"), "1.0.0-rc1")
  assert.equal(sourceRef("1.0.0"), "1.0.0")
})

test("the Browser notices cover the pinned runtime and every wheel", () => {
  checkBrowserLibraries(notices)
  assert.ok(notices.includes(base + "pyodide-lock.json"), "Check the Pyodide notice for " + base)
  assert.ok(notices.includes("Pyodide 314.0.8 and hiwire"), "Check the Pyodide and hiwire versions")
  for (const file of Object.keys(pins).filter(name => name.endsWith(".whl"))) {
    const [name, version] = file.split("-")
    assert.ok(notices.toLowerCase().includes(name + " " + version + " ("), "Check the notice for " + file)
  }
})

test("native versions and the full license texts are required even when the wheel list is intact", () => {
  const [inventory] = notices.split("Additional notices for libraries")
  assert.throws(() => checkBrowserLibraries(inventory), /OpenBLAS/)
  assert.throws(() => checkBrowserLibraries(notices.replace("libsndfile 1.2.0", "libsndfile 1.0.0")), /libsndfile/)
  assert.throws(() => checkBrowserLibraries(notices.replace("Opus 1.3.1", "Opus 1.3.0")), /Opus/)
  assert.throws(() => checkBrowserLibraries(notices.replace("Josh Coalson", "")), /libFLAC/)
  assert.throws(() => checkBrowserLibraries(notices.trimEnd().slice(0, -30)), /Vorbis/)
})

const packages = { "node_modules/a": { version: "1" }, "node_modules/b": { version: "2" } }

test("shared license texts retain every name and distinct copyright", () => {
  const a = { name: "a", version: "1", text: "MIT\nCopyright A" }
  const b = { name: "b", version: "2", text: "MIT\r\nCopyright A\r\n" }
  assert.equal(formatLicenses([a, b], packages), "a 1, b 2\n\nMIT\nCopyright A")
  const separate = formatLicenses([a, { ...b, text: "MIT\nCopyright B" }], packages)
  assert.match(separate, /Copyright A/)
  assert.match(separate, /Copyright B/)
})

test("missing texts and unexpected package versions name the dependency", () => {
  for (const text of [undefined, "", "  "]) {
    assert.throws(() => formatLicenses([{ name: "a", version: "1", text }], packages), /license for a/)
  }
  assert.throws(() => formatLicenses([{ name: "b", version: "3", text: "MIT" }], packages), /version of b/)
})
