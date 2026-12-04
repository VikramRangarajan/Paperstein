// Pads each narration clip to its scene length, joins them, and adds the result to the render.
// The video gets an old-film finish on the way: moving monochrome grain, a slight desaturation,
// a gentle exposure flicker, and a vignette. Dust, hairs and scratches are drawn in the scenes.
import { execFileSync } from "node:child_process";
import ffmpegPath from "@ffmpeg-installer/ffmpeg";
import { script } from "../src/script.ts";
import durations from "../src/durations.json" with { type: "json" };

const ff = (...args: string[]) => execFileSync(ffmpegPath.path, ["-y", "-loglevel", "error", ...args]);
const padded = script.map(({ id }) => {
  const out = `/tmp/paperstein-pad-${id}.wav`;
  ff("-i", `public/audio/${id}.wav`, "-af", `apad=whole_dur=${(durations as Record<string, number>)[id]}`, "-ar", "44100", "-ac", "1", out);
  return out;
});
const inputs = padded.flatMap((p) => ["-i", p]);
ff(...inputs, "-filter_complex", `${padded.map((_, i) => `[${i}:a]`).join("")}concat=n=${padded.length}:v=0:a=1[a]`, "-map", "[a]", "out/narration.wav");

const filmLook = [
  "format=yuv420p",
  "eq=saturation=0.82:contrast=1.06:brightness='0.012*sin(t*41)+0.008*sin(t*23)':eval=frame",
  "noise=c0s=11:c0f=t+u",
  "vignette=angle=PI/5",
].join(",");
// The render carries its own silent audio track, so pick the narration explicitly.
ff(
  "-i", "out/paperstein.mp4", "-i", "out/narration.wav",
  "-map", "0:v:0", "-map", "1:a:0",
  "-vf", filmLook, "-c:v", "libx264", "-preset", "medium", "-crf", "26", "-pix_fmt", "yuv420p",
  "-c:a", "aac", "-b:a", "160k", "-shortest", "out/paperstein-final.mp4",
);
console.log("wrote out/paperstein-final.mp4");
