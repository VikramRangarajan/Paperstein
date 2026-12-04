import { Img, Line, Node, Rect, Txt, type View2D, makeScene2D } from "@revideo/2d";
import {
  type ThreadGenerator,
  all,
  createRef,
  easeInOutCubic,
  sequence,
  waitFor,
} from "@revideo/core";
import durations from "./durations.json";
import { CLEAN_SCENES } from "./clean-scenes";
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

/** A small seeded random number generator (Mulberry32), so every render is identical. */
export function rng(seed: number): () => number {
  let a = seed >>> 0;
  return () => {
    a = (a + 0x6d2b79f5) >>> 0;
    let t = a;
    t = Math.imul(t ^ (t >>> 15), t | 1);
    t ^= t + Math.imul(t ^ (t >>> 7), t | 61);
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
  };
}

/** Jagged points from `from` to `to`, like a lightning channel. */
function jagged(from: [number, number], to: [number, number], segments: number, spread: number, rand: () => number) {
  const points: [number, number][] = [from];
  for (let i = 1; i < segments; i++) {
    const f = i / segments;
    const x = from[0] + (to[0] - from[0]) * f + (rand() - 0.5) * spread;
    const y = from[1] + (to[1] - from[1]) * f + (rand() - 0.5) * spread * 0.25;
    points.push([x, y]);
  }
  points.push(to);
  return points;
}

/**
 * A lightning bolt that strikes from the top of the frame down to `to`: a
 * glowing jagged channel with a couple of branches, drawn in a few frames, a
 * faint green sky flash, two flickers, and a fade. Seeded, so it is the same
 * bolt in every render.
 */
export function* bolt(view: View2D, to: [number, number], seed: number): ThreadGenerator {
  const rand = rng(seed);
  const start: [number, number] = [to[0] + (rand() - 0.5) * 260, -560];
  const main = jagged(start, to, 12, 120, rand);
  const branches = [3, 6].map((i) => {
    const [x, y] = main[i];
    const end: [number, number] = [x + (rand() < 0.5 ? -1 : 1) * (120 + rand() * 140), y + 90 + rand() * 120];
    return jagged([x, y], end, 5, 60, rand);
  });
  const group = createRef<Node>();
  const sky = createRef<Rect>();
  const lines = [main, ...branches].map(() => createRef<Line>());
  view.add(<Rect ref={sky} width={1920} height={1080} fill={C.green} opacity={0} />);
  view.add(
    <Node ref={group}>
      {[main, ...branches].map((points, i) => (
        <Line
          ref={lines[i]}
          points={points}
          stroke="#f1ffe6"
          lineWidth={i === 0 ? 7 : 3}
          lineCap="round"
          lineJoin="round"
          shadowColor={C.green}
          shadowBlur={i === 0 ? 45 : 25}
          end={0}
        />
      ))}
    </Node>,
  );
  yield* all(...lines.map((l) => l().end(1, 0.09)), sky().opacity(0.14, 0.05));
  yield* all(group().opacity(0.25, 0.04), sky().opacity(0.03, 0.04));
  yield* all(group().opacity(1, 0.03), sky().opacity(0.1, 0.03));
  yield* all(group().opacity(0, 0.45), sky().opacity(0, 0.45));
  group().remove();
  sky().remove();
}

/** Switch a node on like an old neon tube: a few stuttering flickers, then steady. */
export function* neonOn(node: { opacity: (v: number, t: number) => ThreadGenerator }): ThreadGenerator {
  for (const [v, t] of [[1, 0.03], [0.15, 0.06], [0.9, 0.03], [0.3, 0.08], [1, 0.04], [0.6, 0.05], [1, 0.1]] as const) {
    yield* node.opacity(v, t);
  }
}

/**
 * Old-film damage drawn over the whole scene: dust specks, a hair, a vertical
 * scratch and a flickering exposure. It re-rolls every other frame, is seeded
 * per scene, and stays on top of everything else. Grain and vignette are added
 * to the whole video afterwards (scripts/mux.ts).
 */
