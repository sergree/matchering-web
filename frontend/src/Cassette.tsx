// Copyright (C) 2016-2027 Sergree
// GPLv3, see LICENSE for more details.

import { useRef, useState } from "react"
import type { CSSProperties, ReactNode } from "react"
import { Icon } from "./Icon"
import { count, isProfile } from "./status"
import type { Settings, Side } from "./api"
import { Advanced } from "./Advanced"
import s from "./Cassette.module.css"
import app from "./App.module.css"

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
  mode?: {
    formats: string
    hint: string
    max: Record<Side, number>
    onFull: () => void
    capacity: Record<Side, ReactNode>
  }
}

const title = { mix: "Your mix", reference: "Reference" }
const hint = { mix: "The track to master", reference: "The sound you like" }
const audio = "audio/*,.wav,.flac,.mp3,.aif,.aiff,.ogg,.opus"
const sides = ["mix", "reference"] as const

type SetupProps = Props & { subtitle: ReactNode; notice?: ReactNode; children: ReactNode; afterActions?: ReactNode }

export function Setup({ subtitle, notice, children, afterActions, ...deck }: SetupProps) {
  return (
    <>
      <p className={app.subtitle} role="status">{subtitle}</p>
      <Cassette {...deck} />
      {notice && <p className={app.problem} role="alert">{notice}</p>}
      <div className={app.actions}>{children}</div>
      {afterActions}
    </>
  )
}

export function Cassette({ tracks, actions, spinning, locked, mode }: Props) {
  const [over, setOver] = useState<Side>()
  const input = useRef<HTMLInputElement>(null)
  const picker = useRef<{ side: Side; replace?: string }>({ side: "mix" })

  function browse(side: Side, replace?: string) {
    picker.current = { side, replace }
    const field = input.current!
    field.accept = (mode?.formats ?? audio) + (side === "reference" ? ",.mgprofile" : "")
    field.multiple = mode?.max[side] !== 1 && (!replace || replace === profile?.key)
    field.value = ""
    field.click()
  }

  const groups = {
    mix: tracks.filter(t => t.side === "mix"),
    reference: tracks.filter(t => t.side === "reference"),
  }
  const profile = groups.reference.find(isProfile)
  const rows = Math.max(groups.mix.length, groups.reference.length)

  function full(side: Side) {
    return mode && groups[side].length >= mode.max[side]
  }

  function reel(side: Side) {
    const files = groups[side]
    const n = files.length
    const invalid = files.some(t => t.error)
    const busy = files.some(t => !t.id && !t.error)
    const right = side === "reference" ? profile : undefined
    const text = busy ? mode ? "Checking…" : "Uploading..." : invalid ? "Check files"
      : right?.referenceCount ? "Profile · " + count(right.referenceCount, "track")
      : n ? count(n, "track") : hint[side]
    const replace = right ?? (full(side) && n === 1 ? files[0] : undefined)
    const atLimit = mode && !replace && full(side)
    const action = right ? "Replace profile" : replace ? "Replace file" : atLimit ? "Reference limit reached" : "Add tracks"
    const icon = invalid ? "warning" : busy || !n ? "upload" : "check"

    return (
      <button key={side} type="button" className={s.side}
        data-drag={over === side} data-error={invalid} data-ready={n > 0 && !busy && !invalid}
        aria-label={title[side] + ". " + text + (actions ? ". " + action : "")}
        disabled={!actions || locked} onClick={() => atLimit ? mode.onFull() : browse(side, replace?.key)}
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
            {mode ? <span>{mode.hint}</span> : <>
              <span className={s.pointer}>Drop one or more tracks on each side, or click to choose.</span>
              <span className={s.touch}>Tap either reel to add one or more tracks.</span>
            </>}
          </div>
        )}
      </div>
      {actions && (
        <>
          <input hidden ref={input} type="file" accept={mode?.formats ?? audio}
            onChange={event => {
              const { side, replace } = picker.current
              actions.choose(side, Array.from(event.target.files ?? []), replace)
              event.currentTarget.value = ""
            }} />
          <div className={s.lists} data-limited={!!mode} inert={locked || !rows} style={{ "--rows": rows } as CSSProperties}>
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
                <div className={s.controls} inert={mode && !groups[side].length}>
                  {side === "reference" && profile ? (
                    <button className={s.add} onClick={() => browse(side, profile.key)}>Replace profile</button>
                  ) : mode?.max[side] !== 1 && (
                    <button className={s.add} onClick={() => browse(side)} inert={full(side)}>
                      <Icon name="plus" />Add {side}
                    </button>
                  )}
                  {mode && <span className={s.capacity} inert={!full(side)}>{mode.capacity[side]}</span>}
                </div>
              </section>
            ))}
          </div>
        </>
      )}
    </div>
  )
}
