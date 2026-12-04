import { Layout, Txt, makeScene2D } from "@revideo/2d";
import { createRef } from "@revideo/core";
import { C, FONT, MONO, frame, reveal, title } from "../theme";

const lines = [
  "$ wget https://drive.google.com/…/train.csv   →  404 Not Found",
  "$ pip install -r requirements.txt   →  No such file",
  "$ python train.py   →  ModuleNotFoundError: No module named 'torch_old'",
  "$ ls   →  final_v2_REAL.py  old_main_DONT_USE.py  notebook (1).ipynb",
  "paper says 91.5%.  you got  ???",
];

export default makeScene2D("problem", function* (view) {
  frame(view, "problem");
  const h = createRef<Txt>();
  view.add(<Txt ref={h} text="Research code, as found" y={-380} fontSize={72} fill={C.red} fontFamily={FONT} fontWeight={700} />);
  const refs = lines.map(() => createRef<Txt>());
  view.add(
    <Layout direction="column" gap={36} y={-60} alignItems="start" layout>
      {lines.map((l, i) => (
        <Txt ref={refs[i]} text={l} fontSize={36} fill={i === lines.length - 1 ? C.amber : C.text} fontFamily={MONO} opacity={0} />
      ))}
    </Layout>,
  );
  yield* reveal("problem", refs.map((r) => r()));
});
