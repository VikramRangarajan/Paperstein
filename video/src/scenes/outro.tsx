import { Txt } from "@revideo/2d";
import { all, createRef, waitFor } from "@revideo/core";
import { C, FONT, bolt, labScene, length, neonOn } from "../theme";

export default labScene("outro", function* (view) {
  const t = createRef<Txt>();
  const s = createRef<Txt>();
  view.add(<Txt ref={t} text="It's alive! 🧟" fontSize={170} fill={C.green} fontFamily={FONT} fontWeight={700} opacity={0} y={-100} shadowColor={C.green} shadowBlur={40} />);
  view.add(<Txt ref={s} text="github.com/VikramRangarajan/Paperstein" fontSize={48} fill={C.text} fontFamily={FONT} opacity={0} y={70} />);
  yield* waitFor(0.4);
  yield* all(bolt(view, [0, -170], 47), neonOn(t()));
  yield* s().opacity(1, 0.8);
  yield* waitFor(Math.max(length("outro") - 2.9, 0));
});
