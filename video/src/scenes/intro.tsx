import { Line, Txt } from "@revideo/2d";
import { all, createRef, waitFor } from "@revideo/core";
import { C, FONT, bolt, labScene, length, neonOn } from "../theme";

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
  yield* waitFor(0.5);
  // The first bolt strikes the title and switches it on.
  yield* all(bolt(view, [-430, -170], 11), neonOn(t()));
  yield* waitFor(0.3);
  yield* bolt(view, [470, -160], 29);
  yield* seam().end(1, 0.9);
  yield* s().opacity(1, 0.8);
  yield* waitFor(Math.max(length("intro") - 5.2, 0));
});
