import { Layout, Txt, makeScene2D } from "@revideo/2d";
import { createRef } from "@revideo/core";
import { C, FONT, MONO, card, frame, reveal } from "../theme";

const tools = ["write_analysis", "set_activity", "declare_experiment", "submit_experiment", "get_experiment_result", "record_fix", "write_report"];

export default makeScene2D("engine", function* (view) {
  frame(view, "engine");
  view.add(<Txt text="Kiro is the engine" y={-380} fontSize={72} fill={C.green} fontFamily={FONT} fontWeight={700} />);
  const a = card("Backend", "FastAPI + Postgres");
  const b = card("kiro-cli", "chat --no-interactive --agent paperstein");
  const toolRefs = tools.map(() => createRef<Txt>());
  view.add(
    <Layout layout direction="row" gap={60} alignItems="center" y={-150}>
      {a.node}
      <Txt text="→" fontSize={80} fill={C.green} />
      {b.node}
    </Layout>,
  );
  view.add(
    <Layout layout direction="column" gap={10} y={150}>
      <Txt text="MCP tools, token-gated per project" fontSize={32} fill={C.dim} fontFamily={FONT} />
      <Layout direction="row" wrap="wrap" gap={20} width={1500} justifyContent="center">
        {tools.map((t, i) => (
          <Txt ref={toolRefs[i]} text={t} fontSize={30} fill={C.text} fontFamily={MONO} opacity={0} padding={10} />
        ))}
      </Layout>
    </Layout>,
  );
  yield* reveal("engine", [a.ref(), b.ref(), ...toolRefs.map((r) => r())]);
});
