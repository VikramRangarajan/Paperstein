import { Layout, Txt } from "@revideo/2d";
import { createRef } from "@revideo/core";
import results from "../results.json";

const MAX_NAME = 32;
import { C, FONT, MONO, labScene, length, reveal, title } from "../theme";

export default labScene("scoreboard", function* (view) {
  yield* title(view, "The test bed");
  const rows = results.papers;
  const refs = rows.map(() => createRef<Layout>());
  const cols = rows.length > 7 ? 2 : 1;
  view.add(
    <Layout layout direction="row" wrap="wrap" columnGap={80} rowGap={22} width={cols === 2 ? 1700 : 900} y={-20} justifyContent="start" alignContent="start">
      {rows.map((r, i) => {
        const ok = r.reproduced === r.total && r.total > 0;
        const color = ok ? C.green : r.reproduced > 0 ? C.amber : C.red;
        const label = `${r.reproduced}/${r.total} reproduced`;
        const name = r.displayName.length > MAX_NAME ? `${r.displayName.slice(0, MAX_NAME - 1)}…` : r.displayName;
        return (
          <Layout ref={refs[i]} direction="row" width={800} justifyContent="space-between" opacity={0}>
            <Txt text={name} fontSize={34} fill={C.text} fontFamily={FONT} />
            <Txt text={label} fontSize={30} fill={color} fontFamily={MONO} />
          </Layout>
        );
      })}
    </Layout>,
  );
  yield* reveal(refs.map((r) => r()), length("scoreboard") - 3);
});
