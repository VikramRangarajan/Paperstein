import { Layout, Txt, makeScene2D } from "@revideo/2d";
import { createRef } from "@revideo/core";
import { C, FONT, frame, reveal } from "../theme";
import stats from "../stats.json";

const items = [
  [`${stats.pullRequests}+`, "small PRs, one concern each"],
  ["100%", "test coverage, both sides"],
  ["0", "merges on red CI"],
  [`${stats.papers}`, "papers run through the pipeline"],
];

export default makeScene2D("advantages", function* (view) {
  frame(view, "advantages");
  view.add(<Txt text="What Kiro bought us" y={-380} fontSize={72} fill={C.green} fontFamily={FONT} fontWeight={700} />);
  const refs = items.map(() => createRef<Layout>());
  view.add(
    <Layout layout direction="row" gap={80} y={-80}>
      {items.map(([big, small], i) => (
        <Layout ref={refs[i]} direction="column" alignItems="center" gap={14} width={360} opacity={0}>
          <Txt text={big} fontSize={130} fill={C.green} fontFamily={FONT} fontWeight={700} />
          <Txt text={small} fontSize={30} fill={C.text} fontFamily={FONT} textWrap width={340} textAlign="center" />
        </Layout>
      ))}
    </Layout>,
  );
  yield* reveal("advantages", refs.map((r) => r()));
});
