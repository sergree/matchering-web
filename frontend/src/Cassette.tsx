// Copyright (C) 2016-2027 Sergree
// GPLv3, see LICENSE for more details.

import { useRef, useState } from "react"
import type { CSSProperties } from "react"
import { Icon } from "./Icon"
import { count, isProfile } from "./status"
import type { Settings, Side } from "./api"
import { Advanced } from "./Advanced"
import s from "./Cassette.module.css"

export interface Track {
  key: string
  side: Side
  name: string
  file?: File
  id?: string
  referenceCount?: number
  error?: string
}

type Choose = (side: Side, files: File[], replace?: string) => void
type Actions = {
  choose: Choose
  remove: (key: string) => void
  settings: Settings
  configure: (settings: Settings) => void
}

interface Props {
  tracks: Track[]
  actions?: Actions
  spinning?: boolean
  locked?: boolean
}

const title = { mix: "Your mix", reference: "Reference" }
const hint = { mix: "The track to master", reference: "The sound you like" }
const audio = "audio/*,.wav,.flac,.mp3,.aif,.aiff,.ogg,.opus"
const sides = ["mix", "reference"] as const

export function Cassette({ tracks, actions, spinning, locked }: Props) {
  const [over, setOver] = useState<Side>()
  const input = useRef<HTMLInputElement>(null)
  const picker = useRef<{ side: Side; replace?: string }>({ side: "mix" })

  function browse(side: Side, replace?: string) {
    picker.current = { side, replace }
    const field = input.current!
    field.accept = side === "reference" ? audio + ",.mgprofile" : audio
    field.multiple = !replace || replace === profile?.key
    field.value = ""
    field.click()
  }

  const groups = {
    mix: tracks.filter(t => t.side === "mix"),
    reference: tracks.filter(t => t.side === "reference"),
  }
  const profile = groups.reference.find(isProfile)
  const rows = Math.max(groups.mix.length, groups.reference.length)

  function reel(side: Side) {
    const files = groups[side]
    const n = files.length
    const invalid = files.some(t => t.error)
    const busy = files.some(t => !t.id && !t.error)
    const right = side === "reference" ? profile : undefined
    const text = busy ? "Uploading..." : invalid ? "Check files"
      : right?.referenceCount ? "Profile · " + count(right.referenceCount, "track")
      : n ? count(n, "track") : hint[side]
    const icon = invalid ? "warning" : busy || !n ? "upload" : "check"

    return (
      <button key={side} type="button" className={s.side}
        data-drag={over === side} data-error={invalid} data-ready={n > 0 && !busy && !invalid}
        aria-label={title[side] + ". " + text + (actions ? right ? ". Replace profile" : ". Add tracks" : "")}
        disabled={!actions || locked} onClick={() => browse(side, right?.key)}
        onDragOver={event => {
          if (!actions || locked) return
          event.preventDefault()
          event.dataTransfer.dropEffect = "copy"
          setOver(side)
        }}
        onDragLeave={event => {
          if (!(event.relatedTarget instanceof Node && event.currentTarget.contains(event.relatedTarget))) {
            setOver(undefined)
          }
        }}
        onDrop={event => {
          event.preventDefault()
          setOver(undefined)
          if (!locked) actions?.choose(side, Array.from(event.dataTransfer.files))
        }}>
        <span className={s.label}>{title[side]}</span>
        <span className={s.hint}>{over === side ? "Drop here" : text}</span>
        <span className={s.hub} data-spin={busy || spinning}>
          <Icon name={over === side ? "plus" : icon} />
        </span>
      </button>
    )
  }

  return (
    <div className={s.deck} data-editable={!!actions}>
      <div className={s.cassette}>
        <div className={s.body}>
          <div className={s.shell}>
            <div className={s.panel}>
              <div className={s.screws} aria-hidden="true"><i /><i /><i /><i /></div>
              <div className={s.window} aria-hidden="true" />
              {sides.map(reel)}
            </div>
            <div className={s.base} aria-hidden="true" />
          </div>
          {actions && (
            <Advanced settings={actions.settings} change={actions.configure} locked={!!locked} />
          )}
        </div>
        {actions && (
          <div className={s.feedback} aria-hidden={!!rows}>
            <span className={s.pointer}>Drop one or more tracks on each side, or click to choose.</span>
            <span className={s.touch}>Tap either reel to add one or more tracks.</span>
          </div>
        )}
      </div>
      {actions && (
        <>
          <input hidden ref={input} type="file" multiple accept={audio}
            onChange={event => {
              const { side, replace } = picker.current
              actions.choose(side, Array.from(event.target.files ?? []), replace)
            }} />
          <div className={s.lists} inert={locked || !rows} style={{ "--rows": rows } as CSSProperties}>
            {sides.map(side => (
              <section key={side} aria-label={side === "mix" ? "Mixes" : "References"}>
                <ul>
                  {groups[side].map(track => (
                    <li key={track.key}>
                      <button className={s.file} title={"Replace " + track.name}
                        aria-label={"Replace " + track.name} onClick={() => browse(side, track.key)}>
                        <bdi>{track.name}</bdi>
                        {!track.id && !track.error && <span className={s.loading} />}
                      </button>
                      <button className={s.remove} aria-label={"Remove " + track.name} onClick={() => actions.remove(track.key)}>
                        <Icon name="close" />
                      </button>
                      {track.error && (
                        <span role="alert" className={s.error}>{track.error}{" "}
                          <button onClick={() => browse(side, track.key)}>Replace</button>
                        </span>
                      )}
                    </li>
                  ))}
                </ul>
                {side === "reference" && profile ? (
                  <button className={s.add} onClick={() => browse(side, profile.key)}>Replace profile</button>
                ) : (
                  <button className={s.add} onClick={() => browse(side)}><Icon name="plus" />Add {side}</button>
                )}
              </section>
            ))}
          </div>
        </>
      )}
    </div>
  )
}
