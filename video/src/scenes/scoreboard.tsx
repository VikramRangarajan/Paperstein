import { Layout, Txt } from "@revideo/2d";
import { createRef } from "@revideo/core";
import results from "../results.json";
import { C, FONT, MONO, labScene, length, reveal, title } from "../theme";

export default labScene("scoreboard", function* (view) {
  yield* title(view, "The test bed");
  const rows = results.slice(0, 14);
  const refs = rows.map(() => createRef<Layout>());
  const cols = rows.length > 7 ? 2 : 1;
  view.add(
    <Layout layout direction="row" wrap="wrap" columnGap={80} rowGap={22} width={cols === 2 ? 1700 : 900} y={-20} justifyContent="center">
      {rows.map((r, i) => {
        const ok = r.status === "completed" && r.reproduced === r.total && r.total > 0;
        const color = r.status === "rejected" ? C.amber : ok ? C.green : C.red;
        const label = r.status === "rejected" ? "too big to raise" : `${r.reproduced}/${r.total} reproduced`;
        return (
          <Layout ref={refs[i]} direction="row" width={800} justifyContent="space-between" opacity={0}>
            <Txt text={r.name.length > 26 ? `${r.name.slice(0, 25)}…` : r.name} fontSize={34} fill={C.text} fontFamily={FONT} />
            <Txt text={label} fontSize={30} fill={color} fontFamily={MONO} />
          </Layout>
        );
      })}
    </Layout>,
  );
  yield* reveal(refs.map((r) => r()), length("scoreboard") - 3);
});
