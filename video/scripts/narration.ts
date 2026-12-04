// Builds the narration clips in public/audio/<id>.wav and writes their lengths to
// src/durations.json (clip length + 0.8 s), which sets each scene's length.
//
//   npm run narration                      # keep existing clips, generate missing ones with `say`
//   npm run narration -- --force           # regenerate every clip with `say`
//   npm run narration -- --import <folder> # use your recordings: <folder>/<id>.<ext> for each scene
//
// Imported recordings (any format ffmpeg reads, e.g. Voice Memos .m4a) are converted to
// 44.1 kHz mono, have leading/trailing silence trimmed to a short pause, and are
// brought to the same loudness (-16 LUFS) so every scene sounds equally loud.
import { execFileSync, spawnSync } from "node:child_process";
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
// Trim silence at the start, then (by reversing) at the end, leaving ~0.25 s of room.
const trim = [
  "silenceremove=start_periods=1:start_threshold=-45dB:start_silence=0.25",
  "areverse",
  "silenceremove=start_periods=1:start_threshold=-45dB:start_silence=0.25",
  "areverse",
].join(",");
const TARGET_LUFS = -16;
const PEAK_CEILING = -1.5;

/** Trim a recording and bring it to TARGET_LUFS with one fixed gain (works for short clips too). */
function importRecording(src: string, wav: string): void {
  const trimmed = `/tmp/paperstein-trimmed-${Date.now()}.wav`;
  ff("-i", src, "-af", trim, "-ar", "44100", "-ac", "1", trimmed);
  // Measure, then apply a linear gain capped so the true peak stays under the ceiling.
  // (Single-pass loudnorm turns short clips down instead of up.)
  const stats = measure(trimmed);
  const gain = Math.min(TARGET_LUFS - stats.integrated, PEAK_CEILING - stats.truePeak);
  ff("-i", trimmed, "-af", `volume=${gain.toFixed(2)}dB`, "-ar", "44100", "-ac", "1", wav);
}

function measure(file: string): { integrated: number; truePeak: number } {
  const result = spawnSync(ffmpeg.path, [
    "-hide_banner", "-i", file, "-af", "loudnorm=print_format=json", "-f", "null", "-",
  ]);
  const text = result.stderr.toString();
  const json = JSON.parse(text.slice(text.lastIndexOf("{"), text.lastIndexOf("}") + 1));
  return { integrated: Number(json.input_i), truePeak: Number(json.input_tp) };
}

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
    importRecording(recording, wav);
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
