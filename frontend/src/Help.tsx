// Copyright (C) 2016-2027 Sergree
// GPLv3, see LICENSE for more details.

import type { ReactNode } from "react"
import { Dialog } from "./Dialog"
import { Icon } from "./Icon"
import s from "./App.module.css"

type Props = { single?: boolean; children: ReactNode; guide: ReactNode }

export function Help({ single, children, guide }: Props) {
  return (
    <Dialog label="Help" title="Two reels, one master per mix." className={s.help}
      trigger={<><Icon name="help" /><span>Help</span></>}>
      <p>Add <strong>{single ? "one mix" : "your mixes"}</strong> on the left. On the right, add{" "}
        <strong>{single ? "one to three references" : "one or more references"}</strong> with the sound you want.
        Each reference gets equal weight.</p>
      {children}
      <p>Select a file name to replace it. For a gentler match, open the sliders beside the cassette and lower <strong>EQ strength</strong>.</p>
      <p>Press <strong>Master</strong>. Compare <strong>A</strong> (original) and <strong>B</strong> (mastered).
        Download {single ? "your WAVs" : "individual WAVs or the whole album as a ZIP"}.
        The optional 32-bit float WAV skips the limiter and normalization.</p>
      <p>Open <strong>Details</strong> to compare loudness and see the EQ applied to your mix.
        Max limiter reduction shows the biggest volume cut the limiter made.</p>
      <p>Save a reference profile in Details to reuse that sound. Next time, drop the .mgprofile file on the right.</p>
      <nav>
        <a href="https://github.com/sergree/matchering/wiki/FAQ" target="_blank" rel="noreferrer">
          Matchering FAQ <span aria-hidden="true">&#8599;</span>
        </a>
        {guide}
        <a href={import.meta.env.DEV ? "https://github.com/sergree/matchering-web/blob/develop/LICENSES.md" : "./third-party-notices.txt"}
          target="_blank" rel="noreferrer">
          Licenses <span aria-hidden="true">&#8599;</span>
        </a>
      </nav>
    </Dialog>
  )
}
