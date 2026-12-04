import { Txt } from "@revideo/2d";
import { all, createRef, waitFor } from "@revideo/core";
import { C, FONT, labScene, length, lightning } from "../theme";

export default labScene("outro", function* (view) {
  const t = createRef<Txt>();
  const s = createRef<Txt>();
  view.add(<Txt ref={t} text="It's alive! 🧟" fontSize={170} fill={C.green} fontFamily={FONT} fontWeight={700} opacity={0} y={-100} shadowColor={C.green} shadowBlur={40} />);
  view.add(<Txt ref={s} text="github.com/VikramRangarajan/Paperstein" fontSize={48} fill={C.text} fontFamily={FONT} opacity={0} y={70} />);
  yield* waitFor(0.5);
  yield* all(t().opacity(1, 0.2), lightning(view));
  yield* s().opacity(1, 0.8);
  yield* waitFor(Math.max(length("outro") - 2.5, 0));
});
