import { Txt, makeScene2D } from "@revideo/2d";
import { createRef, waitFor } from "@revideo/core";
import { C, FONT, frame, length } from "../theme";

export default makeScene2D("intro", function* (view) {
  frame(view, "intro");
  const t = createRef<Txt>();
  const s = createRef<Txt>();
  view.add(
    <Txt ref={t} text="Paperstein 🧟" fontSize={170} fill={C.green} fontFamily={FONT} fontWeight={700} opacity={0} y={-120} />,
  );
  view.add(
    <Txt ref={s} text="Bring research code back from the dead" fontSize={56} fill={C.text} fontFamily={FONT} opacity={0} y={40} />,
  );
  yield* t().opacity(1, 1.2);
  yield* s().opacity(1, 1);
  yield* waitFor(length("intro") - 2.2);
});
