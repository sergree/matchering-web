// Copyright (C) 2016-2027 Sergree
// GPLv3, see LICENSE for more details.

import type { ReactNode } from "react"
import { Dialog } from "../Dialog"
import { Icon } from "../Icon"
import { Help } from "../Help"
import { limits, selectionHint } from "./rules"
import s from "./Browser.module.css"

export function Local({ children = "Run locally", label }: { children?: ReactNode; label?: string }) {
  return <a href="https://github.com/sergree/matchering-web#run-locally" target="_blank" rel="noreferrer"
    title={label}>
    {children} <span aria-hidden="true">↗</span>
  </a>
}

function Memory() {
  return (
    <>
      <table className={s.memory}>
        <caption>Approximate peak memory in Chrome on Windows (48 kHz stereo)</caption>
        <thead><tr><th>Mix</th><th>Reference</th><th>Memory</th></tr></thead>
        <tbody>
          <tr><td>3 min</td><td>3 min</td><td>1.8 GB</td></tr>
          <tr><td>5 min</td><td>5 min</td><td>2.5 GB</td></tr>
          <tr><td>3 min</td><td>10 min</td><td>2.9 GB</td></tr>
          <tr><td>10 min</td><td>3 min</td><td>4.4 GB</td></tr>
          <tr><td>10 min</td><td>10 min</td><td>4.6 GB</td></tr>
        </tbody>
      </table>
      <p>Low memory can close this tab. Even small MP3s expand in memory. The extra 32-bit float WAV adds about 0.2 GB for a 10-minute mix.</p>
    </>
  )
}

const saveReminder = <>Save your WAVs before using <strong>Master another</strong>, refreshing the tab or closing it.</>

export function Mode() {
  return (
    <div className={s.mode}>
      <Dialog label="Browser · WebAssembly" title="Mastering in your browser" className={s.badge}
        trigger={<><span><span className={s.wide}>Browser · </span>WebAssembly</span><Icon name="info" /></>}>
        <p><strong>Your audio stays on your device.</strong> Your browser downloads the engine from this site and jsDelivr.
          Once it loads, you can master offline. Airplane mode works too. {saveReminder}</p>
        <p>{selectionHint} Each track can be up to <strong>10 minutes</strong> and <strong>256 MiB</strong>.
          For larger sets, use a saved profile with up to 39 references (5 MiB).</p>
        <Memory />
        <p>For albums, more references or tracks up to 15 minutes long, <Local>run Matchering Web locally for free with uvx or Docker</Local>.</p>
      </Dialog>
    </div>
  )
}

export function BrowserHelp() {
  return (
    <Help limits={limits} guide={<Local>Run locally</Local>}>
      <p>Use mono or stereo WAV, FLAC or MP3 at 44.1 or 48 kHz. Each track can be up to 10 minutes and 256 MiB.</p>
      <p>{saveReminder}</p>
      <details className={s.more}>
        <summary><Icon name="down" />How much memory will I need?</summary>
        <div><Memory /></div>
      </details>
    </Help>
  )
}
