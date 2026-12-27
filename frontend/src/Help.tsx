// Copyright (C) 2016-2027 Sergree
// GPLv3, see LICENSE for more details.

import type { ReactNode } from "react"
import { Dialog } from "./Dialog"
import { Icon } from "./Icon"
import s from "./App.module.css"

type Props = { limits?: { mix: number; reference: number }; children: ReactNode; guide: ReactNode }

export function Help({ limits, children, guide }: Props) {
  return (
    <Dialog label="Help" title="Two reels, one master per mix." className={s.help}
      trigger={<><Icon name="help" /><span>Help</span></>}>
      <p>Drop <strong>{limits?.mix === 1 ? "one mix" : "your mixes"}</strong> on the left and{" "}
        <strong>{limits ? `up to ${limits.reference} references` : "one or more references"}</strong> on the right.
        Each reference counts equally. Select a file name to replace it.</p>
      <p>Press <strong>Master</strong>. Switch between <strong>A</strong> (original) and <strong>B</strong> (mastered).
        Download {limits?.mix === 1 ? "your WAVs" : "individual WAVs or the whole album as a ZIP"}.</p>
      <p>For a gentler match, open the sliders beside the cassette and lower <strong>EQ strength</strong>.
        The optional 32-bit float WAV skips the limiter and normalization.</p>
      <p>Open <strong>Details</strong> to compare loudness, see the applied EQ or save a reference profile.
        Next time, drop the .mgprofile file on the right.</p>
      {children}
      <nav>
        <a href="https://sergree.github.io/matchering/docs/faq.html" target="_blank" rel="noreferrer">
          FAQ <span aria-hidden="true">&#8599;</span>
        </a>
        {guide}
        <a href="https://github.com/sergree/matchering-web#privacy" target="_blank" rel="noreferrer">
          Privacy <span aria-hidden="true">&#8599;</span>
        </a>
        <a href={import.meta.env.DEV ? "https://github.com/sergree/matchering-web/blob/develop/LICENSES.md" : "./third-party-notices.txt"}
          target="_blank" rel="noreferrer">
          Licenses <span aria-hidden="true">&#8599;</span>
        </a>
      </nav>
    </Dialog>
  )
}
