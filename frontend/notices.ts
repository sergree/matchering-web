// Copyright (C) 2016-2027 Sergree
// GPLv3, see LICENSE for more details.

import { createHash } from "node:crypto"
import { readFileSync } from "node:fs"
import { join } from "node:path"
import type { Plugin } from "vite"

const inventory = "bundled-licenses.json"
const repository = "https://github.com/sergree/matchering-web"

type Entry = { name: string; version: string; text?: string }

function read(path: string) {
  return readFileSync(join(import.meta.dirname, path), "utf8").replaceAll("\r\n", "\n").trim()
}

// Vite lists JS imports. Fonts and the bundlers' own runtime helpers have no such entries.
function extras(): Entry[] {
  function installed(name: string, text: string) {
    const { version } = JSON.parse(read("node_modules/" + name + "/package.json"))
    return { name, version, text }
  }
  const ubuntu = "node_modules/@fontsource/ubuntu/"
  const { attribution } = JSON.parse(read(ubuntu + "metadata.json")).license
  const license = read(ubuntu + "LICENSE")
  if (!attribution || !license || license !== read("public/ubuntu-licence.txt")) {
    throw new Error("Check the Ubuntu font attribution and license")
  }
  return [
    installed("@fontsource/ubuntu", attribution + "\n\n" + license),
    installed("vite", read("node_modules/vite/LICENSE.md").split("# Licenses of bundled dependencies")[0]),
    installed("rolldown", read("node_modules/rolldown/LICENSE")),
  ]
}

export function formatLicenses(entries: Entry[], packages: Record<string, { version: string }>) {
  const groups = new Map<string, string[]>()
  for (const { name, version, text } of entries) {
    if (!text?.trim()) throw new Error("Missing license for " + name)
    if (packages["node_modules/" + name]?.version !== version) {
      throw new Error("Check the locked version of " + name)
    }
    const license = text.replaceAll("\r\n", "\n").trim()
    const names = groups.get(license) ?? []
    names.push(name + " " + version)
    groups.set(license, names)
  }
  return [...groups].map(([text, names]) => names.join(", ") + "\n\n" + text).join("\n\n")
}

// SHA-256 of each upstream license, excluding the heading. See LICENSES.md for updates.
const embeddedLicenses = {
  "OpenBLAS 0.3.31": "1ed980a509e7dcc6c30a9ceef234af1cf4909d52d65fec52c667ee2a3883db1d",
  "libFLAC 1.4.2": "1b55625a25d361ecbe93d970609798e41520befda5b6d212b59a72ed6aa08191",
  "Opus 1.3.1": "5ba7a10bc91e31968235a65925010c76f06c3ce276c905b7a785f42ec8f054b6",
  "Ogg 1.3.5": "6bddbfa7bc221400fac1b47499982dc49be2b378f163fed06fe971c515fe6dcd",
  "Vorbis 1.3.7": "7733ea181a3bc8d6a2e041d1b948a5555d89e8f011d82d966109f484068cbd88",
}

export function checkBrowserLibraries(text: string) {
  // The wheel names do not identify their embedded libraries.
  const [summary, ...sections] = text.trim().split(/\n\n(?=\w+ [\d.]+\n\n)/)
  for (const component of ["CPython 3.14.2", "Emscripten 5.0.3", "OpenBLAS 0.3.31", "libsndfile 1.2.0", "mpg123 1.26.2", "LAME 3.100"]) {
    if (!summary.includes("\n" + component + " (")) throw new Error("Check the notice for " + component)
  }
  for (const [heading, expected] of Object.entries(embeddedLicenses)) {
    const section = sections.find(part => part.startsWith(heading + "\n\n"))
    const license = section?.slice(heading.length).trim().replace(/[ \t]+$/gm, "")
    if (!license || createHash("sha256").update(license).digest("hex") !== expected) {
      throw new Error("Check the license text for " + heading)
    }
  }
}

export function sourceRef(version: string) {
  return version.includes(".dev") ? "develop" : version.replace("rc", "-rc")
}

function noticesText(browser: boolean, entries: Entry[]) {
  const version = read("../pyproject.toml").match(/^version = "([^"]+)"$/m)?.[1]
  if (!version) throw new Error("Missing Matchering Web version")
  const ref = sourceRef(version)
  const { packages } = JSON.parse(read("package-lock.json"))
  const libraries = browser ? read("browser-libraries.txt") : ""
  if (browser) checkBrowserLibraries(libraries)
  return [
    "Matchering Web " + version + " (GPL-3.0-or-later)\nCopyright (C) 2016-2027 Sergree",
    "Source: " + repository + "/tree/" + ref + "\nBuild and license information: " + repository + "/blob/" + ref + "/LICENSES.md",
    browser ? read("build/core-notices.txt") + "\n\n" + libraries :
      "The Local server uses the Python packages in your installation. See their installed license files.",
    "Client dependencies",
    formatLicenses([...entries, ...extras()], packages),
    "Matchering Web license",
    read("../LICENSE"),
  ].join("\n\n") + "\n"
}

export function notices(browser: boolean): Plugin {
  return {
    name: "matchering-notices",
    apply: "build",
    config: () => ({ build: { license: { fileName: inventory } } }),
    generateBundle: {
      order: "post",
      handler(_, bundle) {
        const asset = bundle[inventory]
        if (asset?.type !== "asset" || typeof asset.source !== "string") {
          throw new Error("Missing Vite license inventory")
        }
        const source = noticesText(browser, JSON.parse(asset.source))
        delete bundle[inventory]
        this.emitFile({ type: "asset", fileName: "third-party-notices.txt", source })
      },
    },
  }
}
