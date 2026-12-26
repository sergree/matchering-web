// Copyright (C) 2016-2027 Sergree
// GPLv3, see LICENSE for more details.

import { useEffect, useLayoutEffect, useState } from "react"
import { Deck, loadPair, peaks } from "./preview"
import type { Version } from "./preview"
import { Icon } from "./Icon"
import { clock } from "./status"
import s from "./Player.module.css"

const webAudio = typeof AudioContext !== "undefined" && typeof OfflineAudioContext !== "undefined"
const columns = 100
const baseline = Array<number>(columns).fill(2)

interface Clip {
  deck: Deck
  signal: AbortSignal
}

export function Player({ original, master }: { original: string; master: string }) {
  const [clip, setClip] = useState<Clip>()
  const [bars, setBars] = useState([baseline, baseline])
  const [failed, setFailed] = useState(false)
  const [version, setVersion] = useState<Version>(1)
  const [playing, setPlaying] = useState(false)
  const [time, setTime] = useState(0)
  const [retry, setRetry] = useState(0)

  useLayoutEffect(() => {
    if (!webAudio) return
    // oxlint-disable-next-line react/set-state-in-effect -- Release the old clip before paint and keep the bars for the transition
    setClip(undefined)
    setFailed(false)
    setPlaying(false)
    setTime(0)
    const controller = new AbortController()
    let deck: Deck | undefined
    const signal = AbortSignal.any([controller.signal, AbortSignal.timeout(30000)])
    loadPair(original, master, signal).then(buffers => {
      if (controller.signal.aborted) return
      deck = new Deck(buffers)
      const levels = buffers.map(b => peaks(b, columns))
      const max = Math.max(0.001, ...levels.flat())
      setBars(levels.map(row => row.map(peak => Math.max(2, 56 * peak / max))))
      setVersion(1)
      setClip({ deck, signal: controller.signal })
    }).catch(() => {
      if (!controller.signal.aborted) setFailed(true)
    })
    return () => {
      controller.abort()
      deck?.dispose()
    }
  }, [original, master, retry])

  useEffect(() => {
    if (!playing || !clip) return
    const interval = window.setInterval(() => setTime(clip.deck.position), 70)
    return () => window.clearInterval(interval)
  }, [playing, clip])

  if (!webAudio) {
    return <p role="status" className={s.unavailable}>
      Previews need Web Audio. You can still download your WAVs.
    </p>
  }
  if (failed) {
    return <p role="status" className={s.unavailable}>
      Preview unavailable. You can still download the WAVs.{" "}
      <button onClick={() => setRetry(n => n + 1)}>Retry preview</button>
    </p>
  }
  const duration = clip?.deck.duration ?? 0
  const played = duration ? time * columns / duration : 0
  async function toggle() {
    if (!clip) return
    const { deck, signal } = clip
    if (playing) {
      deck.pause()
      setTime(deck.position)
      setPlaying(false)
    } else {
      try {
        await deck.play()
        if (!signal.aborted) setPlaying(true)
      } catch {
        if (!signal.aborted) {
          deck.dispose()
          setFailed(true)
        }
      }
    }
  }

  return (
    <section className={s.player} aria-label="Compare previews" aria-busy={!clip} data-master={version === 1}>
      <div className={s.controls}>
        <button className={s.play} disabled={!clip} onClick={toggle} aria-label={playing ? "Pause preview" : "Play preview"}>
          <Icon name={playing ? "pause" : "play"} />
        </button>
        <div>
          <div className={s.wave}>
            <svg viewBox="0 0 400 60" preserveAspectRatio="none" aria-hidden="true">
              {bars[version].map((height, i) => (
                <rect key={i} x={i * 4} y={30 - height / 2} width="2.45" height={height}
                  opacity={i < played ? 1 : 0.55} />
              ))}
            </svg>
            <input type="range" disabled={!clip} min="0" max={duration} step="0.05" value={time}
              aria-label="Preview position" aria-valuetext={clock(time) + " of " + clock(duration)}
              onChange={event => {
                if (!clip) return
                clip.deck.seek(event.target.valueAsNumber)
                setTime(clip.deck.position)
              }} />
          </div>
          <div className={s.times}>
            <span>{clock(time)}</span>
            {clip ? <span>{clock(duration)}</span> : <span role="status">Loading preview…</span>}
          </div>
        </div>
      </div>
      <div className={s.versions}>
        {([0, 1] as const).map(i => (
          <button key={i} disabled={!clip} aria-pressed={i === version} onClick={() => {
            clip?.deck.select(i)
            setVersion(i)
          }}>
            <strong>{i ? "B" : "A"}</strong> {i ? "Mastered" : "Original"}
          </button>
        ))}
      </div>
    </section>
  )
}
