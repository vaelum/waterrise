import { useEffect, useState } from "react";

// A bucket filling with water under a tap, and a horse that drinks it dry,
// drawn in ASCII and advanced by a timer.
const ROWS = 4;   // rows of water the bucket holds
const WIDTH = 15; // inner width of the bucket's top row

// The horse, drawn in the scene's own columns; spaces are see-through.
const HEAD_UP = [
  "              ,~~.",
  "             / o  \\",
  "            (_.-.  `-.__________________",
  "                 \\   \\                  `\\",
  "                  \\  |                   |\\",
  "                   \\ |  ____________    /  ~",
  "                    ||  |           |  |",
  "                    ||  |           |  |",
  "                    \"\"  \"           \"  \"",
];
const HEAD_DOWN = [
  "",
  "",
  "                     .__________________",
  "          ,~~.______/ |                 `\\",
  "         / o  ______  |                   |\\",
  "        (_.-'      \\ |  ____________    /  ~",
  "                    ||  |           |  |",
  "                    ||  |           |  |",
  "                    \"\"  \"           \"  \"",
];

// ticks of each part of the loop
const FILL = ROWS * 4, WAIT = 4, DRINK = ROWS * 6, REST = 4;

function bucket(level, pouring, tick) {
  const drop = tick % 2 ? ":" : "'";
  const lines = [
    "      __[]__",
    "      '-..-'",
    pouring ? `        ${drop}` : "",
    pouring ? `        ${drop === ":" ? "'" : ":"}` : "",
  ];
  for (let r = 0; r < ROWS; r++) {
    const inner = WIDTH - 2 * r;
    const depth = ROWS - r; // 1 at the bottom row
    let fill = " ".repeat(inner);
    if (depth < level) fill = "=".repeat(inner);
    else if (depth === level) fill = (tick % 2 ? "~-" : "-~").repeat(inner).slice(0, inner);
    lines.push(" ".repeat(r + 1) + "\\" + fill + "/");
  }
  lines.push(" ".repeat(ROWS + 1) + "'" + "-".repeat(WIDTH - 2 * ROWS) + "'");
  return lines;
}

function overlay(base, picture) {
  return base.map((line, i) => {
    const pic = picture[i] || "";
    const cells = line.padEnd(pic.length).split("");
    for (let j = 0; j < pic.length; j++) if (pic[j] !== " ") cells[j] = pic[j];
    return cells.join("").trimEnd();
  });
}

function scene(tick) {
  const t = tick % (FILL + WAIT + DRINK + REST);
  let level, pouring = false, drinking = false;
  if (t < FILL) { level = Math.floor(t / 4); pouring = true; }
  else if (t < FILL + WAIT) level = ROWS;
  else if (t < FILL + WAIT + DRINK) { level = ROWS - Math.floor((t - FILL - WAIT) / 6); drinking = true; }
  else level = 0;
  let horse = drinking ? HEAD_DOWN : HEAD_UP;
  if (tick % 3 === 0) horse = horse.map((l) => l.replace(/~$/, "/")); // a flick of the tail
  return { text: overlay(bucket(level, pouring, tick), horse).join("\n"), level, drinking };
}

export function BucketArt() {
  const [tick, setTick] = useState(0);
  useEffect(() => {
    const id = setInterval(() => setTick((t) => t + 1), 350);
    return () => clearInterval(id);
  }, []);
  const { text, level, drinking } = scene(tick);
  return (
    <pre id="bucket-art"
      aria-label={`A bucket, ${level} of ${ROWS} rows full; a horse ${drinking ? "drinks from it" : "waits"}`}
      style={{ fontFamily: "monospace", lineHeight: 1.1, margin: "0.5em 0" }}>
      {text}
    </pre>
  );
}
