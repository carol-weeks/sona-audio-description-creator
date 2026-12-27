// Sona Audio Description Creator for Windows: the window, for NVDA, JAWS and Narrator. The same app and the
// same keys as on Sona. The work (ffmpeg, Whisper, the AI, the voices) runs here; the window only shows it.
// Copyright (C) 2026 Carol and Josh (jhdrummer3)
// License: GNU AGPL version 3 or later. See LICENSE.
"use strict";
const { app, BrowserWindow, Menu, ipcMain, dialog, shell, session } = require("electron");
const path = require("path");
const fs = require("fs");
const url = require("url");
const C = require("./describer.js");
app.commandLine.appendSwitch("autoplay-policy", "no-user-gesture-required");
if (!app.requestSingleInstanceLock()) app.quit();
app.setAppUserModelId("org.sona.AudioDescriptionCreator");
let win = null, project = null, job = null;   // job: the Cancel of what is running, if anything
app.on("second-instance", () => { if (win) { if (win.isMinimized()) win.restore(); win.focus(); } });
const send = (ch, ...a) => { if (win && !win.isDestroyed()) win.webContents.send(ch, ...a); };
const progress = (f, m) => send("progress", f, m);

/** What the window needs to show the open movie. */
function view() {
  if (!project) return null;
  return { title: project.title, movie: project.movie, url: url.pathToFileURL(project.movie).href, notes: project.notes || "",
    duration: project.duration || 0, cost: project.cost || 0, total: (project.slots || []).length,
    todo: (project.slots || []).filter(s => s.text == null).length,
    items: (project.slots || []).map((s, i) => ({ i, start: s.start, end: s.end, text: s.text })).filter(s => s.text) };
}
function busy() { return job !== null; }
async function guard(work) {
  if (busy()) return { error: "Please wait. Stop the current job first with Control Period." };
  job = new C.Cancel();
  send("busy", true);
  try { return { value: await work(job) }; }
  catch (e) {
    if (e instanceof C.Cancelled) return { error: "Stopped.", stopped: true };
    if (e instanceof C.DescribeError) return { error: e.message };
    return { error: "Something went wrong: " + e.message };
  } finally { job = null; send("busy", false); }
}

