import { Txt, makeScene2D } from "@revideo/2d";
import { createRef, waitFor } from "@revideo/core";
import { C, FONT, frame, length } from "../theme";

export default makeScene2D("outro", function* (view) {
  frame(view, "outro");
  const t = createRef<Txt>();
  const s = createRef<Txt>();
  view.add(<Txt ref={t} text="It's alive! 🧟" fontSize={160} fill={C.green} fontFamily={FONT} fontWeight={700} opacity={0} y={-100} />);
  view.add(<Txt ref={s} text="github.com/VikramRangarajan/Paperstein" fontSize={48} fill={C.text} fontFamily={FONT} opacity={0} y={60} />);
  yield* t().opacity(1, 1);
  yield* s().opacity(1, 0.8);
  yield* waitFor(length("outro") - 1.8);
});
