// Copyright (C) 2016-2027 Sergree
// GPLv3, see LICENSE for more details.

import { memo, useEffect, useState } from "react"
import { fetchReport } from "./api"
import type { Item, Report } from "./api"
import { eqPlot, frequencyX } from "./eq"
import { Icon } from "./Icon"
import s from "./Details.module.css"

function reading(value?: number | null) {
  return value == null ? <abbr title="Measurement unavailable">—</abbr> : value.toFixed(1)
}

const Equalizer = memo(function Equalizer({ eq }: { eq: Report["eq"] }) {
  const { limit, mid, side } = eqPlot(eq)
  return (
    <figure className={s.eq}>
      <figcaption>
        <strong>Applied EQ (dB)</strong>
        <span className={s.mid}>Mid{!mid && " muted"}</span>
        <span className={s.side}>Side{!side && " muted"}</span>
      </figcaption>
      <svg viewBox="0 0 342 124" role="img" aria-label="EQ response from 20 Hz to 20 kHz">
        <title>EQ boosts and cuts applied to the center (Mid) and stereo difference (Side)</title>
        {[20, 100, 1000, 10000, 20000].map(hz => (
          <g key={hz} transform={"translate(" + frequencyX(hz) + " 0)"}>
            <line y1="12" y2="98" />
            <text textAnchor="middle" y="117">{hz === 20 ? "20 Hz" : hz < 1000 ? hz : hz / 1000 + "k"}</text>
          </g>
        ))}
        {[limit, 0, -limit].map((db, i) => (
          <g key={db} transform={"translate(0 " + (12 + 43 * i) + ")"}>
            <line x1="36" x2="324" />
            <text x="28" y="4" textAnchor="end">{db > 0 && "+"}{db}</text>
          </g>
        ))}
        {mid && <path className={s.mid} d={mid} />}
        {side && <path className={s.side} d={side} strokeDasharray="4 2" />}
      </svg>
    </figure>
  )
})

function Graph({ url, open, eqOff }: { url?: string; open: boolean; eqOff: boolean }) {
  const [report, setReport] = useState<Report>()
  const [failed, setFailed] = useState(false)
  useEffect(() => {
    if (!open || !url || report || failed) return
    const controller = new AbortController()
    const signal = AbortSignal.any([controller.signal, AbortSignal.timeout(15000)])
    fetchReport(url, signal).then(
      result => { if (!controller.signal.aborted) setReport(result) },
      () => { if (!controller.signal.aborted) setFailed(true) },
    )
    return () => controller.abort()
  }, [url, open, report, failed])

  if (!url) return <p>EQ and limiter data unavailable.</p>
  if (failed) return <p>Could not load EQ and limiter data.{" "}
    <button onClick={() => setFailed(false)}>Retry</button>
  </p>
  const reduction = report?.limiter?.reduction_db
  return (
    <>
      {eqOff || report?.eq.bypassed ? <p>EQ off</p> : report ? <Equalizer eq={report.eq} /> : (
        <p className={s.loading}>Loading EQ…</p>
      )}
      <p className={s.reduction} title="The largest gain cut the limiter applied at any point in the track">
        Max limiter reduction
        <strong>{!report ? "…" : reduction == null ? "Unavailable" : reduction.toFixed(1) + " dB"}</strong>
      </p>
    </>
  )
}

type Props = {
  open: boolean
  measure: (id: string, signal: AbortSignal) => Promise<unknown>
  profileName?: string
  item: Item
  eqOff: boolean
  profile?: string
  imported: boolean
  refresh?: () => void
}

export function Details({ open, measure, item, eqOff, profile, profileName, imported, refresh }: Props) {
  const [failed, setFailed] = useState(false)
  const { target_id, details } = item
  const requested = !!details
  const pending = !details || details.state === "running" || details.state === "queued"
  const { before, after } = details ?? {}

  useEffect(() => {
    if (!open || requested || failed) return
    const controller = new AbortController()
    const signal = AbortSignal.any([controller.signal, AbortSignal.timeout(15000)])
    measure(target_id, signal).then(
      () => { if (!controller.signal.aborted) refresh?.() },
      () => {
        if (controller.signal.aborted) return
        setFailed(true)
        refresh?.()
      },
    )
    return () => controller.abort()
  }, [measure, target_id, open, requested, refresh, failed])

  return (
    <section className={s.panel} aria-label="Track details">
      <Graph url={item.report} open={open} eqOff={eqOff} />
      <div className={s.measure} role="status">
        {!details && failed ? (
          <p>Could not request measurements.{" "}
            <button onClick={() => setFailed(false)}>Retry</button>
          </p>
        ) : pending ? (
          <p className={s.busy}>{details?.state === "queued" ? "Measurements queued…" : "Measuring the full track…"}</p>
        ) : (
          <>
            {(before || after) && (
              <table aria-label="Full track measurements">
                <thead><tr><th /><th>Original</th><th>24-bit master</th></tr></thead>
                <tbody>
                  <tr><th>Loudness (LUFS)</th><td>{reading(before?.integrated_lufs)}</td><td>{reading(after?.integrated_lufs)}</td></tr>
                  <tr><th>True peak (dBTP)</th><td>{reading(before?.true_peak_db)}</td><td>{reading(after?.true_peak_db)}</td></tr>
                </tbody>
              </table>
            )}
            {details.error && <p>{details.error}</p>}
          </>
        )}
      </div>
      {!imported && (profile || pending) && (
        <a className={s.profile} href={profile} download={profile && profileName ? profileName : !!profile} aria-disabled={!profile}>
          <Icon name="download" />Save reference profile
        </a>
      )}
    </section>
  )
}
