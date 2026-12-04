# Kiroween demo video (Revideo)

Programmatic video: scenes in `src/scenes/`, narration text in `src/script.ts`.

```bash
npm install
npm run narration   # macOS `say` voice-over -> public/audio/*.wav, scene lengths -> src/durations.json
npm run render      # renders out/paperstein.mp4, then muxes narration -> out/paperstein-final.mp4
```

Needs `ffmpeg` and a Chromium that Puppeteer can find. The video has on-screen subtitles, so it
also works without sound.

**To use your own voice:** record each line of `src/script.ts` to `public/audio/<id>.wav`
(same file names), run `npm run narration` (keeps existing files and re-measures lengths), then
`npm run render`. Update `src/stats.json` (PR and paper counts) before the final render.
