// Builds the narration clips in public/audio/<id>.wav and writes their lengths to
// src/durations.json (clip length + 0.8 s), which sets each scene's length.
//
//   npm run narration                      # keep existing clips, generate missing ones with `say`
//   npm run narration -- --force           # regenerate every clip with `say`
//   npm run narration -- --import <folder> # use your recordings: <folder>/<id>.<ext> for each scene
//
// Imported recordings (any format ffmpeg reads, e.g. Voice Memos .m4a) are converted to
// 44.1 kHz mono, have leading/trailing silence trimmed to a short pause, and are
// loudness-normalized so every scene sounds equally loud.
import { execFileSync } from "node:child_process";
import { existsSync, readdirSync, writeFileSync } from "node:fs";
import { join } from "node:path";
import ffmpeg from "@ffmpeg-installer/ffmpeg";
import ffprobe from "@ffprobe-installer/ffprobe";
import { script } from "../src/script.ts";

const args = process.argv.slice(2);
const force = args.includes("--force");
const importIndex = args.indexOf("--import");
const importDir = importIndex >= 0 ? args[importIndex + 1] : undefined;
if (importIndex >= 0 && !importDir) throw new Error("--import needs a folder");

const ff = (...a: string[]) => execFileSync(ffmpeg.path, ["-y", "-loglevel", "error", ...a]);
const cleanUp = [
  // Trim silence at the start, then (by reversing) at the end, leaving ~0.25 s of room.
  "silenceremove=start_periods=1:start_threshold=-45dB:start_silence=0.25",
  "areverse",
  "silenceremove=start_periods=1:start_threshold=-45dB:start_silence=0.25",
  "areverse",
  "loudnorm=I=-16:TP=-1.5:LRA=11",
].join(",");

function recordingFor(id: string): string | undefined {
  if (!importDir) return undefined;
  const match = readdirSync(importDir).find((f) => f.toLowerCase().replace(/\.[^.]+$/, "") === id);
  return match ? join(importDir, match) : undefined;
}

const missing: string[] = [];
const durations: Record<string, number> = {};
for (const { id, text } of script) {
  const wav = `public/audio/${id}.wav`;
  const recording = recordingFor(id);
  if (recording) {
    ff("-i", recording, "-af", cleanUp, "-ar", "44100", "-ac", "1", wav);
  } else if (importDir) {
    missing.push(id);
  } else if (force || !existsSync(wav)) {
    const aiff = `/tmp/paperstein-${id}.aiff`;
    execFileSync("say", ["-v", "Daniel", "-r", "170", "-o", aiff, text]);
    ff("-i", aiff, "-ar", "44100", wav);
  }
  const out = execFileSync(ffprobe.path, [
    "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", wav,
  ]).toString();
  durations[id] = Math.round((Number.parseFloat(out) + 0.8) * 100) / 100;
}
writeFileSync("src/durations.json", `${JSON.stringify(durations, null, 2)}\n`);
console.log(durations);
const total = Object.values(durations).reduce((a, b) => a + b, 0);
console.log(`total ${total.toFixed(1)} s${total > 180 ? "  (over the 3-minute limit!)" : ""}`);
if (missing.length > 0) console.log(`no recording found for: ${missing.join(", ")} (kept the existing clip)`);
