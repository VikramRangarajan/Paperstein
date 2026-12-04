import { labScene, length, screenshot } from "../theme";

export default labScene("knowledge", function* (view) {
  yield* screenshot(view, "/img/kb.png", length("knowledge") - 0.5, 1, 1.15);
});
