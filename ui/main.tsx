import { useCallback, useEffect, useRef, useState } from "react";
import { createRoot } from "react-dom/client";
import { ManualEditor } from "./ManualEditor";
import type { ManualBridge, Target } from "./montage";
import "./studio.css";

type Cut = {
  start: number;
  end: number;
  layout: string;
  zoom: number;
  panel_fallback?: string;
};
type Clip = {
  template?: string;
  title: string;
  description: string;
  thumbnail: string;
  hashtags: string[];
  reason: string;
  score: number;
  cuts: Cut[];
};
type Project = {
  id: string;
  name: string;
  stage: string;
  state: string;
  progress: number;
  revision: string;
  pending: {
    settings: Omit<Settings, "key"> & {
      command?: string;
      indices?: number[];
      revision_template?: string;
      revision_pace?: string;
    };
    ready: number;
    planned: number | null;
    revision: string;
  } | null;
  clips: Clip[];
  info: {
    duration: number;
    width: number;
    height: number;
    displayAspect?: number;
  };
};
type State = {
  projects: Project[];
  models: string[];
  notice: string;
  busy: boolean;
  auth: {
    active: string;
    accounts: { id: string; label: string; signedIn: boolean }[];
  };
};
type Settings = {
  key: string;
  mode: string;
  style: string;
  custom_style: string;
  count: number | null;
  device: string;
  model: string;
  pace: string;
  template: string;
  layout_brief: string;
};
type Revision = {
  key: string;
  revision: string;
  indices: number[];
  command: string;
  pace: string;
  model: string;
  template: string;
  layout_brief: string;
};
interface Bridge extends ManualBridge {
  state(): Promise<State>;
  importFile(): Promise<string | null>;
  drop(file: File): Promise<string>;
  run(p: Settings): Promise<void>;
  revise(p: Revision): Promise<void>;
  resume(key: string): Promise<void>;
  login(client: string): Promise<void>;
  verify(): Promise<void>;
  logout(): Promise<void>;
  usage(): Promise<void>;
  export(key: string): Promise<string | null>;
  onChange(fn: () => void): () => void;
}
declare global {
  interface Window {
    studio: Bridge;
  }
}
const api = window.studio;
const time = (sec: number) =>
  new Date(Math.floor(sec) * 1000)
    .toISOString()
    .slice(sec >= 3600 ? 11 : 14, 19);
const status: Record<string, string> = {
  idle: "Импортирован",
  error: "Требует внимания",
  done: "Готово",
  running: "В работе",
  empty: "Моменты не найдены",
};
const format: Record<string, string> = {
  layers: "Свободные видеослои",
  vtuber: "Геймплей сверху · Витубер снизу",
  face: "За лицом",
  split: "Игра и вебка",
  center: "Крупный план",
  wide: "Общий план",
};
const templates: Record<string, string> = {
  free: "Свободный шаблон",
  vtuber: "Витубер · игра сверху, модель снизу",
  wide: "Исходный кадр целиком",
};
const fallbackLabels: Record<string, string> = {
  no_avatar: "модель не видна",
  no_game: "геймплей не виден",
  unclear: "области не удалось уверенно разделить",
};
function TemplatePicker({
  id,
  value,
  setValue,
  note,
  setNote,
  disabled,
  revision = false,
}: {
  id: string;
  value: string;
  setValue: (v: string) => void;
  note: string;
  setNote: (v: string) => void;
  disabled: boolean;
  revision?: boolean;
}) {
  return (
    <>
      <label htmlFor={id}>Шаблон компоновки</label>
      <select
        id={id}
        value={value}
        onChange={(e) => setValue(e.target.value)}
        disabled={disabled}
      >
        {revision && <option value="keep">Как в каждом клипе</option>}
        {Object.entries(templates).map(([key, title]) => (
          <option key={key} value={key}>
            {title}
          </option>
        ))}
      </select>
      {value === "free" && (
        <>
          <label htmlFor={id + "-note"}>
            Пожелания к кадру · необязательно
          </label>
          <textarea
            id={id + "-note"}
            value={note}
            onChange={(e) => setNote(e.target.value)}
            disabled={disabled}
            rows={2}
            maxLength={2000}
            placeholder="Например, во время диалога покажи общий план"
          />
        </>
      )}
      {value === "vtuber" && (
        <p className="hint">
          Две равные панели. Сверху — игровое действие крупнее, снизу — вся
          видимая модель.
        </p>
      )}
    </>
  );
}
const modes = [
  ["economy", "Экономный"],
  ["balanced", "Баланс"],
  ["maximum", "Максимум"],
];
const paces = [
  ["calm", "Спокойная"],
  ["rhythmic", "Ритмичная"],
  ["energetic", "Энергичная"],
];
const emptyState: State = {
  projects: [],
  models: [],
  notice: "",
  busy: false,
  auth: { active: "", accounts: [] },
};

