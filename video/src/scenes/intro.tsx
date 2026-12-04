import { Line, Txt } from "@revideo/2d";
import { all, createRef, waitFor } from "@revideo/core";
import { C, FONT, labScene, length, lightning } from "../theme";

export default labScene("intro", function* (view) {
  const t = createRef<Txt>();
  const s = createRef<Txt>();
  const seam = createRef<Line>();
  view.add(
    <Txt ref={t} text="Paperstein 🧟" fontSize={180} fill={C.green} fontFamily={FONT} fontWeight={700} opacity={0} y={-110} shadowColor={C.green} shadowBlur={40} />,
  );
  view.add(
    <Line ref={seam} points={[[-640, 0], [640, 0]]} stroke={C.seam} lineWidth={6} lineDash={[24, 14]} end={0} />,
  );
  view.add(
    <Txt ref={s} text="Bring research code back from the dead" fontSize={58} fill={C.amber} fontFamily={FONT} fontStyle="italic" opacity={0} y={80} />,
  );
  yield* waitFor(0.6);
  yield* all(t().opacity(1, 0.2), lightning(view));
  yield* seam().end(1, 1);
  yield* s().opacity(1, 0.8);
  yield* waitFor(2.5);
  yield* lightning(view);
  yield* waitFor(Math.max(length("intro") - 6, 0));
});
