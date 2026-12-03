const { contextBridge, ipcRenderer, webUtils } = require("electron");
const call = (name, args) => ipcRenderer.invoke("studio", name, args);
contextBridge.exposeInMainWorld("studio", {
  state: () => call("state"),
  importFile: () => call("import"),
  drop: (file) => call("drop", { filename: webUtils.getPathForFile(file) }),
  login: (client) => call("login", { client }),
  verify: () => call("verify"),
  usage: () => call("usage"),
  logout: () => call("logout"),
  run: (settings) => call("run", settings),
  revise: (edits) => call("revise", edits),
  manualOpen: (p) => call("manual_open", p),
  manualSave: (p) => call("manual_save", p),
  manualFrame: (p) => call("manual_frame", p),
  manualSource: (p) => call("manual_source", p),
  manualMovie: (p) => call("manual_movie", p),
  manualRecognize: (p) => call("manual_recognize", p),
  resume: (key) => call("resume", { key }),
  export: (key) => call("export", { key }),
  onChange: (fn) => {
    const receive = () => fn();
    ipcRenderer.on("changed", receive);
    return () => ipcRenderer.removeListener("changed", receive);
  },
});
