// Copyright (C) 2016-2027 Sergree
// GPLv3, see LICENSE for more details.

const paths = {
  upload: "M12 16V3m-7 7 7-7 7 7M3 16v3a2 2 0 0 0 2 2h14a2 2 0 0 0 2-2v-3",
  download: "M12 2v14m-6-6 6 6 6-6M3 17v2a2 2 0 0 0 2 2h14a2 2 0 0 0 2-2v-2",
  plus: "M4 12h16M12 4v16",
  check: "m4 12 6 6 10-12",
  close: "M5 5l14 14M5 19 19 5",
  arrow: "M3 12h18m-7-7 7 7-7 7",
  help: "M22 12a10 10 0 1 1-20 0 10 10 0 1 1 20 0M9 9a3 3 0 1 1 5 2c-1 .9-2 1-2 3m0 3v.15",
  star: "m12 2 3 6.7 7 1-5 5 1.3 7-6.3-3.4-6.3 3.4 1.3-7-5-5 7-1Z",
  down: "m6 9 6 6 6-6",
  play: "M7 4v16l13-8Z",
  pause: "M6 4h3v16H6zM15 4h3v16h-3z",
  warning: "M12 4v10m0 5v.1",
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
