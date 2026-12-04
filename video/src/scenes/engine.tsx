import { Layout, Txt } from "@revideo/2d";
import { createRef } from "@revideo/core";
import { C, FONT, MONO, card, labScene, length, reveal, title } from "../theme";

const tools = ["write_analysis", "set_activity", "declare_experiment", "submit_experiment", "get_experiment_result", "record_fix", "write_report"];

export default labScene("engine", function* (view) {
  yield* title(view, "Kiro is the engine");
  const a = card("Backend", "FastAPI + Postgres + SkyPilot");
  const b = card("Custom agent", "kiro-cli, headless, with paperstein.json: prompt, tools, shell rules");
  const arrow = createRef<Txt>();
  const toolRefs = tools.map(() => createRef<Txt>());
  view.add(
    <Layout layout direction="row" gap={60} alignItems="center" y={-150}>
      {a.node}
      <Txt ref={arrow} text="⇄  MCP" fontSize={48} fill={C.green} fontFamily={MONO} opacity={0} />
      {b.node}
    </Layout>,
  );
  view.add(
    <Layout layout direction="row" wrap="wrap" gap={24} width={1500} justifyContent="center" y={160}>
      {tools.map((t, i) => (
        <Txt ref={toolRefs[i]} text={t} fontSize={32} fill={C.text} fontFamily={MONO} opacity={0} padding={10} />
      ))}
    </Layout>,
  );
  void FONT;
  yield* reveal([a.ref(), arrow(), b.ref(), ...toolRefs.map((r) => r())], length("engine") - 3);
});
