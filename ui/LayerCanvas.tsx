import { useEffect, useRef, useState } from "react";
import type { CSSProperties, PointerEvent } from "react";
import { boundedBox, clamp, sourceAt } from "./montage";
import type { Box, VideoLayer } from "./montage";

const area = ([x, y, w, h]: Box): CSSProperties => ({
  left: x * 100 + "%",
  top: y * 100 + "%",
  width: w * 100 + "%",
  height: h * 100 + "%",
});
type Corner = "nw" | "ne" | "sw" | "se";
type Gesture = {
  pointer: number;
  index: number;
  corner?: Corner;
  x: number;
  y: number;
  box: Box;
  width: number;
  height: number;
};

function dragBox(g: Gesture, x: number, y: number): Box {
  const dx = (x - g.x) / g.width,
    dy = (y - g.y) / g.height;
  const [left, top, w, h] = g.box;
  if (!g.corner) return boundedBox([left + dx, top + dy, w, h]);
  const west = g.corner.endsWith("w"),
    north = g.corner.startsWith("n");
  const width = clamp(w + (west ? -dx : dx), 0.04, 2),
    height = clamp(h + (north ? -dy : dy), 0.04, 2);
  return boundedBox([
    west ? left + w - width : left,
    north ? top + h - height : top,
    width,
    height,
  ]);
}

// Draw the current source frame during direct manipulation while FFmpeg prepares the final composite.
function LiveTile({
  layer,
  frame,
  aspect,
  time,
}: {
  layer: VideoLayer;
  frame: string;
  aspect: number;
  time: number;
}) {
  const [l, t, r, b] = sourceAt(layer.source, time);
  const [dx, dy, zoom] = layer.view;
  const target = (1080 * layer.box[2]) / (1920 * layer.box[3]);
  let w = r - l,
    h = b - t;
  if (layer.fit === "cover") {
    const cw = Math.min(w, (h * target) / aspect);
    h = Math.min(h, (w * aspect) / target);
    w = cw;
  }
  const factor = Math.min(1, zoom / Math.max(w, h));
  w = Math.min(1, w / zoom);
  h = Math.min(1, h / zoom);
  const x = clamp((l + r) / 2 + dx - w / 2, 0, 1 - w),
    y = clamp((t + b) / 2 + dy - h / 2, 0, 1 - h);
  const ratio = (w * aspect) / (h * target);
  function image(fill: boolean) {
    const sw = fill ? Math.max(1, ratio) : Math.min(1, ratio) * factor;
    const sh = fill ? Math.max(1, 1 / ratio) : Math.min(1, 1 / ratio) * factor;
    const left = (1 - sw) * (w >= 1 && !fill ? clamp(0.5 - dx, 0, 1) : 0.5);
    const top = (1 - sh) * (h >= 1 && !fill ? clamp(0.5 - dy, 0, 1) : 0.5);
    return (
      <div
        className={"me-layer-crop" + (fill ? " back" : "")}
        style={area([left, top, sw, sh])}
      >
        <img
          draggable={false}
          alt=""
          src={frame}
          style={area([-x / w, -y / h, 1 / w, 1 / h])}
        />
      </div>
    );
  }
  const contain = layer.fit === "contain" || zoom < 1;
  return (
    <div className="me-live-tile" style={area(layer.box)}>
      {contain && image(true)}
      {image(false)}
    </div>
  );
}