function ClipResults({
  project,
  index,
  select,
  locked,
  onManual,
  onApply,
}: {
  project: Project;
  index: number;
  select: (i: number) => void;
  locked: boolean;
  onManual: (i: number) => void;
  onApply: (
    indices: number[],
    command: string,
    pace: string,
    template: string,
    note: string,
  ) => void;
}) {
  const [scope, setScope] = useState("current");
  const [checked, setChecked] = useState<number[]>([]);
  const [command, setCommand] = useState("");
  const [pace, setPace] = useState("keep");
  const [template, setTemplate] = useState("keep");
  const [layoutNote, setLayoutNote] = useState("");
  const field = useRef<HTMLTextAreaElement>(null);
  const current = index >= 0 ? index : 0;
  const all = project.clips.map((_, i) => i);
  const targets =
    scope === "all" ? all : scope === "selected" ? checked : [current];
  const disabled = locked || !!project.pending;
  return (
    <>
      <div className="cards">
        {project.clips.map((c, i) => (
          <article key={i} className={index === i ? "current" : ""}>
            <button className="cliptitle" onClick={() => select(i)}>
              <strong>{c.title}</strong>
              <span>▶</span>
            </button>
            {c.reason && (
              <small>
                Потенциал {c.score}/100 · {c.reason}
              </small>
            )}
            {c.description && <p>{c.description}</p>}
            {c.hashtags.length > 0 && (
              <div className="tags">{c.hashtags.join(" ")}</div>
            )}
            {c.thumbnail && (
              <div className="cover">Текст обложки · {c.thumbnail}</div>
            )}
            {c.template && (
              <div className="cover">Компоновка · {templates[c.template]}</div>
            )}
            {c.cuts.some((cut) => cut.panel_fallback) && (
              <div className="cover">
                Общий план на склейках ·{" "}
                {c.cuts
                  .flatMap((cut, n) =>
                    cut.panel_fallback
                      ? [`№ ${n + 1} (${fallbackLabels[cut.panel_fallback]})`]
                      : [],
                  )
                  .join(", ")}
              </div>
            )}
            <button
              className="manual-open"
              disabled={disabled}
              onClick={() => onManual(i)}
            >
              Открыть в редакторе
            </button>
            <button
              className="edit-one"
              disabled={disabled}
              aria-label={`Править клип ${i + 1}: ${c.title}`}
              onClick={() => {
                select(i);
                setScope("current");
                field.current?.focus();
              }}
            >
              Править клип
            </button>
          </article>
        ))}
      </div>
      <section className="clip-edits" aria-labelledby="edits-title">
        <h3 id="edits-title">Правки с GPT</h3>
        <div className="edit-controls">
          <label>
            К каким клипам применить
            <select
              value={scope}
              disabled={disabled}
              onChange={(e) => setScope(e.target.value)}
            >
              <option value="current">
                К одному · № {current + 1} · {project.clips[current]?.title}
              </option>
              <option value="selected">К выбранным</option>
              <option value="all">Ко всем ({all.length})</option>
            </select>
          </label>
          <label>
            Динамика правки
            <select
              value={pace}
              disabled={disabled}
              onChange={(e) => setPace(e.target.value)}
            >
              <option value="keep">Как в исходном клипе</option>
              {paces.map(([v, t]) => (
                <option key={v} value={v}>
                  {t}
                </option>
              ))}
            </select>
          </label>
        </div>
        {scope === "selected" && (
          <fieldset className="edit-selection">
            <legend>Клипы для правки</legend>
            {project.clips.map((c, i) => (
              <label key={i}>
                <input
                  type="checkbox"
                  disabled={disabled}
                  checked={checked.includes(i)}
                  onChange={() =>
                    setChecked((previous) =>
                      previous.includes(i)
                        ? previous.filter((v) => v !== i)
                        : [...previous, i],
                    )
                  }
                />
                № {i + 1} · {c.title}
              </label>
            ))}
          </fieldset>
        )}
        <TemplatePicker
          id="revision-template"
          value={template}
          setValue={setTemplate}
          note={layoutNote}
          setNote={setLayoutNote}
          disabled={disabled}
          revision
        />
        <label htmlFor="clip-command">
          Что изменить?
          {template !== "keep" || pace !== "keep" ? " · необязательно" : ""}
        </label>
        <textarea
          ref={field}
          id="clip-command"
          rows={3}
          maxLength={2000}
          disabled={disabled}
          value={command}
          onChange={(e) => setCommand(e.target.value)}
          placeholder="Например, на словах «смотри справа» оставь героя в кадре. Сократи паузу перед реакцией."
        />
        <button
          className="primary"
          disabled={
            disabled ||
            !targets.length ||
            (!command.trim() && template === "keep" && pace === "keep")
          }
          onClick={() =>
            onApply(
              targets,
              command.trim(),
              pace,
              template,
              template === "free" ? layoutNote.trim() : "",
            )
          }
        >
          Применить правку · {targets.length}
        </button>
      </section>
    </>
  );
}

