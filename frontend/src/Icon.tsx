// Copyright (C) 2016-2027 Sergree
// GPLv3, see LICENSE for more details.

const paths = {
  upload: "M12 16V3m-7 7 7-7 7 7M3 16v3a2 2 0 0 0 2 2h14a2 2 0 0 0 2-2v-3",
  download: "M12 2v14m-6-6 6 6 6-6M3 17v2a2 2 0 0 0 2 2h14a2 2 0 0 0 2-2v-2",
  plus: "M4 12h16M12 4v16",
  check: "m4 12 6 6 10-12",
  refresh: "M20 5v5h-5M4 19v-5h5M4.6 9a8 8 0 0 1 15.1.6M19.4 15a8 8 0 0 1-15.1-.6",
  close: "M5 5l14 14M5 19 19 5",
  arrow: "M3 12h18m-7-7 7 7-7 7",
  help: "M22 12a10 10 0 1 1-20 0 10 10 0 1 1 20 0M9 9a3 3 0 1 1 5 2c-1 .9-2 1-2 3m0 3v.15",
  star: "m12 2 3 6.7 7 1-5 5 1.3 7-6.3-3.4-6.3 3.4 1.3-7-5-5 7-1Z",
  sliders: "M3 6h3m4 0h11M3 12h11m4 0h3M3 18h5m4 0h9M6 4v4h4V4ZM14 10v4h4v-4ZM8 16v4h4v-4Z",
  graph: "M3 18v-5l4-1 3-7 4 14 3-9 4-2",
  down: "m6 9 6 6 6-6",
  play: "M7 4v16l13-8Z",
  pause: "M6 4h3v16H6zM15 4h3v16h-3z",
  warning: "M12 4v10m0 5v.1",
  notice: "M22 12a10 10 0 1 1-20 0 10 10 0 1 1 20 0M12 7v6m0 4v.1",
  info: "M22 12a10 10 0 1 1-20 0 10 10 0 1 1 20 0M12 7v.1m0 4V17",
}

export function Icon({ name }: { name: keyof typeof paths }) {
  return (
    <svg aria-hidden="true" width="1.15em" height="1.15em" viewBox="0 0 24 24"
      fill={name === "play" || name === "pause" ? "currentColor" : "none"}
      stroke="currentColor" strokeWidth="1.9" strokeLinecap="round" strokeLinejoin="round">
      <path d={paths[name]} />
    </svg>
  )
}
