import { useEffect, useRef, useState } from "react";
import { LayerCanvas } from "./LayerCanvas";
import {
  clamp,
  boundedBox,
  layeredCut,
  videoLayers,
  sourceAt,
  duration,
  layout,
  locate,
  round,
  stamp,
  trimCut,
} from "./montage";
import type {
  Cue,
  Cut,
  ManualBridge,
  Montage,
  Move,
  Panel,
  Placement,
  Target,
  Title,
  VideoLayer,
} from "./montage";
import "./manual.css";

const message = (err: unknown) => String(err).replace(/^.*?Error: /, "");
const tabs = ["Кадр", "Субтитры", "Титры", "Фрагмент"] as const;
type Tab = (typeof tabs)[number];

function Numeric({
  name,
  value,
  change,
  min,
  max,
  step = 0.01,
}: {
  name: string;
  value: number;
  change: (v: number) => void;
  min: number;
  max: number;
  step?: number;
}) {
  const [raw, setRaw] = useState(String(round(value)));
  useEffect(() => setRaw(String(round(value))), [value]);
  function commit() {
    const n = Number(raw.replace(",", "."));
    const next =
      raw.trim() && Number.isFinite(n) ? round(clamp(n, min, max)) : value;
    setRaw(String(next));
    if (next !== value) change(next);
  }
  return (
    <label>
      {name}
      <input
        aria-label={name}
        type="number"
        step={step}
        min={min}
        max={max}
        value={raw}
        onChange={(e) => setRaw(e.target.value)}
        onBlur={commit}
        onKeyDown={(e) => {
          if (e.key === "Enter") e.currentTarget.blur();
        }}
      />
    </label>
  );
}
function Slider({
  name,
  value,
  min,
  max,
  step,
  change,
  suffix = "",
}: {
  name: string;
  value: number;
  min: number;
  max: number;
  step: number;
  change: (v: number) => void;
  suffix?: string;
}) {
  return (
    <label className="me-slider">
      <span>
        {name}
        <output>
          {Math.round(value * 100) / 100}
          {suffix}
        </output>
      </span>
      <input
        aria-label={name}
        type="range"
        min={min}
        max={max}
        step={step}
        value={value}
        onChange={(e) => change(+e.target.value)}
      />
    </label>
  );
}
function Typography({
  value,
  change,
}: {
  value: Placement;
  change: (patch: Partial<Placement>) => void;
}) {
  return (
    <>
      <div className="me-two">
        <Numeric
          name="Размер шрифта, пкс"
          min={18}
          max={180}
          step={1}
          value={value.size}
          change={(size) => change({ size })}
        />
        <label>
          Цвет текста
          <input
            type="color"
            value={value.color}
            onChange={(e) => change({ color: e.target.value })}
          />
        </label>
      </div>
      <Slider
        name="Положение по горизонтали"
        min={0}
        max={100}
        step={1}
        suffix="%"
        value={value.x * 100}
        change={(n) => change({ x: n / 100 })}
      />
      <Slider
        name="Положение по вертикали"
        min={0}
        max={100}
        step={1}
        suffix="%"
        value={value.y * 100}
        change={(n) => change({ y: n / 100 })}
      />
    </>
  );
}

type Box = [number, number, number, number];
function SourceRegion({
  read,
  initial,
  apply,
}: {
  read: () => Promise<string>;
  initial: Box;
  apply: (v: Box) => void;
}) {
  const [src, setSrc] = useState(""),
    [status, setStatus] = useState(""),
    [box, setBox] = useState<Box>(initial);
  const origin = useRef<[number, number] | null>(null);
  function point(e: React.PointerEvent<HTMLElement>): [number, number] {
    const r = e.currentTarget.getBoundingClientRect();
    return [
      clamp((e.clientX - r.left) / r.width, 0, 1),
      clamp((e.clientY - r.top) / r.height, 0, 1),
    ];
  }
  if (!src)
    return (
      <>
        <button
          disabled={status === "Загрузка кадра…"}
          onClick={async () => {
            setStatus("Загрузка кадра…");
            try {
              setSrc(await read());
              setStatus("");
            } catch (e) {
              setStatus(message(e));
            }
          }}
        >
          Выделить область на исходнике
        </button>
        {status && <small role="status">{status}</small>}
      </>
    );
  return (
    <div className="me-region">
      <small>
        Обведите область на исходном кадре. Она будет закреплена в выбранном
        фрагменте.
      </small>
      <div
        className="me-region-image"
        onPointerDown={(e) => {
          origin.current = point(e);
          e.currentTarget.setPointerCapture(e.pointerId);
        }}
        onPointerMove={(e) => {
          if (!origin.current) return;
          const [x, y] = point(e),
            [a, b] = origin.current;
          setBox([
            Math.min(a, x),
            Math.min(b, y),
            Math.max(a, x),
            Math.max(b, y),
          ]);
        }}
        onPointerCancel={() => {
          origin.current = null;
        }}
        onPointerUp={() => {
          origin.current = null;
        }}
      >
        <img
          src={src}
          alt="Исходный кадр для выбора области"
          draggable={false}
        />
        <i
          style={{
            left: box[0] * 100 + "%",
            top: box[1] * 100 + "%",
            width: (box[2] - box[0]) * 100 + "%",
            height: (box[3] - box[1]) * 100 + "%",
          }}
        />
      </div>
      <div className="me-two">
        {[
          "Левый край, %",
          "Верхний край, %",
          "Правый край, %",
          "Нижний край, %",
        ].map((n, i) => (
          <Numeric
            key={n}
            name={n}
            min={0}
            max={100}
            value={box[i] * 100}
            step={1}
            change={(v) => {
              const b: Box = [...box];
              b[i] = v / 100;
              setBox(b);
            }}
          />
        ))}
      </div>
      <div className="me-two">
        <button onClick={() => setSrc("")}>Закрыть выделение</button>
        <button
          disabled={box[2] - box[0] < 0.01 || box[3] - box[1] < 0.01}
          onClick={() => {
            apply(box);
            setSrc("");
          }}
        >
          Применить область
        </button>
      </div>
    </div>
  );
}

