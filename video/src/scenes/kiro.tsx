import { Layout } from "@revideo/2d";
import { card, labScene, length, reveal, title } from "../theme";

// How Kiro built Paperstein. The custom agent is part of how Kiro *runs* it (engine scene).
const items = [
  ["Specs", "EARS requirements, design, tasks. One task, one PR"],
  ["Steering", "Six files: stack, layout, standards, workflow"],
  ["Hook", "Blocks --admin merges"],
  ["Sub-agents", "Parallel PRs in separate git worktrees"],
];

export default labScene("kiro", function* (view) {
  yield* title(view, "Built with Kiro");
  const cards = items.map(([a, b]) => card(a, b));
  view.add(
    <Layout layout direction="row" wrap="wrap" gap={40} width={1680} justifyContent="center" y={-20}>
      {cards.map((c) => c.node)}
    </Layout>,
  );
  yield* reveal(cards.map((c) => c.ref()), length("kiro") - 3);
});
