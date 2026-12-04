import { Layout, Txt } from "@revideo/2d";
import { createRef } from "@revideo/core";
import stats from "../stats.json";
import { C, FONT, labScene, length, reveal, title } from "../theme";

const items = [
  [`${Math.floor(stats.pullRequests / 10) * 10}+`, "small PRs, one concern each"],
  ["100%", "line coverage, both sides"],
  ["0", "merges on red CI"],
  [`${stats.papers}`, "papers through the pipeline"],
];

export default labScene("advantages", function* (view) {
  yield* title(view, "What Kiro bought us");
  const refs = items.map(() => createRef<Layout>());
  view.add(
    <Layout layout direction="row" gap={80} y={-40}>
      {items.map(([big, small], i) => (
        <Layout ref={refs[i]} direction="column" alignItems="center" gap={14} width={360} opacity={0}>
          <Txt text={big} fontSize={130} fill={C.green} fontFamily={FONT} fontWeight={700} shadowColor={C.green} shadowBlur={20} />
          <Txt text={small} fontSize={30} fill={C.text} fontFamily={FONT} textWrap width={340} textAlign="center" />
        </Layout>
      ))}
    </Layout>,
  );
  yield* reveal(refs.map((r) => r()), length("advantages") - 3);
});