export function ManualEditor({
  api,
  target,
  sourceDuration,
  sourceAspect,
  onClose,
  onSaved,
}: {
  api: ManualBridge;
  target: Target;
  sourceDuration: number;
  sourceAspect: number;
  onClose: () => void;
  onSaved: () => void;
}) {
  const [clip, setClip] = useState<Montage | null>(null);
  const [time, seek] = useState(0);
  const [tab, setTab] = useState<Tab>("Кадр");
  const [chosenPanel, pickPanel] = useState<Panel>("game");
  const [layerIndex, pickLayer] = useState(0);
  const [videoIndex, pickVideo] = useState(0);
  const [picture, setPicture] = useState<{
    src: string;
    clip: Montage;
    time: number;
  } | null>(null);
  const [movie, setMovie] = useState("");
  const [frameError, setFrameError] = useState("");
  const [error, setError] = useState("");
  const [busy, setBusy] = useState("");
  const [draftNote, setDraftNote] = useState("");
  const [dragTo, setDragTo] = useState<[number, number] | null>(null);
  const grip = useRef<[number, number, number, number] | null>(null);
  const past = useRef<Montage[]>([]),
    future = useRef<Montage[]>([]);
  const draftKey =
    "streamclip-manual-v1-" +
    target.key +
    "-" +
    target.revision +
    "-" +
    (target.index ?? "new");
  const project = { key: target.key, revision: target.revision };
  const mounted = useRef(true);
  const frameBusy = useRef(false);
  const serial = useRef(0);
  const queued = useRef<null | (() => Promise<void>)>(null);
  const video = useRef<HTMLVideoElement>(null);
  const root = useRef<HTMLElement>(null);
  useEffect(() => {
    mounted.current = true;
    root.current?.focus();
    let closed = false;
    async function open() {
      try {
        const stored = localStorage.getItem(draftKey);
        if (stored) {
          try {
            const draft = JSON.parse(stored) as Montage;
            if (
              draft.manual &&
              draft.cuts?.length &&
              Array.isArray(draft.captions) &&
              Array.isArray(draft.texts)
            ) {
              setClip(draft);
              setDraftNote("Черновик восстановлен");
              return;
            }
          } catch {
            /* An unreadable local draft can be reopened from the published version. */
          }
        }
        const value = await api.manualOpen(target);
        if (!closed) setClip(value);
      } catch (e) {
        if (!closed) setError(message(e));
      }
    }
    void open();
    return () => {
      closed = true;
      mounted.current = false;
      queued.current = null;
    };
  }, [draftKey]);
  function remember(next: Montage) {
    setMovie("");
    setError("");
    setClip(next);
    try {
      localStorage.setItem(draftKey, JSON.stringify(next));
      setDraftNote("Черновик сохранён");
    } catch {
      setDraftNote("Не удалось сохранить локальный черновик");
    }
  }
  function change(next: Montage) {
    if (!clip) return;
    past.current = [...past.current.slice(-59), clip];
    future.current = [];
    remember(next);
  }
  function history(back: boolean) {
    const from = back ? past : future,
      to = back ? future : past;
    const last = from.current.pop();
    if (!clip || !last) return;
    to.current.push(clip);
    seek((t) => Math.min(t, duration(last.cuts)));
    remember(last);
  }
  useEffect(() => {
    if (!clip || movie) return;
    const seq = ++serial.current;
    queued.current = null;
    const timer = window.setTimeout(() => {
      async function run() {
        frameBusy.current = true;
        try {
          const src = await api.manualFrame({ ...project, clip: clip!, time });
          if (mounted.current && seq === serial.current) {
            setPicture({ src, clip: clip!, time });
            setFrameError("");
          }
        } catch (e) {
          if (mounted.current && seq === serial.current) {
            setFrameError(message(e));
            setPicture(null);
          }
        } finally {
          frameBusy.current = false;
          const next = queued.current;
          queued.current = null;
          if (next && mounted.current) void next();
        }
      }
      if (frameBusy.current) queued.current = run;
      else void run();
    }, 160);
    return () => {
      window.clearTimeout(timer);
      queued.current = null;
      serial.current++;
    };
  }, [clip, time, movie]);
  async function task(label: string, fn: () => Promise<void>) {
    setError("");
    setBusy(label);
    try {
      await fn();
    } catch (e) {
      if (mounted.current) setError(message(e));
    } finally {
      if (mounted.current) setBusy("");
    }
  }
  async function save() {
    if (!clip || busy) return;
    await task("Сохранение…", async () => {
      await api.manualSave({ ...target, clip });
      localStorage.removeItem(draftKey);
      onSaved();
    });
  }
  function close() {
    if (!busy) onClose();
  }
  const controls = (
    <div className="me-actions">
      <button
        disabled={!past.current.length || !!busy}
        title="Отменить (Ctrl+Z)"
        onClick={() => history(true)}
      >
        ↶ Отменить
      </button>
      <button
        disabled={!future.current.length || !!busy}
        title="Повторить (Ctrl+Shift+Z)"
        onClick={() => history(false)}
      >
        ↷ Повторить
      </button>
      <button
        className="primary"
        disabled={!clip || !!busy}
        onClick={() => void save()}
      >
        Сохранить клип
      </button>
      <button aria-label="Закрыть редактор" disabled={!!busy} onClick={close}>
        ×
      </button>
    </div>
  );
  const head = (
    <div className="me-head">
      <div>
        <h2 id="me-title">Монтажная</h2>
        <small>{clip?.title ?? "Открытие проекта"}</small>
      </div>
      {controls}
    </div>
  );
  if (!clip)
    return (
      <section
        role="dialog"
        aria-modal="true"
        aria-labelledby="me-title"
        className="manual-editor"
        ref={root}
        tabIndex={-1}
      >
        {head}
        <p role="status">{error || "Загрузка монтажного плана и субтитров…"}</p>
      </section>
    );
  const total = duration(clip.cuts),
    at = locate(clip.cuts, time),
    cut = clip.cuts[at.index];
  const sourceTime = clamp(cut.start + time - at.offset, cut.start, cut.end);
  const videos = videoLayers(cut, sourceAspect);
  const vi = clamp(videoIndex, 0, videos.length - 1),
    selectedVideo = videos[vi];
  const dual = cut.layout === "vtuber" || cut.layout === "split";
  const panel: Panel = dual
    ? chosenPanel === "avatar"
      ? "avatar"
      : "game"
    : "frame";
  const move: Move = cut.view?.[panel] ?? [0, 0, 1];
  const style = clip.caption_style ?? {
    x: 0.5,
    y: cut.layout === "vtuber" || cut.caption_margin === 1000 ? 0.46 : 0.81,
    size: 72,
    color: "#ffffff",
    visible: true,
  };
  const li = clamp(layerIndex, 0, Math.max(0, clip.texts.length - 1)),
    layer = clip.texts[li];
  function patch(p: Partial<Montage>) {
    change({ ...clip!, ...p });
  }
  function go(t: number) {
    setMovie("");
    seek(clamp(t, 0, total));
  }
  function replaceCuts(cuts: Cut[], t = time) {
    const length = duration(cuts);
    change({
      ...clip!,
      cuts,
      texts: clip!.texts
        .filter((s) => s.start < length)
        .map((s) => ({ ...s, end: Math.min(length, s.end) })),
    });
    seek(clamp(t, 0, length));
  }
  function updateCut(next: Cut) {
    replaceCuts(clip!.cuts.map((c, i) => (i === at.index ? next : c)));
  }
  function editVideos(next: VideoLayer[], index = vi) {
    pickVideo(clamp(index, 0, next.length - 1));
    updateCut(layeredCut(cut, next));
  }
  function editVideo(index: number, patch: Partial<VideoLayer>) {
    editVideos(
      videos.map((item, i) => (i === index ? { ...item, ...patch } : item)),
      index,
    );
  }
  function duplicateVideo() {
    if (videos.length >= 8) return;
    const [x, y, w, h] = selectedVideo.box;
    const copy: VideoLayer = {
      ...selectedVideo,
      name: "Копия " + (videos.length + 1),
      box: boundedBox([x + 0.05, y + 0.05, w, h]),
    };
    editVideos([...videos, copy], videos.length);
  }
  function splitScreen() {
    const game = videos[0],
      host = videos[1];
    const top: VideoLayer = {
      ...game,
      name: "Геймплей",
      box: [0, 0, 1, 0.5],
      fit: "cover",
    };
    const bottom: VideoLayer = {
      ...(host ?? game),
      name: "Витубер / камера",
      box: [0, 0.5, 1, 0.5],
      fit: "contain",
    };
    if (!host) {
      bottom.source = [[0, 0, 0, 1, 1]];
      bottom.view = [0, 0, 1];
    }
    pickVideo(1);
    updateCut({
      ...layeredCut(cut, [top, bottom, ...videos.slice(2)]),
      caption_margin: 1000,
    });
  }
  function adjust(v: Move) {
    const base = dual && !cut.panels ? layout(cut, cut.layout) : cut;
    updateCut({ ...base, view: { ...base.view, [panel]: v } });
  }
  function alterLayer(p: Partial<Title>) {
    patch({
      texts: clip!.texts.map((s, i) => (i === li ? { ...s, ...p } : s)),
    });
  }
  function alterCue(i: number, p: Cue) {
    patch({
      captions: clip!.captions
        .map((c, n) => (n === i ? p : c))
        .sort((a, b) => a[0] - b[0]),
    });
  }
  function positionByDrag(dx: number, dy: number) {
    if (tab === "Титры" && layer)
      alterLayer({
        x: clamp(layer.x + dx, 0, 1),
        y: clamp(layer.y + dy, 0, 1),
      });
    else if (tab === "Субтитры")
      patch({
        caption_style: {
          ...style,
          x: clamp(style.x + dx, 0, 1),
          y: clamp(style.y + dy, 0, 1),
        },
      });
  }
  function swap(delta: number) {
    const cuts = [...clip!.cuts],
      to = at.index + delta;
    [cuts[at.index], cuts[to]] = [cuts[to], cuts[at.index]];
    replaceCuts(cuts, duration(cuts.slice(0, to)));
  }
  let elapsed = 0;
  return (
    <section
      role="dialog"
      aria-modal="true"
      aria-labelledby="me-title"
      className="manual-editor"
      tabIndex={-1}
      ref={root}
      onKeyDown={(e) => {
        if (e.key === "Escape") {
          e.preventDefault();
          close();
        }
        const typing =
          e.target instanceof HTMLInputElement ||
          e.target instanceof HTMLTextAreaElement;
        if (
          !busy &&
          (e.ctrlKey || e.metaKey) &&
          (e.key.toLowerCase() === "s" || e.code === "KeyS")
        ) {
          e.preventDefault();
          void save();
        }
        if (
          !busy &&
          !typing &&
          (e.ctrlKey || e.metaKey) &&
          ["KeyZ", "KeyY"].includes(e.code)
        ) {
          e.preventDefault();
          history(e.code === "KeyZ" && !e.shiftKey);
        }
        if (e.key === "Tab" && root.current) {
          const els = root.current.querySelectorAll<HTMLElement>(
            "button:not(:disabled),input:not(:disabled),select:not(:disabled),textarea:not(:disabled),video[controls]",
          );
          if (e.shiftKey && document.activeElement === els[0]) {
            e.preventDefault();
            els[els.length - 1]?.focus();
          }
          if (!e.shiftKey && document.activeElement === els[els.length - 1]) {
            e.preventDefault();
            els[0]?.focus();
          }
        }
      }}
    >
      {head}
      <div className="me-work">
        <div className="me-monitor">
          <div className="me-monitorhead">
            <strong>Предпросмотр</strong>
            <small>9:16 · 1080 × 1920</small>
          </div>
          <div className="me-canvas">
            <div
              className={"me-stage " + (movie ? "playing" : "")}
              onPointerDown={(e) => {
                if (movie || busy || tab === "Фрагмент" || tab === "Кадр")
                  return;
                const r = e.currentTarget.getBoundingClientRect();
                grip.current = [e.clientX, e.clientY, r.width, r.height];
                e.currentTarget.setPointerCapture(e.pointerId);
              }}
              onPointerMove={(e) => {
                if (!grip.current) return;
                const r = e.currentTarget.getBoundingClientRect();
                setDragTo([
                  (e.clientX - r.left) / r.width,
                  (e.clientY - r.top) / r.height,
                ]);
              }}
              onPointerCancel={() => {
                grip.current = null;
                setDragTo(null);
              }}
              onPointerUp={(e) => {
                const g = grip.current;
                grip.current = null;
                setDragTo(null);
                if (
                  g &&
                  Math.abs(e.clientX - g[0]) + Math.abs(e.clientY - g[1]) > 2
                )
                  positionByDrag(
                    (e.clientX - g[0]) / g[2],
                    (e.clientY - g[1]) / g[3],
                  );
              }}
            >
              {movie ? (
                <video
                  ref={video}
                  controls
                  autoPlay
                  src={movie}
                  onTimeUpdate={(e) =>
                    seek(clamp(e.currentTarget.currentTime, 0, total))
                  }
                  onError={() => {
                    setMovie("");
                    setError("Не удалось воспроизвести предпросмотр.");
                  }}
                />
              ) : picture ? (
                <img
                  src={picture.src}
                  alt="Текущий кадр с компоновкой и текстом"
                  draggable={false}
                />
              ) : (
                <span>{frameError || "Подготовка кадра…"}</span>
              )}
              {!movie && tab === "Кадр" && (
                <LayerCanvas
                  key={at.index + "-" + cut.start}
                  layers={videos}
                  selected={vi}
                  onPick={(i) => {
                    pickVideo(i);
                    if (dual) pickPanel(i === 1 ? "avatar" : "game");
                  }}
                  onBox={(i, box) => editVideo(i, { box })}
                  frameKey={target.key + "/" + sourceTime}
                  time={time - at.offset}
                  readSource={() =>
                    api.manualSource({ ...project, time: sourceTime })
                  }
                  aspect={sourceAspect}
                  pending={
                    !picture || picture.clip !== clip || picture.time !== time
                  }
                  disabled={!!busy}
                />
              )}
              {dragTo && (
                <i
                  className="me-cross"
                  style={{
                    left: dragTo[0] * 100 + "%",
                    top: dragTo[1] * 100 + "%",
                  }}
                />
              )}
            </div>
          </div>
          <div className="me-transport">
            <button
              disabled={!!busy}
              onClick={() =>
                movie
                  ? (setMovie(""), undefined)
                  : void task("Подготовка просмотра со звуком…", async () => {
                      const url = await api.manualMovie({ ...project, clip });
                      if (mounted.current) {
                        seek(0);
                        setMovie(url);
                      }
                    })
              }
            >
              {movie ? "Вернуться к кадру" : "▶ Просмотр со звуком"}
            </button>
            <output>
              {stamp(time)} / {stamp(total)}
            </output>
          </div>
        </div>
        <div className="me-inspector">
          <div className="me-tabs" aria-label="Инструменты монтажа">
            {tabs.map((t) => (
              <button
                key={t}
                aria-pressed={tab === t}
                onClick={() => setTab(t)}
              >
                {t}
              </button>
            ))}
          </div>
          <fieldset disabled={!!busy} className="me-fields">
            {tab === "Кадр" && (
              <>
                <h3>Компоновка фрагмента {at.index + 1}</h3>
                <div className="me-video-actions">
                  <button
                    className="me-duplicate"
                    disabled={videos.length >= 8}
                    onClick={duplicateVideo}
                  >
                    + Копия видео
                  </button>
                  <button onClick={splitScreen}>
                    Игра сверху · витубер снизу
                  </button>
                </div>
                <small>
                  Перетащите слой на холсте или потяните угол рамки. Чтобы
                  выбрать, что будет видно внутри неё, выделите область на
                  исходнике.
                </small>
                {cut.video_layers && (
                  <>
                    <label>
                      Видеослой
                      <select
                        aria-label="Видеослой"
                        value={vi}
                        onChange={(e) => pickVideo(+e.target.value)}
                      >
                        {videos.map((v, i) => (
                          <option key={i} value={i}>
                            {i + 1} · {v.name}
                          </option>
                        ))}
                      </select>
                    </label>
                    <SourceRegion
                      key={
                        "layer-" +
                        at.index +
                        "-" +
                        vi +
                        "-" +
                        sourceTime +
                        "-" +
                        JSON.stringify(selectedVideo.source)
                      }
                      read={() =>
                        api.manualSource({ ...project, time: sourceTime })
                      }
                      initial={sourceAt(selectedVideo.source, time - at.offset)}
                      apply={(box) =>
                        editVideo(vi, {
                          source: [[0, ...box]],
                          view: [0, 0, 1],
                        })
                      }
                    />
                    <Slider
                      name="Масштаб содержимого слоя"
                      min={25}
                      max={800}
                      step={1}
                      suffix="%"
                      value={selectedVideo.view[2] * 100}
                      change={(v) =>
                        editVideo(vi, {
                          view: [
                            selectedVideo.view[0],
                            selectedVideo.view[1],
                            v / 100,
                          ],
                        })
                      }
                    />
                    <div className="me-two">
                      <Slider
                        name="Кадрирование по X"
                        min={-100}
                        max={100}
                        step={1}
                        suffix="%"
                        value={selectedVideo.view[0] * 100}
                        change={(v) =>
                          editVideo(vi, {
                            view: [
                              v / 100,
                              selectedVideo.view[1],
                              selectedVideo.view[2],
                            ],
                          })
                        }
                      />
                      <Slider
                        name="Кадрирование по Y"
                        min={-100}
                        max={100}
                        step={1}
                        suffix="%"
                        value={selectedVideo.view[1] * 100}
                        change={(v) =>
                          editVideo(vi, {
                            view: [
                              selectedVideo.view[0],
                              v / 100,
                              selectedVideo.view[2],
                            ],
                          })
                        }
                      />
                    </div>
                    <label>
                      Заполнение рамки
                      <select
                        value={selectedVideo.fit}
                        onChange={(e) =>
                          editVideo(vi, {
                            fit: e.target.value as VideoLayer["fit"],
                          })
                        }
                      >
                        <option value="cover">Заполнить до краёв</option>
                        <option value="contain">
                          Вместить целиком на размытом фоне
                        </option>
                      </select>
                    </label>
                    <div className="me-video-actions">
                      <button
                        onClick={() => editVideo(vi, { box: [0, 0, 1, 0.5] })}
                      >
                        Верхняя половина
                      </button>
                      <button
                        onClick={() => editVideo(vi, { box: [0, 0.5, 1, 0.5] })}
                      >
                        Нижняя половина
                      </button>
                    </div>
                    <div className="me-two">
                      {[
                        "Слева, %",
                        "Сверху, %",
                        "Ширина слоя, %",
                        "Высота слоя, %",
                      ].map((name, k) => (
                        <Numeric
                          key={name}
                          name={name}
                          value={selectedVideo.box[k] * 100}
                          step={1}
                          min={k < 2 ? -198 : 4}
                          max={k < 2 ? 98 : 200}
                          change={(n) => {
                            const box: Box = [...selectedVideo.box];
                            box[k] = n / 100;
                            editVideo(vi, { box: boundedBox(box) });
                          }}
                        />
                      ))}
                    </div>
                    <div className="me-video-actions">
                      <button
                        disabled={vi === videos.length - 1}
                        onClick={() =>
                          editVideos(
                            [
                              ...videos.filter((_, i) => i !== vi),
                              selectedVideo,
                            ],
                            videos.length - 1,
                          )
                        }
                      >
                        На передний план
                      </button>
                      <button
                        disabled={vi === 0}
                        onClick={() =>
                          editVideos(
                            [
                              selectedVideo,
                              ...videos.filter((_, i) => i !== vi),
                            ],
                            0,
                          )
                        }
                      >
                        На задний план
                      </button>
                      <button
                        disabled={videos.length === 1}
                        onClick={() =>
                          editVideos(
                            videos.filter((_, i) => i !== vi),
                            vi - 1,
                          )
                        }
                      >
                        Удалить слой
                      </button>
                    </div>
                  </>
                )}
                <label>
                  Шаблон
                  <select
                    value={cut.layout}
                    onChange={(e) => {
                      if (e.target.value === "layers") editVideos(videos);
                      else {
                        pickVideo(0);
                        updateCut(layout(cut, e.target.value));
                      }
                    }}
                  >
                    <option value="layers">Свободные видеослои</option>
                    <option value="wide">Исходный кадр целиком</option>
                    <option value="center">Вертикальный крупный план</option>
                    <option value="face">Слежение за лицом</option>
                    <option value="vtuber">Игра сверху · модель снизу</option>
                    <option value="split">Модель сверху · игра снизу</option>
                  </select>
                </label>
                {!cut.video_layers && (
                  <>
                    {dual && (
                      <>
                        <div className="me-chips">
                          {(["game", "avatar"] as const).map((p, i) => (
                            <button
                              key={p}
                              aria-pressed={panel === p}
                              onClick={() => {
                                pickPanel(p);
                                pickVideo(i);
                              }}
                            >
                              {["Геймплей", "Модель / камера"][i]}
                            </button>
                          ))}
                        </div>
                        <Slider
                          name="Высота верхней панели"
                          min={20}
                          max={80}
                          value={(cut.view?.divider ?? 0.5) * 100}
                          step={1}
                          suffix="%"
                          change={(v) => {
                            const base = cut.panels
                              ? cut
                              : layout(cut, cut.layout);
                            updateCut({
                              ...base,
                              view: { ...base.view, divider: v / 100 },
                            });
                          }}
                        />
                      </>
                    )}
                    <Slider
                      name="Масштаб"
                      min={25}
                      max={800}
                      step={1}
                      value={move[2] * 100}
                      suffix="%"
                      change={(v) => adjust([move[0], move[1], v / 100])}
                    />
                    <Slider
                      name="Центр кадра по X"
                      min={-100}
                      max={100}
                      step={1}
                      value={move[0] * 100}
                      suffix="%"
                      change={(v) => adjust([v / 100, move[1], move[2]])}
                    />
                    <Slider
                      name="Центр кадра по Y"
                      min={-100}
                      max={100}
                      step={1}
                      value={move[1] * 100}
                      suffix="%"
                      change={(v) => adjust([move[0], v / 100, move[2]])}
                    />
                    <small>
                      Ползунки меняют область исходника внутри панели.
                    </small>
                    <SourceRegion
                      key={[at.index, cut.layout, panel, sourceTime].join("-")}
                      read={() =>
                        api.manualSource({ ...project, time: sourceTime })
                      }
                      initial={
                        dual && cut.panels
                          ? (cut.panels[
                              panel === "avatar" ? "avatar" : "game"
                            ][0].slice(1) as Box)
                          : (cut.region ?? [0, 0, 1, 1])
                      }
                      apply={(box) => {
                        const base =
                          dual && !cut.panels ? layout(cut, cut.layout) : cut;
                        const view = { ...base.view };
                        delete view[panel];
                        if (dual && base.panels)
                          updateCut({
                            ...base,
                            view,
                            panels: { ...base.panels, [panel]: [[0, ...box]] },
                          });
                        else updateCut({ ...base, region: box, view });
                      }}
                    />
                    <button
                      onClick={() => {
                        const v = { ...cut.view };
                        delete v[panel];
                        updateCut({ ...cut, view: v });
                      }}
                    >
                      Сбросить положение и масштаб
                    </button>
                  </>
                )}
                <label>
                  Цветокоррекция
                  <select
                    value={cut.effect}
                    onChange={(e) =>
                      updateCut({ ...cut, effect: e.target.value })
                    }
                  >
                    <option value="none">Исходные цвета</option>
                    <option value="contrast">Усилить контраст</option>
                  </select>
                </label>
              </>
            )}
            {tab === "Субтитры" && (
              <>
                <h3>Речь и субтитры</h3>
                <label className="me-check">
                  <input
                    type="checkbox"
                    checked={style.visible}
                    onChange={(e) =>
                      patch({
                        caption_style: { ...style, visible: e.target.checked },
                      })
                    }
                  />{" "}
                  Показывать субтитры
                </label>
                <label>
                  Оформление
                  <select
                    value={clip.subtitles}
                    onChange={(e) =>
                      patch({
                        subtitles: e.target.value as Montage["subtitles"],
                      })
                    }
                  >
                    <option value="highlight">Подсветка слов</option>
                    <option value="plain">Обычный текст</option>
                  </select>
                </label>
                <Typography
                  value={style}
                  change={(p) => patch({ caption_style: { ...style, ...p } })}
                />
                <h3>Реплики фрагмента {at.index + 1}</h3>
                <small>Время начала и конца в исходной записи, секунды.</small>
                {clip.captions.map(
                  (c, i) =>
                    c[1] > cut.start &&
                    c[0] < cut.end && (
                      <div className="me-cue" key={i}>
                        <div className="me-cuerow">
                          <button
                            aria-label={"Перейти к реплике " + (i + 1)}
                            onClick={() =>
                              go(at.offset + Math.max(0, c[0] - cut.start))
                            }
                          >
                            ▷
                          </button>
                          <input
                            aria-label={"Текст реплики " + (i + 1)}
                            maxLength={500}
                            value={c[2]}
                            onChange={(e) =>
                              alterCue(i, [c[0], c[1], e.target.value])
                            }
                          />
                          <button
                            aria-label={"Удалить реплику " + (i + 1)}
                            onClick={() =>
                              patch({
                                captions: clip.captions.filter(
                                  (_, n) => n !== i,
                                ),
                              })
                            }
                          >
                            ×
                          </button>
                        </div>
                        <div className="me-two">
                          <Numeric
                            name="Начало реплики"
                            value={c[0]}
                            min={0}
                            max={c[1] - 0.001}
                            change={(n) => alterCue(i, [n, c[1], c[2]])}
                          />
                          <Numeric
                            name="Конец реплики"
                            value={c[1]}
                            min={c[0] + 0.001}
                            max={sourceDuration}
                            change={(n) => alterCue(i, [c[0], n, c[2]])}
                          />
                        </div>
                      </div>
                    ),
                )}
                <button
                  onClick={() => {
                    const start = Math.max(
                      cut.start,
                      Math.min(sourceTime, cut.end - 0.2),
                    );
                    patch({
                      captions: [
                        ...clip.captions,
                        [
                          start,
                          Math.min(start + 1, cut.end),
                          "Новая реплика",
                        ] as Cue,
                      ].sort((a, b) => a[0] - b[0]),
                    });
                  }}
                >
                  + Реплика у курсора
                </button>
                <button
                  onClick={() =>
                    void task("Распознавание русской речи…", async () => {
                      const words = await api.manualRecognize({
                        ...project,
                        cuts: [cut],
                      });
                      const add = words.filter(
                        (w) =>
                          !clip.captions.some(
                            (c) => c[0] < w[1] && c[1] > w[0],
                          ),
                      );
                      if (!add.length) {
                        setError(
                          words.length
                            ? "Все распознанные слова уже есть в субтитрах."
                            : "В этом фрагменте речь не распознана.",
                        );
                        return;
                      }
                      patch({
                        captions: [...clip.captions, ...add].sort(
                          (a, b) => a[0] - b[0],
                        ),
                      });
                    })
                  }
                >
                  Распознать пропущенную речь
                </button>
              </>
            )}
            {tab === "Титры" && (
              <>
                <h3>Текст поверх видео</h3>
                <label>
                  Вступительная надпись
                  <input
                    maxLength={110}
                    value={clip.hook}
                    onChange={(e) => patch({ hook: e.target.value })}
                  />
                </label>
                <button
                  onClick={() => {
                    const start = Math.max(0, Math.min(time, total - 0.1));
                    pickLayer(clip.texts.length);
                    go(start);
                    patch({
                      texts: [
                        ...clip.texts,
                        {
                          start,
                          end: Math.min(total, start + 3),
                          text: "Новый титр",
                          x: 0.5,
                          y: 0.35,
                          size: 76,
                          color: "#ffffff",
                        },
                      ],
                    });
                  }}
                >
                  + Добавить титр
                </button>
                {!!clip.texts.length && (
                  <>
                    <label>
                      Текстовый слой
                      <select
                        value={li}
                        onChange={(e) => {
                          const i = +e.target.value;
                          pickLayer(i);
                          go(clip.texts[i].start);
                        }}
                      >
                        {clip.texts.map((s, i) => (
                          <option key={i} value={i}>
                            {i + 1} · {s.text.slice(0, 32)}
                          </option>
                        ))}
                      </select>
                    </label>
                    <label>
                      Текст титра
                      <textarea
                        maxLength={1000}
                        rows={3}
                        value={layer.text}
                        onChange={(e) => alterLayer({ text: e.target.value })}
                      />
                    </label>
                    <div className="me-two">
                      <Numeric
                        name="Появление, с"
                        value={layer.start}
                        min={0}
                        max={layer.end - 0.01}
                        change={(start) => alterLayer({ start })}
                      />
                      <Numeric
                        name="Исчезновение, с"
                        value={layer.end}
                        min={layer.start + 0.01}
                        max={total}
                        change={(end) => alterLayer({ end })}
                      />
                    </div>
                    <Typography value={layer} change={alterLayer} />
                    <button
                      onClick={() =>
                        patch({ texts: clip.texts.filter((_, i) => i !== li) })
                      }
                    >
                      Удалить титр
                    </button>
                  </>
                )}
              </>
            )}
            {tab === "Фрагмент" && (
              <>
                <h3>Фрагмент {at.index + 1}</h3>
                <label>
                  Название клипа
                  <input
                    value={clip.title}
                    maxLength={150}
                    onChange={(e) => patch({ title: e.target.value })}
                  />
                </label>
                <div className="me-two">
                  <Numeric
                    name="Начало в исходнике, с"
                    value={cut.start}
                    min={0}
                    max={cut.end - 0.04}
                    change={(v) => {
                      const cuts = [...clip.cuts];
                      cuts[at.index] = trimCut(cut, v, cut.end);
                      replaceCuts(cuts, at.offset);
                    }}
                  />
                  <Numeric
                    name="Конец в исходнике, с"
                    value={cut.end}
                    min={cut.start + 0.04}
                    max={sourceDuration}
                    change={(v) => updateCut(trimCut(cut, cut.start, v))}
                  />
                </div>
                <button
                  disabled={
                    sourceTime - cut.start < 0.04 ||
                    cut.end - sourceTime < 0.04 ||
                    clip.cuts.length >= 256
                  }
                  onClick={() => {
                    const list = [...clip.cuts];
                    list.splice(
                      at.index,
                      1,
                      trimCut(cut, cut.start, sourceTime),
                      trimCut(cut, sourceTime, cut.end),
                    );
                    replaceCuts(list);
                  }}
                >
                  Разрезать у курсора
                </button>
                <div className="me-two">
                  <button disabled={!at.index} onClick={() => swap(-1)}>
                    ← Сдвинуть раньше
                  </button>
                  <button
                    disabled={at.index === clip.cuts.length - 1}
                    onClick={() => swap(1)}
                  >
                    Сдвинуть позже →
                  </button>
                </div>
                <button
                  disabled={clip.cuts.length >= 256}
                  onClick={() => {
                    const start = cut.end + 0.1 < sourceDuration ? cut.end : 0;
                    replaceCuts(
                      [
                        ...clip.cuts,
                        {
                          start,
                          end: Math.min(start + 5, sourceDuration),
                          layout: "wide",
                          anchor: 0.5,
                          zoom: 1,
                          effect: "none",
                        },
                      ],
                      total,
                    );
                  }}
                >
                  + Добавить фрагмент
                </button>
                <button
                  disabled={clip.cuts.length === 1}
                  onClick={() =>
                    replaceCuts(
                      clip.cuts.filter((_, i) => i !== at.index),
                      at.offset,
                    )
                  }
                >
                  Удалить фрагмент
                </button>
              </>
            )}
          </fieldset>
        </div>
      </div>
      <div className="me-timeline">
        <div>
          <h3>Монтажная шкала</h3>
          <small>В исходнике {stamp(sourceTime)}</small>
        </div>
        <input
          aria-label="Курсор монтажной шкалы"
          disabled={!!busy}
          type="range"
          min={0}
          max={total}
          step={0.01}
          value={time}
          onChange={(e) => go(+e.target.value)}
        />
        <div className="me-segments">
          {clip.cuts.map((c, i) => {
            const start = elapsed;
            elapsed += c.end - c.start;
            return (
              <button
                key={i}
                disabled={!!busy}
                aria-pressed={at.index === i}
                style={{ flexGrow: c.end - c.start }}
                onClick={() => go(start)}
                title={stamp(c.start) + " – " + stamp(c.end)}
              >
                Фрагмент {i + 1}
                <small>{stamp(c.end - c.start)}</small>
              </button>
            );
          })}
        </div>
      </div>
      <div className="me-status" role="status">
        {busy || error || frameError || draftNote || "Локальный монтаж"}
      </div>
    </section>
  );
}
