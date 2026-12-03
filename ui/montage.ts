export type RectPoint = [number, number, number, number, number];
export type Move = [number, number, number];
export type Box = [number, number, number, number];
export type VideoLayer = {
  name: string;
  box: Box; // x, y, width, height on the output canvas
  source: RectPoint[]; // cut time, left, top, right, bottom in the recording
  view: Move;
  fit: "cover" | "contain";
};
export type Panel = "frame" | "game" | "avatar";
export type Cue = [number, number, string];
export type Placement = { x: number; y: number; size: number; color: string };
export type Title = Placement & { start: number; end: number; text: string };
export type Cut = {
  start: number;
  end: number;
  layout: string;
  anchor: number;
  zoom: number;
  effect: string;
  focus?: RectPoint[];
  panels?: { game: RectPoint[]; avatar: RectPoint[] };
  region?: [number, number, number, number];
  view?: Partial<Record<Panel, Move>> & { divider?: number };
  panel_fallback?: string;
  video_layers?: VideoLayer[];
  caption_margin?: number;
};
export type Montage = {
  manual: true;
  title: string;
  hook: string;
  cuts: Cut[];
  subtitles: "highlight" | "plain";
  captions: Cue[];
  texts: Title[];
  caption_style?: Placement & { visible: boolean };
};
export type Target = { key: string; revision: string; index: number | null };
type ProjectRef = Pick<Target, "key" | "revision">;
export interface ManualBridge {
  manualOpen(target: Target): Promise<Montage>;
  manualSave(edit: Target & { clip: Montage }): Promise<void>;
  manualFrame(
    edit: ProjectRef & { clip: Montage; time: number },
  ): Promise<string>;
  manualSource(edit: ProjectRef & { time: number }): Promise<string>;
  manualMovie(edit: ProjectRef & { clip: Montage }): Promise<string>;
  manualRecognize(edit: ProjectRef & { cuts: Cut[] }): Promise<Cue[]>;
}
export const clamp = (v: number, min: number, max: number) =>
  Math.max(min, Math.min(v, max));
export const duration = (cuts: Cut[]) =>
  cuts.reduce((sum, c) => sum + c.end - c.start, 0);
export const round = (v: number) => Math.round(v * 1000) / 1000;
export const stamp = (v: number) => {
  const hundredths = Math.max(0, Math.round(v * 100));
  return (
    Math.floor(hundredths / 6000) +
    ":" +
    String(Math.floor(hundredths / 100) % 60).padStart(2, "0") +
    "." +
    String(hundredths % 100).padStart(2, "0")
  );
};
export function locate(cuts: Cut[], time: number) {
  let offset = 0;
  for (let i = 0; i < cuts.length - 1; i++) {
    const end = offset + cuts[i].end - cuts[i].start;
    if (time < end - 0.00001) return { index: i, offset };
    offset = end;
  }
  return { index: cuts.length - 1, offset };
}
function trimTrack(
  points: RectPoint[],
  shift: number,
  length: number,
): RectPoint[] {
  if (points.length === 1) return [[0, ...points[0].slice(1)] as RectPoint];
  function sample(t: number): RectPoint {
    const at = t + shift;
    const right = points.findIndex((p) => p[0] >= at);
    const b = points[right < 0 ? points.length - 1 : right],
      a = points[Math.max(0, right - 1)];
    const mix = right <= 0 ? 1 : clamp((at - a[0]) / (b[0] - a[0]), 0, 1);
    return [
      t,
      ...a.slice(1).map((v, i) => clamp(v + (b[i + 1] - v) * mix, 0, 1)),
    ] as RectPoint;
  }
  let times = [
    0,
    ...points
      .map((p) => p[0] - shift)
      .filter((t) => t > 0.001 && t < length - 0.001),
    length,
  ];
  if (times.length > 8)
    times = Array.from({ length: 8 }, (_, i) => (length * i) / 7);
  return times.map(sample);
}
export function trimCut(cut: Cut, start: number, end: number): Cut {
  const trim = (p: RectPoint[]) => trimTrack(p, start - cut.start, end - start);
  return {
    ...cut,
    start,
    end,
    ...(cut.focus && { focus: trim(cut.focus) }),
    ...(cut.video_layers && {
      video_layers: cut.video_layers.map((l) => ({
        ...l,
        source: trim(l.source),
      })),
    }),
    ...(cut.panels && {
      panels: { game: trim(cut.panels.game), avatar: trim(cut.panels.avatar) },
    }),
  };
}
export function layout(cut: Cut, next: string): Cut {
  const {
    panels,
    focus,
    view,
    panel_fallback,
    region,
    video_layers,
    caption_margin,
    ...base
  } = cut;
  if (next === "vtuber" || next === "split")
    return {
      ...base,
      layout: next,
      view: panels ? view : {},
      panels: panels ?? {
        game: [[0, 0, 0, 1, 1]],
        avatar: focus?.length
          ? [[0, ...focus[0].slice(1)] as RectPoint]
          : [[0, 0.61, 0.35, 1, 1]],
      },
    };
  return { ...base, layout: next, ...(next === "face" && focus && { focus }) };
}

