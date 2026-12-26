// Copyright (C) 2016-2027 Sergree
// GPLv3, see LICENSE for more details.

import { readFileSync } from "node:fs"
import { join } from "node:path"
import { defineConfig, type Plugin } from "vite"
import { notices } from "./notices.ts"

// The string shorthand rewrites Host to port 8360. Local checks it against the page's Origin.
const api = { target: "http://127.0.0.1:8360", changeOrigin: false }

// Only the official site opts in to indexing. Keep self-hosted copies independent of GitHub Pages.
const pages: Plugin = {
  name: "matchering-pages",
  apply: "build",
  transformIndexHtml(html) {
    const marker = '<meta name="robots" content="noindex" />'
    if (!html.includes(marker)) throw new Error("Missing noindex tag in Browser HTML")
    return html.replace(marker, readFileSync(join(import.meta.dirname, "pages/head.html"), "utf8").trim())
  },
  generateBundle() {
    for (const fileName of ["share.png", "sitemap.xml"]) {
      this.emitFile({ type: "asset", fileName, source: readFileSync(join(import.meta.dirname, "pages", fileName)) })
    }
  },
}

export default defineConfig(({ mode }) => {
  const browser = mode === "browser" || mode === "pages"
  return {
    root: browser ? "src/browser" : ".",
    publicDir: browser ? "../../public" : "public",
    base: browser ? "./" : "/",
    plugins: [notices(browser), mode === "pages" && pages],
    worker: { format: "es" },
    build: {
      outDir: browser ? `../../../build/${mode}` : "../src/matchering_web/static",
      emptyOutDir: true,
      assetsInlineLimit: 0,
    },
    server: {
      host: "127.0.0.1",
      proxy: browser ? undefined : { "/api": api, "/ui.json": api },
    },
  }
})
