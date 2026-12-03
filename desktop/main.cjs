const {
  app,
  BrowserWindow,
  dialog,
  ipcMain,
  protocol,
  session,
  shell,
} = require("electron");
const path = require("node:path");
const { spawn, execFile } = require("node:child_process");
const readline = require("node:readline");
const { mediaResponse } = require("./media.cjs");

app.commandLine.appendSwitch("lang", "ru");
protocol.registerSchemesAsPrivileged([
  {
    scheme: "streamclip",
    privileges: {
      standard: true,
      secure: true,
      stream: true,
      supportFetchAPI: true,
    },
  },
]);
if (!app.requestSingleInstanceLock()) app.quit();
else {
  app.on("second-instance", () => {
    if (win) {
      win.restore();
      win.focus();
    }
  });
  app
    .whenReady()
    .then(start)
    .catch(() => {
      dialog.showErrorBox("StreamClip AI", "Не удалось запустить студию.");
      app.quit();
    });
}
let win,
  worker,
  next = 0,
  busy = false,
  closing = false;
const requests = new Map();
const videoExtensions = [
  "mp4",
  "mov",
  "mkv",
  "webm",
  "m4v",
  "ts",
  "avi",
  "flv",
];
function startWorker() {
  const base = path.join(__dirname, "..");
  const binary = app.isPackaged
    ? path.join(process.resourcesPath, "worker", "streamclip-worker.exe")
    : path.join(base, ".venv", "Scripts", "python.exe");
  const args = app.isPackaged ? [] : [path.join(base, "worker.py")];
  const root = app.isPackaged
    ? app.getPath("userData")
    : path.join(base, ".local-data");
  worker = spawn(binary, [...args, "--data", root], {
    windowsHide: true,
    stdio: ["pipe", "pipe", "pipe"],
    env: {
      ...process.env,
      PYTHONUTF8: "1",
      STREAMCLIP_MEDIA: app.isPackaged
        ? path.join(process.resourcesPath, "media")
        : "",
    },
  });
  worker.stderr.resume();
  let stopped = false;
  const stop = () => {
    if (stopped) return;
    stopped = true;
    worker = undefined;
    busy = false;
    for (const p of requests.values())
      p.reject(new Error("Модуль обработки остановлен. Перезапустите студию."));
    requests.clear();
    if (win && !win.isDestroyed()) win.webContents.send("changed");
  };
  worker.once("error", stop);
  worker.once("exit", stop);
  worker.stdin.on("error", stop);
  readline.createInterface({ input: worker.stdout }).on("line", (line) => {
    let m;
    try {
      m = JSON.parse(line);
    } catch {
      return;
    }
    if (m.event === "changed") {
      if (win && !win.isDestroyed()) win.webContents.send("changed");
      return;
    }
    const p = requests.get(m.id);
    if (!p) return;
    requests.delete(m.id);
    if (m.error) p.reject(new Error(m.error));
    else p.resolve(m.result);
  });
}
function rpc(method, params = {}) {
  if (!worker || worker.exitCode !== null)
    return Promise.reject(
      new Error("Модуль обработки недоступен. Перезапустите студию."),
    );
  return new Promise((resolve, reject) => {
    const id = ++next;
    requests.set(id, { resolve, reject });
    worker.stdin.write(JSON.stringify({ id, method, params }) + "\n");
  });
}

async function start() {
  app.setAppUserModelId("studio.streamclip.desktop");
  startWorker();
  protocol.handle("streamclip", (request) =>
    mediaResponse(request, (asset) => rpc("asset", asset)),
  );
  session.defaultSession.setPermissionRequestHandler(
    (_wc, _permission, callback) => callback(false),
  );
  ipcMain.handle("studio", async (event, method, p = {}) => {
    if (
      event.sender !== win.webContents ||
      event.senderFrame !== win.webContents.mainFrame
    )
      throw new Error("Нет доступа.");
    if (method === "state") {
      const state = await rpc("state");
      busy = state.busy;
      return state;
    }
    if (method === "usage")
      return shell.openExternal("https://chatgpt.com/settings/usage");
    if (method === "import") {
      const selected = await dialog.showOpenDialog(win, {
        title: "Выберите запись стрима",
        properties: ["openFile"],
        filters: [{ name: "Видеозаписи", extensions: videoExtensions }],
      });
      if (selected.canceled) return null;
      return rpc("add", { filename: selected.filePaths[0] });
    }
    if (
      method === "drop" &&
      videoExtensions.includes(path.extname(p.filename).slice(1).toLowerCase())
    ) {
      return rpc("add", { filename: p.filename });
    }
    if (method === "export") {
      const selected = await dialog.showOpenDialog(win, {
        title: "Куда сохранить клипы и монтажный план?",
        properties: ["openDirectory", "createDirectory"],
      });
      if (selected.canceled) return null;
      return rpc("export", { key: p.key, destination: selected.filePaths[0] });
    }
    if (
      [
        "manual_open",
        "manual_recognize",
        "manual_source",
        "manual_frame",
        "manual_movie",
      ].includes(method)
    )
      return rpc(method, p);
    if (
      [
        "run",
        "resume",
        "revise",
        "login",
        "verify",
        "logout",
        "manual_save",
      ].includes(method)
    ) {
      const result = await rpc(method, p);
      busy = true;
      return result;
    }
    throw new Error("Неизвестная операция.");
  });
  win = new BrowserWindow({
    width: 1440,
    height: 950,
    minWidth: 980,
    minHeight: 690,
    backgroundColor: "#111417",
    title: "StreamClip AI",
    autoHideMenuBar: true,
    show: false,
    webPreferences: {
      preload: path.join(__dirname, "preload.cjs"),
      sandbox: true,
      contextIsolation: true,
      nodeIntegration: false,
    },
  });
  win.removeMenu();
  win.webContents.setWindowOpenHandler(() => ({ action: "deny" }));
  win.webContents.on("will-navigate", (e) => e.preventDefault());
  if (!app.commandLine.hasSwitch("headless"))
    win.once("ready-to-show", () => win.show());
  win.on("close", (event) => {
    if (busy && !closing) {
      const selection = dialog.showMessageBoxSync(win, {
        type: "question",
        title: "Завершить работу?",
        message:
          "Текущая операция будет прервана. Готовые клипы и сохранённые этапы останутся в проекте.",
        buttons: ["Продолжить работу", "Закрыть студию"],
        defaultId: 0,
        cancelId: 0,
      });
      if (!selection) {
        event.preventDefault();
        return;
      }
    }
    closing = true;
  });
  await win.loadFile(path.join(__dirname, "..", "dist", "index.html"));
}
app.on("before-quit", () => {
  if (worker && closing) {
    if (busy)
      execFile(
        "taskkill",
        ["/pid", String(worker.pid), "/t", "/f"],
        { windowsHide: true },
        () => {},
      );
    else worker.stdin.end();
  }
});
app.on("window-all-closed", () => app.quit());