function* film(view: View2D, id: Id, seconds: number): ThreadGenerator {
  const rand = rng([...id].reduce((h, c) => h * 31 + c.charCodeAt(0), 7));
  const layer = createRef<Node>();
  const exposure = createRef<Rect>();
  const specks = Array.from({ length: 16 }, () => createRef<Rect>());
  const hair = createRef<Line>();
  const scratch = createRef<Line>();
  view.add(
    <Node ref={layer}>
      <Rect ref={exposure} width={1920} height={1080} fill="#000000" opacity={0} />
      {specks.map((r) => (
        <Rect ref={r} width={4} height={4} radius={3} fill="#050505" opacity={0} />
      ))}
      <Line ref={hair} points={[[0, 0], [14, 24], [8, 52], [22, 80]]} stroke="#0a0a0a" lineWidth={2} opacity={0} />
      <Line ref={scratch} points={[[0, -540], [0, 540]]} stroke="#d8d8d0" lineWidth={1.5} opacity={0} />
    </Node>,
  );
  let scratchX = 0;
  let scratchLeft = 0;
  const frames = Math.ceil(seconds * 30);
  for (let f = 0; f < frames; f += 2) {
    layer().moveToTop();
    exposure().opacity(0.02 + rand() * 0.06);
    for (const r of specks) {
      const on = rand() < 0.35;
      const size = 2 + rand() * 7;
      r().opacity(on ? 0.45 + rand() * 0.45 : 0);
      r().position([(rand() - 0.5) * 1900, (rand() - 0.5) * 1060]);
      r().size([size, size * (0.6 + rand() * 0.8)]);
      r().rotation(rand() * 180);
    }
    hair().opacity(rand() < 0.08 ? 0.6 : 0);
    hair().position([(rand() - 0.5) * 1700, (rand() - 0.5) * 900]);
    if (scratchLeft <= 0 && rand() < 0.04) {
      scratchX = (rand() - 0.5) * 1700;
      scratchLeft = 10 + Math.floor(rand() * 20);
    }
    scratchX += (rand() - 0.5) * 6;
    scratch().position([scratchX, 0]);
    scratch().opacity(scratchLeft > 0 ? 0.18 + rand() * 0.2 : 0);
    scratchLeft -= 2;
    yield* waitFor(2 / 30);
  }
  layer().remove();
}

/**
 * A scene with the shared look: dark lab background, faint grid, subtitles,
 * and old-film damage on top. `body` builds the scene and should run for about
 * the narration's length. The scene always lasts at least `length(id)`, so each
 * narration clip (padded to that length by scripts/mux.ts) stays in sync.
 */
export function labScene(id: Id, body: (view: View2D) => ThreadGenerator) {
  const damaged = !CLEAN_SCENES.includes(id);
  return makeScene2D(id, function* (view) {
    view.fill(C.bg);
    for (let x = -960; x <= 960; x += 120) {
      view.add(<Line points={[[x, -540], [x, 540]]} stroke="#7CFC0010" lineWidth={1} />);
    }
    yield* all(
      subtitles(view, id),
      body(view),
      ...(damaged ? [film(view, id, length(id))] : []),
      waitFor(length(id)),
    );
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

/**
 * A screenshot in a stitched frame that slowly pushes in (Ken Burns), then fades
 * out and is removed so the next one doesn't stack on it. `fit` "width" fills the
 * frame's width (full pages); "contain" shows the whole image centred (crops).
 */
export function* screenshot(
  view: View2D,
  src: string,
  seconds: number,
  from = 1,
  to = 1.12,
  y = -30,
  fit: "width" | "contain" = "width",
) {
  const img = createRef<Img>();
  const frame = createRef<Rect>();
  view.add(
    <Rect ref={frame} width={1500} height={844} y={y} clip radius={14} stroke={C.green} lineWidth={4} lineDash={[20, 10]} fill={C.panel}>
      <Img ref={img} src={src} {...(fit === "width" ? { width: 1500 } : { height: 780 })} scale={from} opacity={0} />
    </Rect>,
  );
  if (fit === "contain") {
    const { x: w, y: h } = img().naturalSize();
    if (w / h > 1440 / 780) img().size([1440, (1440 * h) / w]);
  }
  yield* img().opacity(1, 0.5);
  yield* img().scale(to, Math.max(seconds - 0.9, 0.5));
  yield* frame().opacity(0, 0.4);
  frame().remove();
}
