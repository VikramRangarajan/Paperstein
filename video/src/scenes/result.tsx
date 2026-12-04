import { Img, Layout, Txt, makeScene2D } from "@revideo/2d";
import { createRef } from "@revideo/core";
import { C, FONT, MONO, frame, reveal } from "../theme";

const rows = [
  ["AG News accuracy", "Paper", "Baseline", "Fixed"],
  ["fastText unigram", "91.5", "91.7", "91.5"],
  ["fastText bigram", "92.5", "92.4", "92.4"],
];

export default makeScene2D("result", function* (view) {
  frame(view, "result");
  view.add(<Txt text="fastText, reproduced" y={-380} fontSize={72} fill={C.green} fontFamily={FONT} fontWeight={700} />);
  const shot = createRef<Img>();
  view.add(<Img ref={shot} src="/img/results.png" width={900} x={-480} y={-60} opacity={0} radius={12} stroke={C.green} lineWidth={3} />);
  const refs = rows.map(() => createRef<Layout>());
  view.add(
    <Layout direction="column" gap={36} x={480} y={-60} layout>
      {rows.map((r, i) => (
        <Layout ref={refs[i]} direction="row" gap={30} opacity={0}>
          {r.map((c, j) => (
            <Txt text={c} width={j === 0 ? 300 : 120} fontSize={i === 0 ? 30 : 36} fill={i === 0 ? C.dim : j === 0 ? C.text : C.green} fontFamily={j === 0 ? FONT : MONO} />
          ))}
        </Layout>
      ))}
    </Layout>,
  );
  yield* reveal("result", [shot(), ...refs.map((r) => r())]);
});