export function LayerCanvas({
  layers,
  selected,
  onPick,
  onBox,
  readSource,
  frameKey,
  aspect,
  time,
  pending,
  disabled,
}: {
  layers: VideoLayer[];
  selected: number;
  onPick: (index: number) => void;
  onBox: (index: number, box: Box) => void;
  readSource: () => Promise<string>;
  frameKey: string;
  aspect: number;
  time: number;
  pending: boolean;
  disabled: boolean;
}) {
  const drag = useRef<Gesture | null>(null);
  const [draft, setDraft] = useState<{ index: number; box: Box } | null>(null);
  const [raw, setRaw] = useState<{ key: string; src: string } | null>(null);
  const read = useRef(readSource);
  read.current = readSource;
  useEffect(() => {
    let stale = false;
    const timer = window.setTimeout(() => {
      void read
        .current()
        .then((src) => {
          if (!stale) setRaw({ key: frameKey, src });
        })
        .catch(() => {});
    }, 100);
    return () => {
      stale = true;
      window.clearTimeout(timer);
    };
  }, [frameKey]);
  function start(e: PointerEvent<HTMLDivElement>) {
    if (disabled || e.button !== 0 || drag.current) return;
    const hit = (e.target as HTMLElement).closest<HTMLElement>(
      "[data-video-index]",
    );
    if (!hit) return;
    const index = Number(hit.dataset.videoIndex),
      bounds = e.currentTarget.getBoundingClientRect();
    const layer = layers[index];
    if (!layer || !bounds.width || !bounds.height) return;
    e.preventDefault();
    e.stopPropagation();
    onPick(index);
    e.currentTarget
      .querySelector<HTMLElement>('[data-layer-hit="' + index + '"]')
      ?.focus({ preventScroll: true });
    drag.current = {
      pointer: e.pointerId,
      index,
      corner: hit.dataset.corner as Corner | undefined,
      x: e.clientX,
      y: e.clientY,
      box: layer.box,
      width: bounds.width,
      height: bounds.height,
    };
    e.currentTarget.setPointerCapture(e.pointerId);
  }
  function clear() {
    drag.current = null;
    setDraft(null);
  }
  const display = layers.map((l, i) =>
    draft && draft.index === i ? { ...l, box: draft.box } : l,
  );
  const frame = raw?.key === frameKey ? raw.src : "";
  return (
    <div
      className="me-layer-canvas"
      aria-label="Расположение видеослоёв"
      onPointerDown={start}
      onPointerMove={(e) => {
        const g = drag.current;
        if (!g || g.pointer !== e.pointerId) return;
        setDraft({ index: g.index, box: dragBox(g, e.clientX, e.clientY) });
      }}
      onPointerUp={(e) => {
        const g = drag.current;
        if (!g || g.pointer !== e.pointerId) return;
        const box = dragBox(g, e.clientX, e.clientY);
        clear();
        if (Math.abs(e.clientX - g.x) + Math.abs(e.clientY - g.y) > 1)
          onBox(g.index, box);
      }}
      onLostPointerCapture={clear}
      onPointerCancel={clear}
    >
      {(draft || pending) && frame && (
        <div className="me-live-composition" aria-hidden="true">
          {display.map((layer, i) => (
            <LiveTile
              key={i}
              layer={layer}
              frame={frame}
              aspect={aspect}
              time={time}
            />
          ))}
        </div>
      )}
      {display.map((layer, i) => (
        <div
          key={i}
          className="me-layer-hit"
          data-video-index={i}
          data-layer-hit={i}
          role="button"
          tabIndex={disabled ? -1 : 0}
          aria-label={"Выбрать слой «" + layer.name + "»"}
          aria-pressed={i === selected}
          style={area(layer.box)}
          onClick={() => onPick(i)}
          onKeyDown={(e) => {
            if (disabled) return;
            if (e.key === "Enter" || e.key === " ") {
              e.preventDefault();
              onPick(i);
              return;
            }
            if (
              !["ArrowLeft", "ArrowRight", "ArrowUp", "ArrowDown"].includes(
                e.key,
              )
            )
              return;
            e.preventDefault();
            onPick(i);
            const [x, y, w, h] = layer.box,
              step = e.shiftKey ? 0.05 : 0.005;
            onBox(
              i,
              boundedBox([
                x +
                  (e.key === "ArrowLeft"
                    ? -step
                    : e.key === "ArrowRight"
                      ? step
                      : 0),
                y +
                  (e.key === "ArrowUp"
                    ? -step
                    : e.key === "ArrowDown"
                      ? step
                      : 0),
                w,
                h,
              ]),
            );
          }}
        >
          <span>{layer.name}</span>
        </div>
      ))}
      {display[selected] && (
        <div className="me-layer-outline" style={area(display[selected].box)}>
          {(["nw", "ne", "sw", "se"] as const).map((corner) => (
            <i
              key={corner}
              data-video-index={selected}
              data-corner={corner}
              className={"me-grip " + corner}
            />
          ))}
        </div>
      )}
    </div>
  );
}
