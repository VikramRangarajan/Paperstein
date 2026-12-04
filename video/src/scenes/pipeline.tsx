import { Layout } from "@revideo/2d";
import { card, labScene, length, reveal, title } from "../theme";

const steps = [
  ["1 · Submit", "a paper and its repo"],
  ["2 · Analyze", "the agent reads the paper"],
  ["3 · Fork", "into the Paperstein org, original untouched"],
  ["4 · Fix", "deps, entry point, docs, dead data links"],
  ["5 · Run", "baseline and fixed runs on Slurm"],
  ["6 · Verdict", "reproduced or not, per experiment"],
];

export default labScene("pipeline", function* (view) {
  yield* title(view, "The stitching, automated");
  const cards = steps.map(([a, b]) => card(a, b));
  view.add(
    <Layout layout direction="row" wrap="wrap" gap={40} width={1680} justifyContent="center" y={-20}>
      {cards.map((c) => c.node)}
    </Layout>,
  );
  yield* reveal(cards.map((c) => c.ref()), length("pipeline") - 3);
});
