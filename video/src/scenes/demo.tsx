import { labScene, length, screenshot } from "../theme";

export default labScene("demo", function* (view) {
  const third = (length("demo") - 0.5) / 3;
  yield* screenshot(view, "/img/feed.png", third, 1, 1.06);
  yield* screenshot(view, "/img/project-top.png", third, 1, 1.08);
  yield* screenshot(view, "/img/results.png", third, 1, 1.05, -30, "contain");
});
