import { Rect, Txt, type View2D } from "@revideo/2d";
import { type ThreadGenerator, createRef, waitFor } from "@revideo/core";
import durations from "./durations.json";
import { script } from "./script";

export const C = {
  bg: "#0a0f0d",
  panel: "#131a17",
  green: "#7CFC00",
  dim: "#8aa597",
  text: "#e6efe9",
  red: "#ff5d5d",
  amber: "#ffb03a",
};
export const FONT = "Georgia, serif";
export const MONO = "Menlo, monospace";

export type Id = (typeof script)[number]["id"];
export const length = (id: Id): number => durations[id];
export const caption = (id: Id): string => script.find((s) => s.id === id)?.text ?? "";

/** Background and a subtitle line (the voice-over is muxed in by scripts/mux.ts). */
export function frame(view: View2D, id: Id): void {
  view.fill(C.bg);
  view.add(
    <Rect y={440} width={1700} padding={20} fill="#000000aa" radius={12}>
      <Txt
        text={caption(id)}
        fontSize={30}
        fill={C.text}
        fontFamily={FONT}
        textWrap
        width={1660}
        textAlign="center"
      />
    </Rect>,
  );
}

export function title(text: string, y = -380) {
  return (
    <Txt text={text} y={y} fontSize={72} fill={C.green} fontFamily={FONT} fontWeight={700} opacity={0} />
  );
}

/** Fade a list of nodes in one by one, then hold until the scene's narration ends. */
export function* reveal(id: Id, nodes: { opacity: (v: number, t: number) => ThreadGenerator }[], lead = 0.6) {
  const per = (length(id) - lead - 1) / nodes.length;
  yield* waitFor(lead);
  for (const n of nodes) {
    yield* n.opacity(1, 0.5);
    yield* waitFor(Math.max(per - 0.5, 0));
  }
  yield* waitFor(1);
}

export function card(label: string, sub: string, color: string = C.green) {
  const ref = createRef<Rect>();
  const node = (
    <Rect
      ref={ref}
      width={520}
      height={170}
      fill={C.panel}
      stroke={color}
      lineWidth={3}
      lineDash={[14, 8]}
      radius={16}
      layout
      direction="column"
      alignItems="center"
      justifyContent="center"
      gap={10}
      padding={20}
      opacity={0}
    >
      <Txt text={label} fontSize={44} fill={color} fontFamily={FONT} fontWeight={700} />
      <Txt text={sub} fontSize={26} fill={C.text} fontFamily={FONT} textWrap width={460} textAlign="center" />
    </Rect>
  );
  return { ref, node };
}
