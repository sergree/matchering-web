// Copyright (C) 2016-2027 Sergree
// GPLv3, see LICENSE for more details.

import { defineConfig } from "vite"
import { notices } from "./notices.ts"

const api = "http://127.0.0.1:8360"

export default defineConfig(({ mode }) => {
  const browser = mode === "browser"
  return {
    root: browser ? "src/browser" : ".",
    publicDir: browser ? "../../public" : "public",
    base: browser ? "./" : "/",
    plugins: [notices(browser)],
    worker: { format: "es" },
    build: {
      outDir: browser ? "../../../build/browser" : "../src/matchering_web/static",
      emptyOutDir: true,
      assetsInlineLimit: 0,
    },
    server: {
      host: "127.0.0.1",
      proxy: browser ? undefined : { "/api": api, "/ui.json": api },
    },
  }
})
