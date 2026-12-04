import { Layout, Txt } from "@revideo/2d";
import { createRef } from "@revideo/core";
import { C, MONO, labScene, length, reveal, title } from "../theme";

const lines = [
  "$ wget https://drive.google.com/…/train.csv   →  404 Not Found",
  "$ pip install -r requirements.txt   →  No such file",
  "$ python train.py   →  ModuleNotFoundError: No module named 'tensorflow.contrib'",
  "$ ls   →  final_v2_REAL.py  old_main_DONT_USE.py  notebook (1).ipynb",
  "paper says 81.5%.   you got   ???",
];

export default labScene("problem", function* (view) {
  yield* title(view, "Research code, as found", C.red);
  const refs = lines.map(() => createRef<Txt>());
  view.add(
    <Layout direction="column" gap={40} y={-40} alignItems="start" layout>
      {lines.map((l, i) => (
        <Txt ref={refs[i]} text={l} fontSize={36} fill={i === lines.length - 1 ? C.amber : C.text} fontFamily={MONO} opacity={0} />
      ))}
    </Layout>,
  );
  yield* reveal(refs.map((r) => r()), length("problem") - 3);
});
