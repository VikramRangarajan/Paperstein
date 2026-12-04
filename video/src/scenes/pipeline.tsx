import { Layout, Txt, makeScene2D } from "@revideo/2d";
import { createRef } from "@revideo/core";
import { C, FONT, card, frame, reveal } from "../theme";

const steps = [
  ["1 · Submit", "a paper and its repo"],
  ["2 · Analyze", "the agent reads the paper"],
  ["3 · Fork", "into our GitHub org, original untouched"],
  ["4 · Fix", "deps, entry point, docs, data"],
  ["5 · Run", "experiments on a Slurm cluster"],
  ["6 · Verdict", "reproduced, or not, per experiment"],
];

export default makeScene2D("pipeline", function* (view) {
  frame(view, "pipeline");
  const h = createRef<Txt>();
  view.add(<Txt ref={h} text="The stitching, automated" y={-380} fontSize={72} fill={C.green} fontFamily={FONT} fontWeight={700} />);
  const cards = steps.map(([a, b]) => card(a, b));
  view.add(
    <Layout layout direction="row" wrap="wrap" gap={40} width={1640} justifyContent="center" y={-60}>
      {cards.map((c) => c.node)}
    </Layout>,
  );
  yield* reveal("pipeline", cards.map((c) => c.ref()));
});
