// Copyright (C) 2016-2027 Sergree
// GPLv3, see LICENSE for more details.

import { useEffect, useState } from "react"
import { Deck, loadPair, peaks } from "./preview"
import type { Version } from "./preview"
import { Icon } from "./Icon"
import { clock } from "./status"
import s from "./Player.module.css"

const columns = 100

interface Clip {
  deck: Deck
  bars: number[][]
  max: number
}

export function Player({ original, master }: { original: string; master: string }) {
  const [clip, setClip] = useState<Clip>()
  const [failed, setFailed] = useState(false)
  const [version, setVersion] = useState<Version>(1)
  const [playing, setPlaying] = useState(false)
  const [time, setTime] = useState(0)
  const [retry, setRetry] = useState(0)

  useEffect(() => {
    const controller = new AbortController()
    let deck: Deck | undefined
    const signal = AbortSignal.any([controller.signal, AbortSignal.timeout(30000)])
    loadPair(original, master, signal).then(buffers => {
      if (controller.signal.aborted) return
      deck = new Deck(buffers)
      const bars = buffers.map(b => peaks(b, columns))
      setClip({ deck, bars, max: Math.max(0.001, ...bars.flat()) })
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

  if (failed) {
    return <p role="status" className={s.unavailable}>
      Preview unavailable. You can still download the WAVs.{" "}
      <button onClick={() => {
        setClip(undefined)
        setTime(0)
        setPlaying(false)
        setVersion(1)
        setFailed(false)
        setRetry(n => n + 1)
      }}>Retry preview</button>
    </p>
  }
  if (!clip) return <p className={s.loading} role="status">Loading preview...</p>

  const { deck, bars, max } = clip
  async function toggle() {
    if (playing) {
      deck.pause()
      setTime(deck.position)
    } else {
      try {
        await deck.play()
      } catch {
        deck.dispose()
        setFailed(true)
        return
      }
    }
    setPlaying(!playing)
  }

  return (
    <section className={s.player} aria-label="Compare previews" data-master={version === 1}>
      <div className={s.controls}>
        <button className={s.play} onClick={toggle} aria-label={playing ? "Pause preview" : "Play preview"}>
          <Icon name={playing ? "pause" : "play"} />
        </button>
        <div>
          <div className={s.wave}>
            <svg viewBox="0 0 400 60" preserveAspectRatio="none" aria-hidden="true">
              {bars[version].map((peak, i) => {
                const h = Math.max(2, 56 * peak / max)
                return <rect key={i} x={i * 4} y={30 - h / 2} width="2.45" height={h}
                  opacity={i < time * columns / deck.duration ? 1 : 0.55} />
              })}
            </svg>
            <input type="range" min="0" max={deck.duration} step="0.05" value={time}
              aria-label="Preview position" aria-valuetext={clock(time) + " of " + clock(deck.duration)}
              onChange={event => {
                deck.seek(event.target.valueAsNumber)
                setTime(deck.position)
              }} />
          </div>
          <div className={s.times}><span>{clock(time)}</span><span>{clock(deck.duration)}</span></div>
        </div>
      </div>
      <div className={s.versions}>
        {([0, 1] as const).map(i => (
          <button key={i} aria-pressed={i === version} onClick={() => {
            deck.select(i)
            setVersion(i)
          }}>
            <strong>{i ? "B" : "A"}</strong> {i ? "Mastered" : "Original"}
          </button>
        ))}
      </div>
    </section>
  )
}
