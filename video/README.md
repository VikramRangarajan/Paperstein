# Kiroween demo video (Revideo)

A programmatic video: scenes in `src/scenes/`, narration in `src/script.ts`. Every number
in it (papers, experiments, PRs) comes from data files you can refresh, so the final
render needs no editing.

```bash
npm install
# 1. Refresh data from the running app (backend API and the web frontend):
PAPERSTEIN_API=http://localhost:8001 npm run results            # -> src/results.json
PAPERSTEIN_WEB=http://localhost:8080 PAPERSTEIN_PROJECT=<id> npm run screenshots   # -> public/img
#    and set the PR count in src/stats.json (gh pr list --state merged --limit 500 | wc -l)
# 2. Voice-over (macOS `say`); --force regenerates every clip after a script change:
npm run narration -- --force                                    # -> public/audio, src/durations.json
# 3. Render and add the audio:
npm run render                                                  # -> out/paperstein-final.mp4
```

Needs `ffmpeg`. Subtitles are drawn on screen, so the video also works muted.

**Your own voice.** Record each line of `src/script.ts` to `public/audio/<id>.wav` (same
names as the scene ids). Run `npm run narration` without `--force`: it keeps your files and
re-measures their lengths, so scenes stretch to fit. Then `npm run render`.