function App() {
  const [data, setData] = useState<State>(emptyState);
  const [key, setKey] = useState("");
  const [index, select] = useState(-1);
  const [manualTarget, setManualTarget] = useState<Target | null>(null);
  const [mode, setMode] = useState("balanced");
  const [style, setStyle] = useState("story");
  const [pace, setPace] = useState("rhythmic");
  const [template, setTemplate] = useState("free");
  const [layoutNote, setLayoutNote] = useState("");
  const [customStyle, setCustomStyle] = useState("");
  const [autoCount, setAutoCount] = useState(true);
  const [countText, setCountText] = useState("3");
  const [device, setDevice] = useState("auto");
  const [model, setModel] = useState("");
  const [client, setClient] = useState("");
  const [account, showAccount] = useState(false);
  const [welcome, setWelcome] = useState(false);
  const [working, setWorking] = useState(false);
  const [drag, setDrag] = useState(false);
  const [message, setMessage] = useState("");
  const [mediaError, setMediaError] = useState(false);
  const video = useRef<HTMLVideoElement>(null);
  const requests = useRef(0);
  const active = data.projects.find((p) => p.id === key) ?? data.projects[0];
  const pending = active?.pending;
  const count = autoCount ? null : Number(countText);
  const countValid =
    count === null || (Number.isSafeInteger(count) && count >= 1);
  useEffect(() => {
    if (!pending) return;
    const s = pending.settings;
    setStyle(s.style);
    setPace(s.pace || "rhythmic");
    setTemplate(s.template || "free");
    setLayoutNote(s.layout_brief || "");
    setCustomStyle(s.custom_style);
    setAutoCount(s.count === null);
    setCountText(String(s.count ?? 3));
    setMode(s.mode);
    setDevice(s.device);
    setModel(s.model);
  }, [active?.id, pending?.revision]);
  const clip = active?.clips[index];
  const src = active
    ? "streamclip://media/" +
      active.id +
      "/" +
      (clip ? active.revision + "/" + index : "source")
    : "";
  const locked = data.busy || working;
  function openManual(i: number | null) {
    if (!active) return;
    video.current?.pause();
    setManualTarget({ key: active.id, revision: active.revision, index: i });
  }
  const verified = data.models.length > 0;
  const currentAccount = data.auth.accounts.find(
    (a) => a.id === data.auth.active,
  );
  const refresh = useCallback(async () => {
    const seq = ++requests.current;
    try {
      const state = await api.state();
      if (seq === requests.current) setData(state);
    } catch (e) {
      setMessage(String(e).replace(/^.*?Error: /, ""));
    }
  }, []);
  useEffect(() => {
    void refresh();
    const reload = () => void refresh();
    const unsubscribe = api.onChange(reload);
    window.addEventListener("focus", reload);
    return () => {
      unsubscribe();
      window.removeEventListener("focus", reload);
    };
  }, [refresh]);
  useEffect(() => {
    setMediaError(false);
  }, [src]);
  useEffect(() => {
    setClient(data.auth.active);
  }, [data.auth.active]);
  useEffect(() => {
    if (
      verified &&
      data.auth.active &&
      !localStorage.getItem("plan-confirmed-" + data.auth.active)
    ) {
      setWelcome(true);
      showAccount(true);
    }
  }, [verified, data.auth.active]);
  function closeAccount() {
    if (welcome)
      localStorage.setItem("plan-confirmed-" + data.auth.active, "1");
    setWelcome(false);
    showAccount(false);
  }
  const seen = useRef<Record<string, string>>({});
  const reviewTarget = useRef<{ revision: string; index: number } | null>(null);
  useEffect(() => {
    if (!active) return;
    const targets = active.pending?.settings.indices;
    if (active.pending && targets?.length) {
      reviewTarget.current = {
        revision: active.pending.revision,
        index: targets.includes(index) ? index : targets[0],
      };
    }
    if (active.revision && seen.current[active.id] !== active.revision) {
      seen.current[active.id] = active.revision;
      select(
        reviewTarget.current?.revision === active.revision
          ? reviewTarget.current.index
          : 0,
      );
    }
  }, [active?.id, active?.revision, active?.pending?.revision, index]);
  async function act(task: () => Promise<unknown>) {
    setMessage("");
    setWorking(true);
    try {
      await task();
    } catch (e) {
      setMessage(String(e).replace(/^.*?Error: /, ""));
    } finally {
      await refresh();
      setWorking(false);
    }
  }
  function importVideo(file?: File) {
    void act(async () => {
      const id = file ? await api.drop(file) : await api.importFile();
      if (id) {
        setKey(id);
        select(-1);
      }
    });
  }
  function pickProject(id: string) {
    setKey(id);
    select(-1);
    setMessage("");
  }
  function start() {
    if (!active) return;
    if (!verified && !currentAccount?.signedIn) {
      showAccount(true);
      return;
    }
    if (
      pending &&
      !window.confirm(
        "Начать новую генерацию с выбранными настройками? Текущая точка восстановления будет заменена.",
      )
    )
      return;
    void act(() =>
      api.run({
        key: active.id,
        mode,
        pace,
        template,
        layout_brief: template === "free" ? layoutNote.trim() : "",
        style,
        custom_style: style === "free" ? customStyle : "",
        count,
        device,
        model: data.models.includes(model) ? model : data.models[0] || "",
      }),
    );
  }
  const notice = message || data.notice;
  return (
    <div
      className="shell"
      onDragOver={(e) => {
        e.preventDefault();
        if (!manualTarget && e.dataTransfer.types.includes("Files"))
          setDrag(true);
      }}
      onDrop={(e) => {
        e.preventDefault();
        setDrag(false);
        if (e.dataTransfer.files[0] && !working && !manualTarget)
          importVideo(e.dataTransfer.files[0]);
      }}
    >
      <header>
        <div className="brand">
          <span className="brandmark" aria-hidden="true">
            ◩
          </span>
          StreamClip <b>AI</b>
        </div>
        <span className="headrule" />
        <span className="product">Монтажная студия</span>
        <button
          className={"account " + (verified ? "online" : "")}
          onClick={() => showAccount(true)}
        >
          <i />
          {currentAccount?.signedIn
            ? "Вход в ChatGPT сохранён"
            : "Подключить ChatGPT"}
        </button>
      </header>
      <aside>
        <div className="section-title">
          <h2>Проекты</h2>
          <span>{data.projects.length}</span>
        </div>
        <button
          className="import"
          disabled={working}
          onClick={() => importVideo()}
        >
          ＋ Импорт записи
        </button>
        <nav>
          {data.projects.map((p) => (
            <button
              className={"project " + (active?.id === p.id ? "selected" : "")}
              key={p.id}
              onClick={() => pickProject(p.id)}
            >
              <span className="filemark">▤</span>
              <span>
                <strong>{p.name}</strong>
                <small>
                  {time(p.info.duration)} · {status[p.state]}
                </small>
              </span>
            </button>
          ))}
        </nav>
        <div className="local">
          <i /> Локальная студия
        </div>
      </aside>
      <main>
        <div className="workspacehead">
          <div>
            <div className="eyebrow">Рабочая область</div>
            <h1>{active?.name || "Новый проект"}</h1>
          </div>
          {active && (
            <div className="workspace-actions">
              <button
                disabled={locked || !!pending}
                onClick={() => openManual(null)}
              >
                Создать клип вручную
              </button>
              <button
                disabled={!active.clips.length || working}
                onClick={() =>
                  void act(async () => {
                    const out = await api.export(active.id);
                    if (out) setMessage("Клипы сохранены в " + out);
                  })
                }
              >
                ↗ Экспорт
              </button>
            </div>
          )}
        </div>
        <div className="columns">
          <section className="viewer">
            <div className="panelhead">
              <h2>Просмотр</h2>
              <span>
                {clip
                  ? "9:16 · MP4"
                  : active
                    ? active.info.width + " × " + active.info.height
                    : "Нет записи"}
              </span>
            </div>
            <div className={"screen " + (!active ? "vacant" : "")}>
              {active ? (
                <>
                  <video
                    key={src}
                    ref={video}
                    src={src}
                    controls
                    preload="metadata"
                    onError={() => setMediaError(true)}
                  />
                  {mediaError && (
                    <div className="codec">
                      Предпросмотр этого формата недоступен. Запись можно
                      обработать через FFmpeg.
                    </div>
                  )}
                </>
              ) : (
                <div className="empty">
                  <div className="frame" aria-hidden="true">
                    <span>▶</span>
                  </div>
                  <h3>Добавьте запись стрима</h3>
                  <p>Перетащите сюда видео или выберите файл</p>
                  <button className="light" onClick={() => importVideo()}>
                    Выбрать видео
                  </button>
                  <small>MP4 · MKV · MOV · WEBM</small>
                </div>
              )}
            </div>
            {active && (
              <div className="sourcebar">
                <button
                  className={!clip ? "active" : ""}
                  onClick={() => select(-1)}
                >
                  Исходник
                </button>
                {active.clips.map((_, i) => (
                  <button
                    key={i}
                    onClick={() => select(i)}
                    className={index === i ? "active" : ""}
                  >
                    Клип {i + 1}
                  </button>
                ))}
              </div>
            )}
            <div className="timeline">
              <div className="subhead">
                <h2>{clip ? "Монтажный план" : "Длительность записи"}</h2>
                <span className="mono">
                  {time(
                    clip
                      ? clip.cuts.reduce((n, c) => n + c.end - c.start, 0)
                      : active?.info.duration || 0,
                  )}
                </span>
              </div>
              <div className="ruler" />
              <div className="track">
                {clip ? (
                  clip.cuts.map((c, i) => (
                    <button
                      key={i}
                      style={{ flexGrow: c.end - c.start }}
                      title={
                        format[c.layout] +
                        " · " +
                        time(c.start) +
                        " — " +
                        time(c.end)
                      }
                      onClick={() => {
                        if (video.current)
                          video.current.currentTime = clip.cuts
                            .slice(0, i)
                            .reduce((n, v) => n + v.end - v.start, 0);
                      }}
                    >
                      {time(c.start)} · {format[c.layout]}
                    </button>
                  ))
                ) : (
                  <div className={active ? "source-track" : "blank-track"} />
                )}
              </div>
            </div>
          </section>
          <section className="settings">
            <div className="panelhead">
              <h2>Монтаж</h2>
              <span>9:16</span>
            </div>
            <div className="settings-body">
              <label>Качество анализа</label>
              <div className="modes">
                {modes.map(([k, n]) => (
                  <button
                    key={k}
                    disabled={locked}
                    className={k === mode ? "chosen" : ""}
                    onClick={() => setMode(k)}
                  >
                    {n}
                  </button>
                ))}
              </div>
              <p className="hint">
                {mode === "economy"
                  ? "Быстрый разбор записи"
                  : mode === "balanced"
                    ? "Подробный разбор записи"
                    : "Больше кадров для анализа"}
              </p>
              <TemplatePicker
                id="generation-template"
                value={template}
                setValue={setTemplate}
                note={layoutNote}
                setNote={setLayoutNote}
                disabled={locked}
              />
              <label htmlFor="pace">Динамика монтажа</label>
              <select
                id="pace"
                disabled={locked}
                value={pace}
                onChange={(e) => setPace(e.target.value)}
              >
                {paces.map(([v, t]) => (
                  <option key={v} value={v}>
                    {t}
                  </option>
                ))}
              </select>
              <label htmlFor="style">Стиль клипа</label>
              <select
                id="style"
                value={style}
                onChange={(e) => setStyle(e.target.value)}
                disabled={locked}
              >
                <option value="story">История с развязкой</option>
                <option value="game">Игровой момент</option>
                <option value="reaction">Живая реакция</option>
                <option value="free">Свободный стиль</option>
              </select>
              {style === "free" && (
                <>
                  <label htmlFor="brief">Как смонтировать клип?</label>
                  <textarea
                    id="brief"
                    rows={3}
                    maxLength={2000}
                    value={customStyle}
                    disabled={locked}
                    onChange={(e) => setCustomStyle(e.target.value)}
                    placeholder="Например, оставь паузу перед панчем и приблизь лицо на реакции"
                  />
                  <p className="hint">
                    Оставьте поле пустым, чтобы GPT сам выбрал подачу.
                  </p>
                </>
              )}
              <label htmlFor="quantity">Количество клипов</label>
              <select
                id="quantity"
                value={autoCount ? "auto" : "manual"}
                disabled={locked}
                onChange={(e) => setAutoCount(e.target.value === "auto")}
              >
                <option value="auto">Авто · решает GPT</option>
                <option value="manual">Задать количество</option>
              </select>
              {!autoCount && (
                <>
                  <label htmlFor="count">Сколько клипов подготовить?</label>
                  <input
                    id="count"
                    type="number"
                    min={1}
                    step={1}
                    value={countText}
                    disabled={locked}
                    onChange={(e) => setCountText(e.target.value)}
                  />
                  <p className="hint">
                    {countValid
                      ? "Если разных моментов меньше, студия покажет фактическое количество."
                      : "Введите целое число от 1."}
                  </p>
                </>
              )}
              <label htmlFor="device">Ускорение</label>
              <select
                id="device"
                value={device}
                onChange={(e) => setDevice(e.target.value)}
                disabled={locked}
              >
                <option value="auto">Авто · GPU при наличии</option>
                <option value="cpu">Только процессор</option>
              </select>
              {verified && (
                <>
                  <label htmlFor="model">Модель ChatGPT</label>
                  <select
                    id="model"
                    value={data.models.includes(model) ? model : data.models[0]}
                    onChange={(e) => setModel(e.target.value)}
                    disabled={locked}
                  >
                    {data.models.map((m) => (
                      <option key={m}>{m}</option>
                    ))}
                  </select>
                  <button
                    className="usage"
                    onClick={() => void act(() => api.usage())}
                  >
                    Подписка ChatGPT · Управление лимитом ↗
                  </button>
                </>
              )}
              <dl>
                <div>
                  <dt>Язык речи</dt>
                  <dd>Русский</dd>
                </div>
                <div>
                  <dt>Субтитры</dt>
                  <dd>В кадре</dd>
                </div>
                <div>
                  <dt>Звук</dt>
                  <dd>Без цензуры</dd>
                </div>
                <div>
                  <dt>Экспорт</dt>
                  <dd>1080 × 1920</dd>
                </div>
              </dl>
              <p className="disclosure">
                Для отбора моментов в ChatGPT отправятся текст речи и
                уменьшенные кадры. Распознавание и экспорт выполняются на
                компьютере.
              </p>
              {pending && (
                <>
                  {pending.settings.indices && (
                    <p className="hint">
                      Правка клипов{" "}
                      {pending.settings.indices?.map((i) => i + 1).join(", ")} ·{" "}
                      {pending.settings.command ||
                        templates[pending.settings.revision_template || ""] ||
                        "Изменение динамики"}
                    </p>
                  )}
                  <p className="hint">
                    {pending.planned === null
                      ? "Сохранены настройки и завершённые этапы."
                      : `Готово клипов: ${pending.ready} из ${pending.planned}.`}
                  </p>
                  <button
                    className="primary"
                    disabled={locked}
                    onClick={() => {
                      if (
                        pending.planned === null &&
                        !(
                          pending.settings.revision_template === "wide" &&
                          !pending.settings.command &&
                          pending.settings.revision_pace === "keep"
                        ) &&
                        !currentAccount?.signedIn
                      ) {
                        showAccount(true);
                        return;
                      }
                      void act(() => api.resume(active!.id));
                    }}
                  >
                    Возобновить генерацию
                  </button>
                </>
              )}
              <button
                className={pending ? "restart" : "primary"}
                disabled={!active || locked || !countValid}
                onClick={start}
              >
                {active?.state === "running"
                  ? "Идёт монтаж…"
                  : pending
                    ? "Начать заново"
                    : "Смонтировать клипы"}
              </button>
            </div>
          </section>
        </div>
        {active?.stage && (
          <div className={"progress " + active.state} role="status">
            <span>{active.stage}</span>
            {active.state === "running" && (
              <>
                <progress max={100} value={active.progress} />
                <b>{active.progress}%</b>
              </>
            )}
          </div>
        )}
        <section className="results">
          <div className="section-title">
            <h2>Готовые клипы</h2>
            <span>{active?.clips.length || 0}</span>
          </div>
          {active?.clips.length ? (
            <ClipResults
              key={active.id + active.revision}
              project={active}
              index={index}
              select={select}
              locked={locked}
              onManual={openManual}
              onApply={(indices, command, pace, template, note) => {
                if (
                  !verified &&
                  !currentAccount?.signedIn &&
                  !(template === "wide" && !command && pace === "keep")
                ) {
                  showAccount(true);
                  return;
                }
                void act(() =>
                  api.revise({
                    key: active.id,
                    revision: active.revision,
                    indices,
                    command,
                    pace,
                    template,
                    layout_brief: note,
                    model: data.models.includes(model)
                      ? model
                      : data.models[0] || "",
                  }),
                );
              }}
            />
          ) : (
            <p className="noresults">
              После монтажа здесь появятся клипы с заголовками и описаниями.
            </p>
          )}
        </section>
        {notice && !account && (
          <p className="feedback" role="status">
            {notice}
          </p>
        )}
      </main>
      {manualTarget && active && (
        <ManualEditor
          api={api}
          target={manualTarget}
          sourceAspect={
            active.info.displayAspect ?? active.info.width / active.info.height
          }
          sourceDuration={active.info.duration}
          onClose={() => setManualTarget(null)}
          onSaved={() => {
            setManualTarget(null);
            void refresh();
          }}
        />
      )}
      {account && (
        <div className="shade">
          <section
            role="dialog"
            aria-modal="true"
            aria-labelledby="auth-title"
            className="dialog"
          >
            <div className="subhead">
              <h2 id="auth-title">
                {welcome
                  ? "Вы используете подписку ChatGPT"
                  : "Подключение ChatGPT"}
              </h2>
              <button aria-label="Закрыть" onClick={closeAccount}>
                ×
              </button>
            </div>
            {welcome ? (
              <>
                <p>
                  Запросы к GPT расходуют лимит вашего плана. Посмотреть расход
                  и изменить лимит приложения можно в настройках ChatGPT.
                </p>
                <button
                  className="usage"
                  onClick={() => void act(() => api.usage())}
                >
                  Управление лимитом ↗
                </button>
                <button className="light" onClick={closeAccount}>
                  Понятно
                </button>
              </>
            ) : (
              <>
                <p>
                  Разрешите StreamClip AI использовать доступный лимит вашей
                  подписки. Вход откроется в системном браузере.
                </p>
                {data.auth.accounts.length > 0 && (
                  <>
                    <label htmlFor="account">Учётная запись</label>
                    <select
                      id="account"
                      value={client}
                      disabled={locked}
                      onChange={(e) => setClient(e.target.value)}
                    >
                      {data.auth.accounts.map((a) => (
                        <option key={a.id} value={a.id}>
                          {a.label}
                        </option>
                      ))}
                      <option value="">Добавить учётную запись</option>
                    </select>
                  </>
                )}
                <button
                  className="light"
                  disabled={locked}
                  onClick={() => void act(() => api.login(client))}
                >
                  Продолжить с ChatGPT
                </button>
                {currentAccount?.signedIn && (
                  <div className="account-actions">
                    <button
                      disabled={locked}
                      onClick={() => void act(() => api.verify())}
                    >
                      Проверить подписку
                    </button>
                    <button
                      disabled={locked}
                      onClick={() => void act(() => api.logout())}
                    >
                      Выйти
                    </button>
                  </div>
                )}
                {verified && (
                  <p className="success">
                    Подписка подтверждена · {currentAccount?.label}
                  </p>
                )}
                {notice && (
                  <p role="status" className="feedback">
                    {notice}
                  </p>
                )}
                <button
                  className="usage"
                  onClick={() => void act(() => api.usage())}
                >
                  Лимиты в настройках ChatGPT ↗
                </button>
              </>
            )}
          </section>
        </div>
      )}
      {drag && (
        <div className="drop" onDragLeave={() => setDrag(false)}>
          Отпустите файл для импорта
        </div>
      )}
    </div>
  );
}
createRoot(document.getElementById("root")!).render(<App />);