const API = {
  settings: () => C.loadSettings(),
  saveSettings: s => { const all = Object.assign(C.loadSettings(), s); C.saveSettings(all); return all; },
  lists: () => ({ claude: C.CLAUDE_MODELS, offline: C.OFFLINE_MODELS, voices: C.VOICES, version: C.VERSION }),
  view: () => view(),
  async open() {
    if (busy()) return { error: "Please wait. Stop the current job first with Control Period." };
    const r = await dialog.showOpenDialog(win, { title: "Open a movie", properties: ["openFile"],
      filters: [{ name: "Movies", extensions: ["mp4", "mkv", "avi", "mov", "webm", "m4v", "mpg", "mpeg", "wmv", "ts"] }, { name: "All files", extensions: ["*"] }] });
    if (r.canceled || !r.filePaths.length) return null;
    return API.load(r.filePaths[0]);
  },
  load(file) {
    project = C.loadProject(file);
    win.setTitle(`${project.title} - ${C.APP_NAME}`);
    return view();
  },
  notes: text => { if (project) { project.notes = text; C.saveProject(project); } },
  describe: () => guard(async cancel => {
    if (!project) throw new C.DescribeError("Open a movie first with Control O.");
    const s = C.loadSettings();
    if (s.engine === "claude" && !(s.api_key || process.env.ANTHROPIC_API_KEY || process.env.ANTHROPIC_AUTH_TOKEN)) {
      throw new C.DescribeError("To use Claude, put your Anthropic API key in Settings (Control Comma). You can get one at console.anthropic.com. Or choose the offline AI in Settings.");
    }
    let shown = 0;
    await C.describeMovie(project, s, (f, m) => {
      progress(f, m);
      const n = C.described(project).length;
      if (n !== shown) { shown = n; send("items", view()); }
    }, async (count, dollars) => {
      const name = (C.CLAUDE_MODELS.find(m => m[0] === s.claude_model) || [0, s.claude_model])[1];
      const r = await dialog.showMessageBox(win, { type: "question", title: "Describe with Claude?", buttons: ["Describe", "Cancel"], defaultId: 0, cancelId: 1,
        message: "Describe with Claude?", detail: `There are ${count} moments to describe. With ${name} this should cost about $${dollars.toFixed(2)}, maybe more or less. Go ahead?` });
      return r.response === 0;
    }, cancel);
    return view();
  }),
  async describeAgain() {
    if (!project || busy()) return null;
    const r = await dialog.showMessageBox(win, { type: "question", buttons: ["Describe again", "Cancel"], defaultId: 1, cancelId: 1,
      title: "Describe again from the start?", message: "Describe again from the start?", detail: "All descriptions of this movie will be thrown away and made again." });
    if (r.response !== 0) return null;
    project.slots = null; C.saveProject(project);
    send("items", view());
    return API.describe();
  },
  redescribe: i => guard(async cancel => {
    const slot = project.slots[i];
    progress(null, `Describing the moment at ${C.fmtTime(slot.start)} again.`);
    const text = await C.redescribe(project, C.loadSettings(), i, cancel);
    return { text, view: view(), start: slot.start };
  }),
  edit: (i, text) => { if (project && project.slots[i] && text.trim()) { project.slots[i].text = text.trim(); C.saveProject(project); } return view(); },
  remove: i => { if (project && project.slots[i]) { project.slots[i].text = ""; C.saveProject(project); } return view(); },
  /** Make every description's voice (kept after the first time), for playing. */
  voices: () => guard(async cancel => {
    const items = await C.speakAll(project, C.loadSettings(), f => progress(f, `Getting the voice ready: ${Math.floor(f * 100)} percent.`), cancel);
    return items.map(s => ({ start: s.start, end: s.end, text: s.text, spoken: s.spoken, url: url.pathToFileURL(s.wav).href }));
  }),
  async saveText() {
    if (!project || !C.described(project).length) return { error: "Nothing to save yet. Describe the movie first with F5." };
    const dir = path.dirname(project.movie);
    let where = dir;
    try { fs.accessSync(dir, fs.constants.W_OK); } catch (e) { where = app.getPath("documents"); }
    const r = await dialog.showSaveDialog(win, { title: "Save the descriptions", defaultPath: path.join(where, project.title + " - audio description.txt"),
      filters: [{ name: "Text", extensions: ["txt"] }] });
    if (r.canceled || !r.filePath) return null;
    const base = r.filePath.replace(/\.txt$/i, "");
    try {
      fs.writeFileSync(base + ".txt", C.toText(project)); fs.writeFileSync(base + ".srt", C.toSrt(project)); fs.writeFileSync(base + ".vtt", C.toVtt(project));
    } catch (e) { return { error: "Could not save: " + e.message }; }
    return { value: base + ".txt" };
  },
  async exportMovie() {
    if (!project || !C.described(project).length || busy()) return null;
    const s = C.loadSettings(), ext = s.export_format === "mp4" ? ".mp4" : ".mkv";
    const r = await dialog.showSaveDialog(win, { title: "Save the described movie", defaultPath: path.join(app.getPath("videos"), `${project.title} (described)${ext}`),
      filters: [{ name: ext === ".mp4" ? "MP4 movie" : "MKV movie", extensions: [ext.slice(1)] }] });
    if (r.canceled || !r.filePath) return null;
    if (path.resolve(r.filePath) === path.resolve(project.movie)) return { error: "The described movie cannot replace the original. Choose another name." };
    const out = r.filePath;
    return guard(async cancel => { await C.exportMovie(project, s, out, progress, cancel); return out; });
  },
  stop: () => { if (job) { job.stop(); return true; } return false; },
  openLink: u => { if (/^https:\/\//.test(u)) shell.openExternal(u); },
  reader: () => app.accessibilitySupportEnabled,
};
ipcMain.handle("ad", async (_e, name, args) => {
  if (!Object.prototype.hasOwnProperty.call(API, name)) return { error: "Unknown request " + name };
  try {
    const v = await API[name](...(args || []));
    return v && typeof v === "object" && ("error" in v || "value" in v) ? v : { value: v };
  } catch (e) { return { error: e.message }; }
});
ipcMain.on("reader", e => { e.returnValue = app.accessibilitySupportEnabled; });

app.whenReady().then(() => {
  const tools = app.isPackaged ? path.join(process.resourcesPath, "tools") : path.join(__dirname, "..", "tools");
  C.init(app.getPath("userData"), tools);
  // The window loads only its own files and the movie and voice files; the AI is asked from here.
  session.defaultSession.webRequest.onBeforeRequest((d, done) => done({ cancel: !/^(file|blob|data|devtools):/.test(d.url) }));
  session.defaultSession.setPermissionRequestHandler((_w, _p, done) => done(false));
  const cmd = (label, key, c) => ({ label, accelerator: key, click: () => send("command", c) });
  Menu.setApplicationMenu(Menu.buildFromTemplate([
    { label: "&File", submenu: [cmd("&Open movie...", "Control+O", "open"), cmd("Save described &movie...", "Control+E", "export"),
      cmd("&Save descriptions as text and subtitles...", "Control+S", "saveText"), { type: "separator" },
      { label: "&Quit", accelerator: "Control+Q", click: () => app.quit() }] },
    { role: "editMenu" },
    { label: "&Describe", submenu: [cmd("&Describe the movie", "F5", "describe"), cmd("Describe again from the &start", null, "describeAgain"),
      cmd("Describe the &chosen moment again", "Control+D", "redescribe"), cmd("&Edit the chosen description", "F2", "edit"),
      cmd("S&top", "Control+.", "stop")] },
    { label: "&Play", submenu: [cmd("&Play or pause", "Control+P", "play"), cmd("&Back 10 seconds", "Control+Left", "back"),
      cmd("&Forward 10 seconds", "Control+Right", "forward"), cmd("Pre&vious description", "Control+Shift+Left", "prev"),
      cmd("&Next description", "Control+Shift+Right", "next"), cmd("&Repeat the last description", "Control+R", "repeat"),
      cmd("Tell the &time", "Control+T", "time")] },
    { label: "&Settings", submenu: [cmd("&Settings...", "Control+,", "settings")] },
    { label: "&Help", submenu: [cmd("&Keys", "F1", "keys"), cmd("&About", null, "about")] },
  ]));
  win = new BrowserWindow({ width: 980, height: 760, title: C.APP_NAME, icon: path.join(__dirname, "icon.ico"),
    webPreferences: { preload: path.join(__dirname, "preload.js"), sandbox: true, contextIsolation: true, nodeIntegration: false } });
  win.webContents.setWindowOpenHandler(() => ({ action: "deny" }));
  win.webContents.on("will-navigate", e => e.preventDefault());
  win.on("close", () => { if (job) job.stop(); });   // the work so far is saved; F5 goes on next time
  win.loadFile(path.join(__dirname, "www", "index.html"));
  const arg = process.argv.slice(1).find(a => !a.startsWith("-") && fs.existsSync(a) && fs.statSync(a).isFile() && !a.endsWith(".js"));
  if (arg) win.webContents.once("did-finish-load", () => { API.load(arg); send("items", view()); });
});
app.on("window-all-closed", () => app.quit());
