// Copyright (C) 2016-2027 Sergree
// GPLv3, see LICENSE for more details.

import { defineConfig } from "vite"

const api = "http://127.0.0.1:8360"

export default defineConfig({
  build: {
    outDir: "../src/matchering_web/static",
    emptyOutDir: true,
    assetsInlineLimit: 0,
  },
  server: {
    host: "127.0.0.1",
    proxy: { "/api": api, "/ui.json": api },
  },
})
