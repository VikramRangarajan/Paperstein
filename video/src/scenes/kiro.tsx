import { Layout, Txt, makeScene2D } from "@revideo/2d";
import { createRef } from "@revideo/core";
import { C, FONT, card, frame, reveal } from "../theme";

const items = [
  ["Specs", "EARS requirements, design, tasks. One task, one PR"],
  ["Steering", "Six files: stack, layout, standards, workflow"],
  ["Hook", "Blocks any command containing --admin"],
  ["Custom agent", "paperstein.json: prompt, tools, shell rules"],
  ["Sub-agents", "Parallel PRs in separate git worktrees"],
];

export default makeScene2D("kiro", function* (view) {
  frame(view, "kiro");
  const h = createRef<Txt>();
  view.add(<Txt ref={h} text="Built with Kiro" y={-380} fontSize={72} fill={C.green} fontFamily={FONT} fontWeight={700} />);
  const cards = items.map(([a, b]) => card(a, b));
  view.add(
    <Layout layout direction="row" wrap="wrap" gap={40} width={1640} justifyContent="center" y={-60}>
      {cards.map((c) => c.node)}
    </Layout>,
  );
  yield* reveal("kiro", cards.map((c) => c.ref()));
});
