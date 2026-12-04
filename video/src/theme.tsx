import { Img, Line, Rect, Txt, type View2D, makeScene2D } from "@revideo/2d";
import {
  type ThreadGenerator,
  all,
  createRef,
  easeInOutCubic,
  sequence,
  waitFor,
} from "@revideo/core";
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
  seam: "#4d6b5a",
};
export const FONT = "Georgia, serif";
export const MONO = "Menlo, monospace";

export type Id = (typeof script)[number]["id"];
export const length = (id: Id): number => (durations as Record<string, number>)[id] ?? 6;
export const caption = (id: Id): string => script.find((s) => s.id === id)?.text ?? "";

/** Split narration into sentences, each shown for a share of the scene by its length. */
function* subtitles(view: View2D, id: Id): ThreadGenerator {
  const sentences = caption(id).match(/[^.!?]+[.!?]+/g) ?? [caption(id)];
  const chars = sentences.reduce((n, s) => n + s.length, 0);
  const total = length(id) - 0.8;
  const txt = createRef<Txt>();
  view.add(
    <Rect y={455} padding={[14, 28]} fill="#000000b0" radius={10} layout>
      <Txt
        ref={txt}
        text=""
        fontSize={34}
        fill={C.text}
        fontFamily={FONT}
        textWrap
        maxWidth={1600}
        textAlign="center"
      />
    </Rect>,
  );
  for (const s of sentences) {
    txt().text(s.trim());
    yield* waitFor((total * s.length) / chars);
  }
  txt().text("");
}

/** A lightning flash: the whole frame goes white-green and fades. */
export function* lightning(view: View2D): ThreadGenerator {
  const flash = createRef<Rect>();
  view.add(<Rect ref={flash} width={1920} height={1080} fill="#d8ffd0" opacity={0} />);
  yield* flash().opacity(0.55, 0.06);
  yield* flash().opacity(0, 0.12);
  yield* flash().opacity(0.3, 0.05);
  yield* flash().opacity(0, 0.4);
  flash().remove();
}

/**
 * A scene with the shared look: dark lab background, faint grid, subtitles,
 * a lightning flash on entry. `body` builds the scene and should run for about
 * the narration's length. The scene always lasts at least `length(id)`, so each
 * narration clip (padded to that length by scripts/mux.ts) stays in sync.
 */
export function labScene(id: Id, body: (view: View2D) => ThreadGenerator) {
  return makeScene2D(id, function* (view) {
    view.fill(C.bg);
    for (let x = -960; x <= 960; x += 120) {
      view.add(<Line points={[[x, -540], [x, 540]]} stroke="#7CFC0010" lineWidth={1} />);
    }
    yield* all(subtitles(view, id), body(view), lightning(view), waitFor(length(id)));
  });
}

/** A title with a stitched seam under it. */
export function* title(view: View2D, text: string, color: string = C.green): ThreadGenerator {
  const t = createRef<Txt>();
  const seam = createRef<Line>();
  view.add(
    <Txt ref={t} text={text} y={-400} fontSize={76} fill={color} fontFamily={FONT} fontWeight={700} opacity={0} shadowColor={color} shadowBlur={18} />,
  );
  view.add(
    <Line ref={seam} points={[[-520, -340], [520, -340]]} stroke={C.seam} lineWidth={4} lineDash={[18, 12]} end={0} />,
  );
  yield* all(t().opacity(1, 0.6), seam().end(1, 0.9, easeInOutCubic));
}

/** Fade nodes in one after another across `seconds`. */
export function* reveal(nodes: { opacity: (v: number, t: number) => ThreadGenerator }[], seconds: number) {
  const gap = Math.max(seconds / Math.max(nodes.length, 1) - 0.4, 0.1);
  yield* sequence(gap, ...nodes.map((n) => n.opacity(1, 0.4)));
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

/** A screenshot in a stitched frame that slowly pushes in (Ken Burns). */
export function* screenshot(view: View2D, src: string, seconds: number, from = 1, to = 1.12, y = -30) {
  const img = createRef<Img>();
  view.add(
    <Rect width={1500} height={844} y={y} clip radius={14} stroke={C.green} lineWidth={4} lineDash={[20, 10]}>
      <Img ref={img} src={src} width={1500} scale={from} opacity={0} />
    </Rect>,
  );
  yield* img().opacity(1, 0.5);
  yield* img().scale(to, Math.max(seconds - 0.5, 0.5));
}
