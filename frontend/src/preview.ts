// Copyright (C) 2016-2027 Sergree
// GPLv3, see LICENSE for more details.

export type Version = 0 | 1
export type Pair = [AudioBuffer, AudioBuffer]

export async function loadPair(original: string, master: string, signal: AbortSignal): Promise<Pair> {
  const decoder = new OfflineAudioContext(2, 1, 44100)
  async function decode(url: string) {
    const response = await fetch(url, { signal, cache: "no-store" })
    if (!response.ok) throw new Error("Preview unavailable")
    return decoder.decodeAudioData(await response.arrayBuffer())
  }
  return Promise.all([decode(original), decode(master)])
}

export function peaks(audio: AudioBuffer, columns: number) {
  const result = Array<number>(columns).fill(0)
  for (let channel = 0; channel < audio.numberOfChannels; channel++) {
    const samples = audio.getChannelData(channel)
    for (let i = 0; i < columns; i++) {
      const end = Math.floor((i + 1) * samples.length / columns)
      for (let j = Math.floor(i * samples.length / columns); j < end; j++) {
        result[i] = Math.max(result[i], Math.abs(samples[j]))
      }
    }
  }
  return result
}

const fade = 0.015

export class Deck {
  private context?: AudioContext
  private voices: { source: AudioBufferSourceNode; gain: AudioParam }[] = []
  private offset = 0
  private startTime = 0
  private buffers: Pair
  private version: Version = 1
  readonly duration: number

  constructor(buffers: Pair) {
    this.buffers = buffers
    this.duration = Math.min(buffers[0].duration, buffers[1].duration)
  }

  get position() {
    if (!this.voices.length || !this.context) return this.offset
    return (this.offset + Math.max(0, this.context.currentTime - this.startTime)) % this.duration
  }

  async play() {
    this.context ??= new AudioContext()
    const ctx = this.context
    await ctx.resume()
    if (ctx === this.context && !this.voices.length) this.start(ctx)
  }

  private start(ctx: AudioContext) {
    // Both loops share the same clock, start time, offset and end point
    this.startTime = ctx.currentTime + 0.012
    this.voices = this.buffers.map((buffer, i) => {
      const source = ctx.createBufferSource()
      source.buffer = buffer
      source.loop = true
      source.loopEnd = this.duration
      const output = ctx.createGain()
      source.connect(output).connect(ctx.destination)
      const gain = output.gain
      gain.value = 0
      gain.setValueAtTime(0, this.startTime)
      gain.linearRampToValueAtTime(i === this.version ? 1 : 0, this.startTime + fade)
      source.start(this.startTime, this.offset)
      return { source, gain }
    })
  }

  private fadeTo(version?: Version) {
    if (!this.context) return
    const now = this.context.currentTime
    this.voices.forEach(({ source, gain }, i) => {
      const current = gain.value
      gain.cancelScheduledValues(now)
      gain.setValueAtTime(current, now)
      gain.linearRampToValueAtTime(i === version ? 1 : 0, now + fade)
      if (version === undefined) source.stop(now + fade)
    })
  }

  select(version: Version) {
    this.version = version
    this.fadeTo(version)
  }

  pause() {
    this.offset = this.position
    this.fadeTo()
    this.voices = []
  }

  seek(time: number) {
    const playing = this.voices.length > 0
    this.pause()
    this.offset = Math.max(0, Math.min(time, this.duration - 0.001))
    if (playing && this.context) this.start(this.context)
  }

  dispose() {
    this.pause()
    const old = this.context
    this.context = undefined
    if (old) window.setTimeout(() => void old.close(), 50)
  }
}
