// Copyright (C) 2016-2027 Sergree
// GPLv3, see LICENSE for more details.

import assert from "node:assert/strict"
import { test } from "node:test"

import config from "../vite.config.ts"

test("Vite keeps the Host that Local compares with the browser's Origin", () => {
  const { proxy } = config({ command: "serve", mode: "development" }).server
  for (const path of ["/api", "/ui.json"]) {
    assert.equal(proxy[path].changeOrigin, false)
    assert.equal(proxy[path].target, "http://127.0.0.1:8360")
  }
})
