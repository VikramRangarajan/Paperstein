// Pads each narration clip to its scene length, joins them, and adds the result to the render.
import { execFileSync } from "node:child_process";
import { script } from "../src/script.ts";
import durations from "../src/durations.json" with { type: "json" };

const ff = (...args: string[]) => execFileSync("ffmpeg", ["-y", "-loglevel", "error", ...args]);
const padded = script.map(({ id }) => {
  const out = `/tmp/paperstein-pad-${id}.wav`;
  ff("-i", `public/audio/${id}.wav`, "-af", `apad=whole_dur=${(durations as Record<string, number>)[id]}`, "-ar", "44100", "-ac", "1", out);
  return out;
});
const inputs = padded.flatMap((p) => ["-i", p]);
ff(...inputs, "-filter_complex", `${padded.map((_, i) => `[${i}:a]`).join("")}concat=n=${padded.length}:v=0:a=1[a]`, "-map", "[a]", "out/narration.wav");
// The render carries its own silent audio track, so pick the narration explicitly.
ff("-i", "out/paperstein.mp4", "-i", "out/narration.wav", "-map", "0:v:0", "-map", "1:a:0", "-c:v", "copy", "-c:a", "aac", "-shortest", "out/paperstein-final.mp4");
console.log("wrote out/paperstein-final.mp4");
