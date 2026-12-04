import { execFileSync } from "node:child_process";
import { existsSync, writeFileSync } from "node:fs";
import { script } from "../src/script.ts";

// A recording already in place is kept, so a human voice-over survives re-running this script.
const force = process.argv.includes("--force");
const durations: Record<string, number> = {};
for (const { id, text } of script) {
  const wav = `public/audio/${id}.wav`;
  if (force || !existsSync(wav)) {
    const aiff = `/tmp/paperstein-${id}.aiff`;
    execFileSync("say", ["-v", "Daniel", "-r", "170", "-o", aiff, text]);
    execFileSync("ffmpeg", ["-y", "-loglevel", "error", "-i", aiff, "-ar", "44100", wav]);
  }
  const out = execFileSync("ffprobe", [
    "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", wav,
  ]).toString();
  durations[id] = Math.round((Number.parseFloat(out) + 0.8) * 100) / 100;
}
writeFileSync("src/durations.json", `${JSON.stringify(durations, null, 2)}\n`);
console.log(durations);