export function layeredCut(cut: Cut, layers: VideoLayer[]): Cut {
  return {
    start: cut.start,
    end: cut.end,
    effect: cut.effect,
    layout: "layers",
    anchor: 0.5,
    zoom: 1,
    video_layers: layers,
    ...(cut.caption_margin !== undefined || cut.layout === "vtuber"
      ? { caption_margin: cut.caption_margin ?? 1000 }
      : {}),
  };
}
export function videoLayers(cut: Cut, aspect: number): VideoLayer[] {
  if (cut.video_layers) return cut.video_layers;
  const all: RectPoint[] = [[0, 0, 0, 1, 1]];
  if (cut.layout === "vtuber" || cut.layout === "split") {
    const top = cut.view?.divider ?? 0.5;
    const gameTop = cut.layout === "vtuber";
    return [
      {
        name: "Геймплей",
        box: gameTop ? [0, 0, 1, top] : [0, top, 1, 1 - top],
        source: cut.panels?.game ?? all,
        view: cut.view?.game ?? [0, 0, 1],
        fit: "cover",
      },
      {
        name: "Витубер / камера",
        box: gameTop ? [0, top, 1, 1 - top] : [0, 0, 1, top],
        source: cut.panels?.avatar ?? [
          [0, ...(cut.focus?.[0].slice(1) ?? [0.61, 0.35, 1, 1])] as RectPoint,
        ],
        view: cut.view?.avatar ?? [0, 0, 1],
        fit: "contain",
      },
    ];
  }
  let source = all;
  if (cut.region) source = [[0, ...cut.region]];
  else if (
    cut.layout === "center" ||
    (cut.layout === "face" && cut.focus?.length)
  ) {
    const w = Math.min(1, 9 / (16 * aspect)) / cut.zoom,
      h = Math.min(1, (aspect * 16) / 9) / cut.zoom;
    const centers = cut.focus?.map(([t, l, u, r, b]) => [
      t,
      (l + r) / 2,
      (u + b) / 2,
    ]) ?? [[0, cut.anchor, 0.5]];
    source = centers.map(([t, x, y]) => {
      const l = clamp(x - w / 2, 0, 1 - w),
        u = clamp(y - h / 2, 0, 1 - h);
      return [t, l, u, l + w, u + h];
    });
  }
  return [
    {
      name: "Видео",
      box: [0, 0, 1, 1],
      source,
      view: cut.view?.frame ?? [0, 0, 1],
      fit: "contain",
    },
  ];
}

export function boundedBox([x, y, w, h]: Box): Box {
  w = clamp(w, 0.04, 2);
  h = clamp(h, 0.04, 2);
  return [
    round(clamp(x, 0.02 - w, 0.98)),
    round(clamp(y, 0.02 - h, 0.98)),
    round(w),
    round(h),
  ];
}
export function sourceAt(track: RectPoint[], time: number): Box {
  const next = track.findIndex((p) => p[0] >= time);
  if (next <= 0) return track[next < 0 ? track.length - 1 : 0].slice(1) as Box;
  const a = track[next - 1],
    b = track[next],
    f = (time - a[0]) / (b[0] - a[0]);
  return a.slice(1).map((v, i) => v + (b[i + 1] - v) * f) as Box;
}
