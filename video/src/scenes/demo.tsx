import { caption, labScene, length, screenshot } from "../theme";

// Each screenshot stays up for its part of the narration, using the same
// sentence timing as the subtitles (time shared by sentence length).
const sentences = caption("demo").match(/[^.!?]+[.!?]+/g) ?? [caption("demo")];
const chars = sentences.reduce((n, s) => n + s.length, 0);
const share = (from: number, to: number) =>
  ((length("demo") - 0.8) * sentences.slice(from, to).reduce((n, s) => n + s.length, 0)) / chars;

export default labScene("demo", function* (view) {
  // "Here is the lab. The home feed lists every public reproduction."
  yield* screenshot(view, "/img/feed.png", share(0, 2), 1, 1.06);
  // "A project page shows the agent's fixes, and the paper's numbers..."
  yield* screenshot(view, "/img/project-top.png", share(2, 3), 1, 1.08);
  // "For GCN, ... would not even install. The agent ported it, and matched all three datasets."
  yield* screenshot(view, "/img/results.png", share(3, sentences.length), 1, 1.05, -30, "contain");
});
