// Copyright (C) 2016-2027 Sergree
// GPLv3, see LICENSE for more details.

import type { Versions } from "./api"

export function updateGuide(installation: Versions["installation"]) {
  const guide = "https://github.com/sergree/matchering-web#"
  if (installation === "python") return guide + "update-with-python"
  if (installation === "docker") return guide + "update-with-docker"
  return guide + "updating"
}

// Web publishes vX.Y.Z. The installed Python package may still be a development build or an RC.
function newerRelease(installed: string, tag: string) {
  const latest = /^v(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)$/.exec(tag)
  const local = /^(\d+)\.(\d+)\.(\d+)((?:rc|\.dev)\d+)?$/.exec(installed)
  if (!latest || !local) throw new Error("Unrecognized Web version")

  const available = latest.slice(1).map(Number)
  const current = local.slice(1, 4).map(Number)
  if (![...available, ...current].every(Number.isSafeInteger)) throw new Error("Invalid Web version")
  const i = available.findIndex((part, index) => part !== current[index])
  return i === -1 ? !!local[4] : available[i] > current[i]
}

export async function checkForUpdates(installed: string) {
  const response = await fetch("https://api.github.com/repos/sergree/matchering-web/releases/latest", {
    credentials: "omit",
    referrerPolicy: "no-referrer",
    redirect: "error",
    cache: "no-store",
    signal: AbortSignal.timeout(6000),
  })
  if (!response.ok) throw new Error("Release unavailable")
  const release = await response.json()
  if (release?.draft !== false || release.prerelease !== false || typeof release.tag_name !== "string") {
    throw new Error("Expected a published stable release")
  }
  const tag: string = release.tag_name
  return newerRelease(installed, tag) ? tag.slice(1) : null
}
