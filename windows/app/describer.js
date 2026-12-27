// Sona Audio Description Creator for Windows - the working part (describer_core.py in JavaScript).
// Copyright (C) 2026 Carol and Josh (jhdrummer3)
// License: GNU AGPL version 3 or later. See LICENSE.
//
// Turns a movie into audio description. Steps: find when people talk (subtitles or Whisper), find the quiet
// gaps, take pictures in each gap, ask an AI to describe them (Claude online or Ollama offline), speak the
// descriptions (a Windows voice or Piper) and either play them with the movie or mix them into a new copy.
"use strict";
const fs = require("fs");
const os = require("os");
const path = require("path");
const crypto = require("crypto");
const { spawn } = require("child_process");

const APP_NAME = "Sona Audio Description Creator";
const VERSION = "1.0.0";
let DATA = path.join(os.homedir(), ".sona-audio-description-creator");   // set by main.js
let TOOLS = null;                                                      // the bundled helper programs
function init(dataDir, toolsDir) { DATA = dataDir; TOOLS = toolsDir; fs.mkdirSync(DATA, { recursive: true }); }

/** Path of a helper program. MD_<NAME> overrides it (used by tests). */
function tool(name) {
  const env = process.env["MD_" + name.toUpperCase().replace(/-/g, "_")];
  if (env) return env;
  if (TOOLS) {
    for (const p of [path.join(TOOLS, name + ".exe"), path.join(TOOLS, name, name + ".exe"), path.join(TOOLS, name)]) {
      if (fs.existsSync(p) && fs.statSync(p).isFile()) return p;
    }
  }
  return name;
}

// ---------------------------------------------------------------- settings
const CLAUDE_MODELS = [
  ["claude-opus-5-5", "Claude Opus 5.5 (best descriptions)"],
  ["claude-sonnet-5-5", "Claude Sonnet 5.5 (good, about half the cost)"],
  ["claude-haiku-5-5", "Claude Haiku 5.5 (simplest, very cheap)"],
];
// Rough prices in dollars per million tokens: input, output.
const CLAUDE_PRICES = { "claude-opus-5-5": [4.0, 20.0], "claude-sonnet-5-5": [2.0, 10.0], "claude-haiku-5-5": [0.10, 0.50] };
const OFFLINE_MODELS = [
  ["qwen2.5vl:3b", "Qwen 2.5 VL 3B (good, 3.2 GB download)"],
  ["gemma3:4b", "Gemma 3 4B (good, 3.3 GB download)"],
  ["moondream", "Moondream (fastest, simplest, 1.7 GB download)"],
  ["qwen2.5vl:7b", "Qwen 2.5 VL 7B (best offline, slow, 6 GB download)"],
];
const VOICES = process.platform === "win32"
  ? [["windows", "A Windows voice (built in)"], ["piper", "Piper, natural voice (downloads 60 MB once)"]]
  : [["piper", "Piper, natural voice (downloads 60 MB once)"], ["espeak", "eSpeak, robot voice"]];
const DETAIL_WORDS = { short: 14, medium: 26, detailed: 45 };
const DEFAULTS = {
  engine: "claude", claude_model: "claude-opus-5-5", api_key: "", offline_model: "qwen2.5vl:3b", detail: "medium",
  min_gap: 2.0, max_slot: 15.0, extended: true, voice: VOICES[0][0], speech_rate: 1.0, duck: 0.3,
  whisper_model: "base.en", export_format: "mkv",
};
const settingsFile = () => path.join(DATA, "settings.json");
function loadSettings() {
  const s = Object.assign({}, DEFAULTS);
  try { Object.assign(s, JSON.parse(fs.readFileSync(settingsFile(), "utf8"))); } catch (e) { /* defaults */ }
  if (!VOICES.some(v => v[0] === s.voice)) s.voice = VOICES[0][0];
  return s;
}
function saveSettings(s) {
  fs.mkdirSync(DATA, { recursive: true });
  fs.writeFileSync(settingsFile() + ".tmp", JSON.stringify(s, null, 2), { mode: 0o600 });
  fs.renameSync(settingsFile() + ".tmp", settingsFile());
}

class Cancelled extends Error { constructor() { super("Stopped."); } }
class DescribeError extends Error {}
/** A stop switch for one job. */
class Cancel { constructor() { this.set = false; this.procs = new Set(); } stop() { this.set = true; for (const p of this.procs) { try { p.kill(); } catch (e) { /* gone */ } } } }

// ---------------------------------------------------------------- time helpers
function fmtTime(sec, spoken) {
  sec = Math.max(0, Math.round(sec));
  const h = Math.floor(sec / 3600), m = Math.floor(sec % 3600 / 60), s = sec % 60;
  if (spoken) {
    const parts = [];
    if (h) parts.push(h + " hour" + (h === 1 ? "" : "s"));
    if (m) parts.push(m + " minute" + (m === 1 ? "" : "s"));
    if (s || !parts.length) parts.push(s + " second" + (s === 1 ? "" : "s"));
    return parts.join(" ");
  }
  const p2 = n => String(n).padStart(2, "0");
  return h ? `${h}:${p2(m)}:${p2(s)}` : `${m}:${p2(s)}`;
}
function srtTime(sec) {
  const ms = Math.round(Math.max(0, sec) * 1000), p = (n, w) => String(n).padStart(w, "0");
  return `${p(Math.floor(ms / 3600000), 2)}:${p(Math.floor(ms % 3600000 / 60000), 2)}:${p(Math.floor(ms % 60000 / 1000), 2)},${p(ms % 1000, 3)}`;
}
function parseSrtTime(t) {
  t = t.trim().replace(".", ",");
  const [hms, ms] = t.split(",");
  const parts = hms.split(":").map(x => { if (!/^\d+$/.test(x)) throw new Error("bad time"); return +x; });
  while (parts.length < 3) parts.unshift(0);
  return parts[0] * 3600 + parts[1] * 60 + parts[2] + +((ms || "0").slice(0, 3).padEnd(3, "0")) / 1000;
}
/** Subtitle text -> list of [start, end, words]. */
function parseSrt(text) {
  const out = [];
  for (const block of text.replace(/\r/g, "").trim().split(/\n\s*\n/)) {
    const lines = block.split("\n").filter(l => l.trim());
    for (let i = 0; i < lines.length; i++) {
      const m = lines[i].match(/^\s*([\d:.,]+)\s*-->\s*([\d:.,]+)/);
      if (m) {
        const words = lines.slice(i + 1).join(" ").replace(/<[^>]+>|\{[^}]+\}/g, "").trim();
        try { out.push([parseSrtTime(m[1]), parseSrtTime(m[2]), words]); } catch (e) { /* skip it */ }
        break;
      }
    }
  }
  return out.sort((a, b) => a[0] - b[0] || a[1] - b[1]);
}

// ---------------------------------------------------------------- planning
/** Quiet times between speech. speech is a list of [start, end, text]. */
function findGaps(speech, duration, minGap) {
  const gaps = [];
  let pos = 0;
  for (const [start, end] of speech.slice().sort((a, b) => a[0] - b[0])) {
    if (start - pos >= minGap) gaps.push([pos, start]);
    pos = Math.max(pos, end);
  }
  if (duration - pos >= minGap) gaps.push([pos, duration]);
  return gaps;
}
const r2 = x => Math.round(x * 100) / 100;
/** Split gaps into description slots, each with picture times. */
function planSlots(gaps, scenes, maxSlot, detail, rate = 1.0) {
  const wordsPerSec = 2.6 * rate, cap = DETAIL_WORDS[detail] || 26, slots = [];
  for (const [g0, g1] of gaps) {
    const len = g1 - g0, rem = len % maxSlot;
    const n = Math.max(1, Math.floor(len / maxSlot) + (rem > maxSlot / 3 ? 1 : 0)), step = len / n;
    for (let i = 0; i < n; i++) {
      const a = g0 + i * step, b = g0 + (i + 1) * step;
      const inside = scenes.filter(t => a + 0.2 < t && t < b - 0.2);
      let times = b - a > 3 ? [a + 0.3, (a + b) / 2, b - 0.3] : [(a + b) / 2];
      for (const t of inside.slice(0, 2)) times.push(t + 0.4);
      times = [...new Set(times.map(r2))].sort((x, y) => x - y).slice(0, 4);
      const budget = Math.floor((b - a - 0.4) * wordsPerSec);
      slots.push({ start: r2(a), end: r2(b), frames: times, words: Math.max(6, Math.min(cap, budget)),
        new_scene: inside.length > 0 || scenes.some(t => Math.abs(t - a) < 1.0), text: null });
    }
  }
  return slots;
}
function dialogueNear(speech, t0, t1, before = 20.0, after = 10.0) {
  const b = speech.filter(s => t0 - before <= s[1] && s[1] <= t0 + 0.5 && s[2]).map(s => s[2]);
  const a = speech.filter(s => t1 - 0.5 <= s[0] && s[0] <= t1 + after && s[2]).map(s => s[2]);
  return [b.join(" ").slice(-400), a.join(" ").slice(0, 300)];
}

// ---------------------------------------------------------------- prompts
const SYSTEM_PROMPT = `You write audio description for blind and low-vision people watching a movie.
You are given still pictures from a quiet moment in the film (no one is talking), plus what was said just before and after.
Describe what can be seen, the way a professional describer does:
- Present tense, plain words. Say who, what, where.
- Say only what can be seen. Do not guess at thoughts or explain the plot.
- Use a character's name only if the notes or the dialogue make it clear who they are; otherwise describe them briefly ("a tall man in a gray coat").
- Mention a new place, time of day or scene change first.
- Read out important text on screen (signs, letters, titles).
- Do not repeat what was said in the dialogue. Do not say "we see", "the picture shows" or "in this scene".
- Do not repeat earlier descriptions. If nothing new or important happens, answer with the single word SKIP.
Answer with the description only.`;
/** simple=true is for small offline models: less context, a plain task at the end. */
function buildPrompt(slot, notes, previous, saidBefore, saidAfter, simple = false) {
  const parts = [];
  if ((notes || "").trim()) parts.push("Notes about this movie from the viewer: " + notes.trim());
  if (previous.length) parts.push("Earlier descriptions (do not repeat): " + previous.slice(-(simple ? 1 : 3)).join(" | "));
  if (saidBefore) parts.push(`Just said before this moment: "${saidBefore}"`);
  if (saidAfter) parts.push(`Said right after: "${saidAfter}"`);
  if (slot.new_scene && !simple) parts.push("This may be the start of a new scene; if the place changed, say where we are.");
  if (simple) parts.push(`Describe what is happening in this picture in one or two short sentences, at most ${slot.words} words.`);
  else parts.push(`There are ${Math.round(slot.end - slot.start)} seconds of quiet. Describe what can be seen, in at most ${slot.words} words.`);
  return parts.join("\n");
}
function cleanDescription(text, maxWords) {
  const strip = t => t.trim().replace(/^"+|"+$/g, "").trim();
  text = strip(text || "");
  text = strip(text.replace(/^(description|audio description)\s*:\s*/i, ""));
  const m = text.match(/^(?:in )?(?:this|the) (?:scene|image|picture|frame|shot)(?: shows| we see|,)?\s+(.)/i);
  if (m) text = m[1].toUpperCase() + text.slice(m[0].length);
  text = text.replace(/^we see\s+(.)/i, (_, c) => c.toUpperCase());
  text = text.replace(/\s+/g, " ");
  if (!text || /^\W*skip\W*$/i.test(text)) return "";
  const words = text.split(" ");
  if (words.length > maxWords + 8) {
    text = words.slice(0, maxWords + 8).join(" ");
    const cut = Math.max(text.lastIndexOf(". "), text.lastIndexOf("! "), text.lastIndexOf("? "));
    text = cut > 20 ? text.slice(0, cut + 1) : text.replace(/[,;]+$/, "") + ".";
  }
  return text;
}

// ---------------------------------------------------------------- AI engines
class ClaudeEngine {
  constructor(model, apiKey) {
    const mod = require("@anthropic-ai/sdk");
    this.A = mod.default || mod.Anthropic || mod;
    const opts = { maxRetries: 4, timeout: 180 * 1000 };
    if (apiKey) opts.apiKey = apiKey;
    this.client = new this.A(opts);
    this.model = model; this.name = "Claude"; this.usedIn = 0; this.usedOut = 0;
  }
  cost() { const [pin, pout] = CLAUDE_PRICES[this.model] || [4.0, 20.0]; return (this.usedIn * pin + this.usedOut * pout) / 1e6; }
  async describe(images, prompt) {
    const content = images.map(img => ({ type: "image", source: { type: "base64", media_type: "image/jpeg", data: img.toString("base64") } }));
    content.push({ type: "text", text: prompt });
    const params = { model: this.model, max_tokens: 4000, system: SYSTEM_PROMPT, output_config: { effort: "low" },
      messages: [{ role: "user", content }] };
    const A = this.A;
    let r;
    try {
      if (this.model === "claude-opus-5-5" || this.model === "claude-sonnet-5-5") {
        // If a safety check declines a scene, let the API retry it on another model.
        r = await this.client.beta.messages.create(Object.assign({ betas: ["server-side-fallback-2026-07-01"], fallbacks: "default" }, params));
      } else {
        r = await this.client.messages.create(params);
      }
    } catch (e) {
      if (e instanceof A.AuthenticationError) throw new DescribeError("Claude did not accept the API key. Check it in Settings.");
      if (e instanceof A.PermissionDeniedError) throw new DescribeError(`This API key may not use ${this.model}.`);
      if (e instanceof A.NotFoundError) throw new DescribeError(`Claude does not know the model ${this.model}.`);
      if (e instanceof A.RateLimitError) throw new DescribeError("Claude is busy or the account limit was reached. Try again later.");
      if (e instanceof A.BadRequestError) {
        const msg = String(e.message || e);
        if (/credit|billing/i.test(msg)) throw new DescribeError("The Anthropic account is out of credit.");
        throw new DescribeError("Claude could not read this request: " + msg.slice(0, 200));
      }
      if (e instanceof A.APIConnectionError) throw new DescribeError("Could not reach Claude. Check the internet connection.");
      if (e instanceof A.APIError) throw new DescribeError(`Claude had a problem (error ${e.status}). Try again later.`);
      throw e;
    }
    const u = r.usage || {};
    this.usedIn += (u.input_tokens || 0) + (u.cache_read_input_tokens || 0);
    this.usedOut += u.output_tokens || 0;
    if (r.stop_reason === "refusal") return "";
    return (r.content || []).filter(b => b.type === "text").map(b => b.text).join("");
  }
}

async function alive(url) {
  try { const r = await fetch(url + "/api/version", { signal: AbortSignal.timeout(2000) }); return r.ok; } catch (e) { return false; }
}
/** Uses a running Ollama, or starts a private one and stops it again. */
class OllamaServer {
  constructor() { this.proc = null; this.url = process.env.MD_OLLAMA_URL || ""; }
  ollamaExe() {
    const env = process.env.MD_OLLAMA;
    if (env) return env;
    const local = path.join(process.env.LOCALAPPDATA || "", "Programs", "Ollama", "ollama.exe");
    return process.platform === "win32" && fs.existsSync(local) ? local : "ollama";
  }
  async ensure(log = () => {}) {
    if (this.url && await alive(this.url)) return this.url;
    if (await alive("http://127.0.0.1:11434")) return (this.url = "http://127.0.0.1:11434");
    const port = 11487;
    this.url = `http://127.0.0.1:${port}`;
    if (await alive(this.url)) return this.url;
    const models = path.join(DATA, "ollama-models");
    fs.mkdirSync(models, { recursive: true });
    const logName = path.join(DATA, "ollama.log"), logf = fs.openSync(logName, "a");
    log("Starting the offline AI.");
    let failed = false;
    try {
      this.proc = spawn(this.ollamaExe(), ["serve"], { env: Object.assign({}, process.env, { OLLAMA_HOST: `127.0.0.1:${port}`, OLLAMA_MODELS: models }),
        stdio: ["ignore", logf, logf], windowsHide: true });
      this.proc.on("error", () => { failed = true; });
      this.proc.on("exit", () => { failed = true; });
    } catch (e) { failed = true; }
    for (let i = 0; i < 60 && !failed; i++) {
      if (await alive(this.url)) return this.url;
      await new Promise(r => setTimeout(r, 500));
    }
    throw new DescribeError("The offline AI did not start. Install Ollama from ollama.com, then try again. Details are in " + logName + ".");
  }
  async hasModel(model) {
    const r = await (await fetch(this.url + "/api/tags", { signal: AbortSignal.timeout(10000) })).json();
    const want = model.includes(":") ? model : model + ":latest";
    return (r.models || []).some(m => m.name === want);
  }
  async pull(model, progress, cancel) {
    const ctl = new AbortController();
    const watch = setInterval(() => { if (cancel.set) ctl.abort(); }, 300);
    try {
      const r = await fetch(this.url + "/api/pull", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ model }), signal: ctl.signal });
      let buf = "";
      for await (const chunk of r.body) {
        buf += Buffer.from(chunk).toString("utf8");
        let nl;
        while ((nl = buf.indexOf("\n")) >= 0) {
          const line = buf.slice(0, nl); buf = buf.slice(nl + 1);
          let msg; try { msg = JSON.parse(line); } catch (e) { continue; }
          if (msg.error) throw new DescribeError(`Could not download ${model}: ${msg.error}`);
          if (msg.total) progress((msg.completed || 0) / msg.total);
        }
      }
    } catch (e) { if (cancel.set) throw new Cancelled(); throw e; } finally { clearInterval(watch); }
  }
  stop() { if (this.proc && this.proc.exitCode == null) { try { this.proc.kill(); } catch (e) { /* gone */ } } this.proc = null; }
}
class OllamaEngine {
  constructor(server, model) { this.server = server; this.model = model; this.name = "Offline AI"; }
  cost() { return 0; }
  async describe(images, prompt) {
    // Without a graphics card each picture costs minutes, so the offline AI looks at the middle picture only.
    images = images.slice(Math.floor(images.length / 2), Math.floor(images.length / 2) + 1);
    const body = { model: this.model, stream: false, keep_alive: "30m", options: { temperature: 0.2, num_ctx: 4096, num_predict: 120 },
      messages: [{ role: "system", content: SYSTEM_PROMPT }, { role: "user", content: prompt, images: images.map(i => i.toString("base64")) }] };
    let reply;
    try {
      const r = await fetch(this.server.url + "/api/chat", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body), signal: AbortSignal.timeout(900000) });
      reply = await r.json();
    } catch (e) { throw new DescribeError("The offline AI stopped answering: " + e.message); }
    if (reply.error) throw new DescribeError("The offline AI had a problem: " + reply.error);
    return (reply.message || {}).content || "";
  }
}

// ---------------------------------------------------------------- media
/** Run a helper program; returns {code, out (Buffer), err (Buffer)}. */
function run(cmd, args, cancel, opts = {}) {
  return new Promise((resolve, reject) => {
    if (cancel && cancel.set) return reject(new Cancelled());
    let p;
    try { p = spawn(cmd, args, Object.assign({ windowsHide: true, stdio: ["ignore", "pipe", "pipe"] }, opts)); }
    catch (e) { return reject(new DescribeError(`The helper program ${path.basename(cmd)} could not start.`)); }
    if (cancel) cancel.procs.add(p);
    const out = [], err = [];
    p.stdout.on("data", d => out.push(d)); p.stderr.on("data", d => err.push(d));
    p.on("error", () => { if (cancel) cancel.procs.delete(p); reject(new DescribeError(`The helper program ${path.basename(cmd)} is missing.`)); });
    p.on("close", code => {
      if (cancel) cancel.procs.delete(p);
      if (cancel && cancel.set) return reject(new Cancelled());
      resolve({ code, out: Buffer.concat(out), err: Buffer.concat(err) });
    });
  });
}
async function probe(file) {
  const r = await run(tool("ffprobe"), ["-v", "error", "-print_format", "json", "-show_format", "-show_streams", file]);
  if (r.code !== 0) throw new DescribeError("This file could not be opened as a movie.");
  const info = JSON.parse(r.out.toString() || "{}"), streams = info.streams || [];
  return { duration: +((info.format || {}).duration || 0), video: streams.some(s => s.codec_type === "video"),
    audio: streams.some(s => s.codec_type === "audio"),
    subs: streams.some(x => x.codec_type === "subtitle" && ["subrip", "ass", "ssa", "mov_text", "webvtt"].includes(x.codec_name)) };
}
function sidecarSubtitles(movie) {
  const base = movie.slice(0, movie.length - path.extname(movie).length);
  for (const ext of [".srt", ".en.srt", ".eng.srt", ".vtt", ".en.vtt"]) if (fs.existsSync(base + ext)) return base + ext;
  return null;
}
async function frameJpeg(movie, t, width = 768, cancel = null) {
  const r = await run(tool("ffmpeg"), ["-nostdin", "-v", "error", "-ss", t.toFixed(2), "-i", movie, "-frames:v", "1", "-vf", `scale=${width}:-2`,
    "-q:v", "4", "-f", "image2", "-c:v", "mjpeg", "pipe:1"], cancel);
  return r.code === 0 && r.out.length ? r.out : null;
}
async function sceneChanges(movie, cancel = null) {
  const r = await run(tool("ffmpeg"), ["-nostdin", "-v", "info", "-skip_frame", "nokey", "-i", movie, "-an", "-sn",
    "-vf", "scale=160:-2,select='gt(scene,0.3)',showinfo", "-f", "null", "-"], cancel);
  return [...r.err.toString("latin1").matchAll(/pts_time:([\d.]+)/g)].map(m => +m[1]);
}
const whisperModelPath = name => path.join(DATA, "models", `ggml-${name}.bin`);
async function download(url, dest, progress, cancel) {
  fs.mkdirSync(path.dirname(dest), { recursive: true });
  const tmp = dest + ".part", ctl = new AbortController();
  const watch = setInterval(() => { if (cancel.set) ctl.abort(); }, 300);
  try {
    const r = await fetch(url, { headers: { "User-Agent": "sona-audio-description-creator" }, signal: ctl.signal });
    if (!r.ok) throw new DescribeError(`The download failed (error ${r.status}).`);
    const total = +(r.headers.get("content-length") || 0), f = fs.openSync(tmp, "w");
    let done = 0;
    try { for await (const chunk of r.body) { fs.writeSync(f, chunk); done += chunk.length; if (total) progress(done / total); } }
    finally { fs.closeSync(f); }
    fs.renameSync(tmp, dest);
  } catch (e) {
    try { fs.unlinkSync(tmp); } catch (x) { /* none */ }
    if (cancel.set) throw new Cancelled();
    if (e instanceof DescribeError) throw e;
    throw new DescribeError("The download failed. Check the internet connection.");
  } finally { clearInterval(watch); }
}
async function whisperSpeech(movie, model, work, cancel) {
  const wav = path.join(work, "speech16k.wav");
  let r = await run(tool("ffmpeg"), ["-nostdin", "-v", "error", "-y", "-i", movie, "-vn", "-ac", "1", "-ar", "16000", "-c:a", "pcm_s16le", wav], cancel);
  if (r.code !== 0) throw new DescribeError("Could not read the movie's sound.");
  const prefix = path.join(work, "speech"), threads = String(Math.max(1, os.cpus().length - 1));
  r = await run(tool("whisper-cli"), ["-m", model, "-f", wav, "-t", threads, "-oj", "-of", prefix, "-np"], cancel);
  if (r.code !== 0 || !fs.existsSync(prefix + ".json")) throw new DescribeError("Whisper could not listen to the movie: " + r.err.toString().slice(-300));
  const data = JSON.parse(fs.readFileSync(prefix + ".json", "utf8")), out = [];
  for (const seg of data.transcription || []) {
    const text = (seg.text || "").trim();
    if (!text || /^[[(].*[\])]$/.test(text)) continue;   // [Music], (laughs)
    const off = seg.offsets || {};
    out.push([(off.from || 0) / 1000, (off.to || 0) / 1000, text]);
  }
  return out;
}

// ---------------------------------------------------------------- projects
function projectPath(movie) {
  const st = fs.statSync(movie);
  const key = crypto.createHash("sha1").update(`${path.resolve(movie)}|${st.size}`).digest("hex").slice(0, 16);
  return path.join(DATA, "projects", key + ".json");
}
function newProject(movie) {
  return { version: 1, movie: path.resolve(movie), title: path.basename(movie, path.extname(movie)), notes: "", duration: 0.0,
    speech: null, speech_source: "", scenes: null, slots: null, engine: "", cost: 0.0 };
}
function loadProject(movie) {
  try { const p = JSON.parse(fs.readFileSync(projectPath(movie), "utf8")); p.movie = path.resolve(movie); return p; }
  catch (e) { return newProject(movie); }
}
function saveProject(p) {
  const f = projectPath(p.movie);
  fs.mkdirSync(path.dirname(f), { recursive: true });
  fs.writeFileSync(f + ".tmp", JSON.stringify(p, null, 1));
  fs.renameSync(f + ".tmp", f);
}
const described = p => (p.slots || []).filter(s => s.text);
function toSrt(p) {
  const lines = [];
  described(p).forEach((s, i) => lines.push(String(i + 1), `${srtTime(s.start)} --> ${srtTime(s.end)}`, s.text, ""));
  return lines.join("\n");
}
function toVtt(p) {
  const out = ["WEBVTT", ""];
  for (const s of described(p)) out.push(`${srtTime(s.start).replace(",", ".")} --> ${srtTime(s.end).replace(",", ".")}`, s.text, "");
  return out.join("\n");
}
function toText(p) {
  const out = [`Audio description for ${p.title}`, `Made with ${APP_NAME} ${VERSION}.`, ""];
  for (const s of described(p)) out.push(`${fmtTime(s.start)}. ${s.text}`);
  return out.join("\n") + "\n";
}
function estimateCost(slots, model) {
  const [pin, pout] = CLAUDE_PRICES[model] || [4.0, 20.0];
  const images = slots.reduce((n, x) => n + x.frames.length, 0);
  return ((images * 800 + slots.length * 900) * pin + slots.length * 300 * pout) / 1e6;
}

// ---------------------------------------------------------------- the describing job
function engineFor(s) {
  if (s.engine === "claude") return { engine: new ClaudeEngine(s.claude_model, s.api_key || ""), server: null };
  return { engine: null, server: new OllamaServer() };
}
/** Describe the whole movie, going on where it stopped. say(fraction, message); askCost(count, dollars) -> bool. */
async function describeMovie(p, s, say, askCost, cancel) {
  const work = fs.mkdtempSync(path.join(os.tmpdir(), "smd-"));
  let server = null;
  const check = () => { if (cancel.set) throw new Cancelled(); };
  try {
    const movie = p.movie;
    say(0.0, "Opening the movie.");
    const info = await probe(movie);
    if (!info.video) throw new DescribeError("This file has no picture, so there is nothing to describe.");
    p.duration = info.duration;
    // 1. When do people talk?  (0 to 15 percent)
    if (p.speech == null) {
      const sub = sidecarSubtitles(movie);
      if (sub) {
        say(0.02, "Reading the subtitle file to find when people talk.");
        p.speech = parseSrt(fs.readFileSync(sub, "utf8")); p.speech_source = "subtitle file";
      } else if (info.subs) {
        say(0.02, "Reading the movie's own subtitles to find when people talk.");
        const r = await run(tool("ffmpeg"), ["-nostdin", "-v", "error", "-i", movie, "-map", "0:s:0", "-f", "srt", "pipe:1"], cancel);
        p.speech = r.code === 0 ? parseSrt(r.out.toString("utf8")) : []; p.speech_source = "built-in subtitles";
      }
      if (!p.speech || !p.speech.length) {
        if (!info.audio) { p.speech = []; p.speech_source = "no sound"; }
        else {
          const model = whisperModelPath(s.whisper_model);
          if (!fs.existsSync(model)) {
            say(0.02, "Downloading the Whisper listening model, about 140 megabytes. This happens once.");
            await download(`https://huggingface.co/ggerganov/whisper.cpp/resolve/main/ggml-${s.whisper_model}.bin`, model, f => say(0.02 + 0.03 * f, null), cancel);
          }
          say(0.05, "Listening for dialogue with Whisper. A long movie can take a while.");
          p.speech = await whisperSpeech(movie, model, work, cancel); p.speech_source = "Whisper";
        }
      }
      saveProject(p);
    }
    check();
    // 2. Scene changes  (15 to 20 percent)
    if (p.scenes == null) { say(0.15, "Finding scene changes."); p.scenes = await sceneChanges(movie, cancel); saveProject(p); }
    // 3. Plan the quiet slots
    if (!p.slots || !p.slots.length) {
      p.slots = planSlots(findGaps(p.speech, p.duration, +s.min_gap), p.scenes, +s.max_slot, s.detail, +s.speech_rate);
      saveProject(p);
    }
    const slots = p.slots, todo = slots.filter(x => x.text == null);
    say(0.2, `Found ${slots.length} quiet moments to describe, ${todo.length} still to do.`);
    // 4. The AI engine
    let engine;
    if (s.engine === "claude") {
      engine = new ClaudeEngine(s.claude_model, s.api_key || "");
      if (askCost && todo.length && !(await askCost(todo.length, estimateCost(todo, s.claude_model)))) throw new Cancelled();
    } else {
      server = new OllamaServer();
      await server.ensure(m => say(0.2, m));
      const model = s.offline_model;
      if (!(await server.hasModel(model))) {
        say(0.2, `Downloading the offline AI model ${model}. This happens once and can take a long time.`);
        await server.pull(model, f => say(0.2, `Downloading the offline AI model: ${Math.floor(f * 100)} percent.`), cancel);
      }
      engine = new OllamaEngine(server, model);
    }
    p.engine = engine.name;
    // 5. Describe each slot  (20 to 100 percent)
    const previous = slots.filter(x => x.text).map(x => x.text), baseCost = p.cost || 0, started = Date.now();
    for (let n = 0; n < todo.length; n++) {
      check();
      const slot = todo[n], text = await describeSlot(p, s, engine, slot, previous, false, cancel);
      slot.text = text;
      if (text) previous.push(text);
      p.cost = Math.round((baseCost + engine.cost()) * 10000) / 10000;
      if (n % 5 === 4) saveProject(p);
      const left = (Date.now() - started) / 1000 / (n + 1) * (todo.length - n - 1);
      let msg = `Described ${n + 1} of ${todo.length}. About ${fmtTime(left, true)} left.`;
      if (text) msg += ` Latest, at ${fmtTime(slot.start)}: ${text}`;
      say(0.2 + 0.8 * (n + 1) / todo.length, msg);
    }
    saveProject(p);
    say(1.0, `Finished. ${described(p).length} descriptions are ready.`);
  } finally {
    try { saveProject(p); } catch (e) { /* nothing more to do */ }
    if (server) server.stop();
    fs.rmSync(work, { recursive: true, force: true });
  }
}
async function describeSlot(p, s, engine, slot, previous, again, cancel) {
  const offline = s.engine !== "claude";
  const frames = offline ? slot.frames.slice(Math.floor(slot.frames.length / 2)).slice(0, 1) : slot.frames;
  const imgs = [];
  for (const t of frames) { const i = await frameJpeg(p.movie, t, offline ? 448 : 768, cancel); if (i) imgs.push(i); }
  if (!imgs.length) return "";
  const [before, after] = dialogueNear(p.speech || [], slot.start, slot.end);
  let prompt = buildPrompt(slot, p.notes || "", previous, before, after, offline);
  if (again) prompt += "\nThe viewer asked for a new description of this moment. Do not answer SKIP.";
  return cleanDescription(await engine.describe(imgs, prompt), slot.words);
}
/** Ask the AI to describe one moment again. Returns the new text ("" when it found nothing new). */
async function redescribe(p, s, index, cancel) {
  const slot = p.slots[index];
  let server = null, engine;
  try {
    if (s.engine === "claude") engine = new ClaudeEngine(s.claude_model, s.api_key || "");
    else {
      server = new OllamaServer(); await server.ensure();
      if (!(await server.hasModel(s.offline_model))) throw new DescribeError("Describe the movie first, so the offline model is downloaded.");
      engine = new OllamaEngine(server, s.offline_model);
    }
    const prev = p.slots.filter(x => x.text && x !== slot).map(x => x.text);
    const text = await describeSlot(p, s, engine, slot, prev, true, cancel);
    p.cost = Math.round(((p.cost || 0) + engine.cost()) * 10000) / 10000;
    if (text) { slot.text = text; saveProject(p); }
    return text;
  } finally { if (server) server.stop(); }
}

// ---------------------------------------------------------------- speech
const piperVoicePath = () => path.join(DATA, "voices", "en_US-lessac-medium.onnx");
async function ensurePiperVoice(progress = () => {}, cancel = new Cancel()) {
  const p = piperVoicePath(), base = "https://huggingface.co/rhasspy/piper-voices/resolve/main/en/en_US/lessac/medium/";
  if (!fs.existsSync(p + ".json")) await download(base + "en_US-lessac-medium.onnx.json", p + ".json", () => {}, cancel);
  if (!fs.existsSync(p)) await download(base + "en_US-lessac-medium.onnx", p, progress, cancel);
  return p;
}
const ttsCacheDir = () => path.join(DATA, "speech-cache");
/** The length of a WAV file in seconds, from its header. */
function wavSeconds(file) {
  const b = fs.readFileSync(file);
  let i = 12, rate = 0, block = 0;
  while (i + 8 <= b.length) {
    const id = b.toString("ascii", i, i + 4), size = b.readUInt32LE(i + 4);
    if (id === "fmt ") { rate = b.readUInt32LE(i + 12); block = b.readUInt16LE(i + 20); }
    if (id === "data") return rate && block ? Math.min(size, b.length - i - 8) / block / rate : 0;
    i += 8 + size + (size % 2);
  }
  return 0;
}
// Speaks the text in the file given into a WAV file, with a Windows voice. Runs in PowerShell, which every
// Windows has; the text is read from a file, so nothing in it can be taken as a command.
const WINDOWS_SPEAK = `param([string]$In, [string]$Out, [int]$Rate)
Add-Type -AssemblyName System.Speech
$s = New-Object System.Speech.Synthesis.SpeechSynthesizer
$s.Rate = $Rate
$s.SetOutputToWaveFile($Out)
$s.Speak([System.IO.File]::ReadAllText($In, [System.Text.Encoding]::UTF8))
$s.Dispose()`;
/** Render one description to a 24-bit, 48 kHz, stereo WAV. Returns [path, seconds]. */
async function speakToWav(text, s, cancel = null) {
  const voice = s.voice || VOICES[0][0], rate = +(s.speech_rate || 1.0);
  const key = crypto.createHash("sha1").update(`${voice}|${text}|${rate.toFixed(2)}`).digest("hex");
  const out = path.join(ttsCacheDir(), key + ".wav");
  if (!fs.existsSync(out)) {
    fs.mkdirSync(ttsCacheDir(), { recursive: true });
    const raw = out + ".raw.wav", txt = out + ".txt";
    fs.writeFileSync(txt, text + "\n", "utf8");
    let r;
    try {
      if (voice === "windows") {
        const ps1 = path.join(ttsCacheDir(), "speak.ps1");
        fs.writeFileSync(ps1, WINDOWS_SPEAK);
        // Windows voices go from -10 to 10; 1.0 is 0, and each 0.1 faster is about one step.
        const wr = Math.max(-10, Math.min(10, Math.round((rate - 1) * 10)));
        r = await run(tool("powershell"), ["-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", ps1, "-In", txt, "-Out", raw, "-Rate", String(wr)], cancel);
      } else if (voice === "piper") {
        const model = await ensurePiperVoice(() => {}, cancel || new Cancel());
        r = await run(tool("piper"), ["-m", model, "--length-scale", (1.0 / rate).toFixed(2), "-i", txt, "-f", raw], cancel);
      } else {
        r = await run(tool("espeak-ng"), ["-s", String(Math.floor(175 * rate)), "-w", raw, "-f", txt], cancel);
      }
    } finally { try { fs.unlinkSync(txt); } catch (e) { /* gone */ } }
    if (r.code !== 0 || !fs.existsSync(raw)) throw new DescribeError("The voice could not speak: " + r.err.toString().slice(-200));
    const r2_ = await run(tool("ffmpeg"), ["-nostdin", "-v", "error", "-y", "-i", raw, "-af", "apad=pad_dur=0.15", "-ar", "48000", "-ac", "2", "-c:a", "pcm_s24le", out + ".tmp.wav"], cancel);
    fs.unlinkSync(raw);
    if (r2_.code !== 0) throw new DescribeError("Could not prepare the voice sound.");
    fs.renameSync(out + ".tmp.wav", out);
  }
  return [out, wavSeconds(out)];
}
async function speakAll(p, s, progress, cancel) {
  const items = described(p);
  for (let n = 0; n < items.length; n++) {
    if (cancel.set) throw new Cancelled();
    [items[n].wav, items[n].spoken] = await speakToWav(items[n].text, s, cancel);
    progress((n + 1) / Math.max(1, items.length));
  }
  return items;
}

// ---------------------------------------------------------------- export
const SILENCE_SEC = 60;
function silenceFile() {
  const f = path.join(ttsCacheDir(), "silence60.wav");
  if (!fs.existsSync(f)) {
    fs.mkdirSync(ttsCacheDir(), { recursive: true });
    const data = 48000 * 6 * SILENCE_SEC, h = Buffer.alloc(44);
    h.write("RIFF", 0); h.writeUInt32LE(36 + data, 4); h.write("WAVE", 8); h.write("fmt ", 12); h.writeUInt32LE(16, 16);
    h.writeUInt16LE(1, 20); h.writeUInt16LE(2, 22); h.writeUInt32LE(48000, 24); h.writeUInt32LE(48000 * 6, 28); h.writeUInt16LE(6, 32); h.writeUInt16LE(24, 34);
    h.write("data", 36); h.writeUInt32LE(data, 40);
    fs.writeFileSync(f + ".tmp", Buffer.concat([h, Buffer.alloc(data)]));
    fs.renameSync(f + ".tmp", f);
  }
  return f;
}
const quoteConcat = f => `file '${f.replace(/\\/g, "/").replace(/'/g, "'\\''")}'`;
/** Concat-list lines that lay the spoken descriptions on a silent track the length of the movie. A description
 *  that runs past the next one's start pushes the next one later. */
function narrationConcat(items, duration) {
  const sil = silenceFile(), lines = ["ffconcat version 1.0"];
  let pos = 0;
  const gap = sec => { while (sec > 0.0005) { const piece = Math.min(sec, SILENCE_SEC); lines.push(quoteConcat(sil), `outpoint ${piece.toFixed(4)}`); sec -= piece; } };
  for (const s of items) {
    const start = Math.max(s.start + 0.1, pos);
    gap(start - pos);
    lines.push(quoteConcat(s.wav));
    pos = start + s.spoken;
  }
  gap(Math.max(0, duration - pos));
  return lines.join("\n") + "\n";
}
/** Make a copy of the movie with a described sound track (first) and the original (second). */
async function exportMovie(p, s, outPath, say, cancel) {
  say(0.0, "Making the spoken descriptions.");
  const items = await speakAll(p, s, f => say(0.4 * f, `Making the spoken descriptions: ${Math.floor(f * 100)} percent.`), cancel);
  if (!items.length) throw new DescribeError("There are no descriptions yet.");
  const work = fs.mkdtempSync(path.join(os.tmpdir(), "smd-export-"));
  try {
    const concat = path.join(work, "narration.ffconcat"), srt = path.join(work, "descriptions.srt");
    fs.writeFileSync(concat, narrationConcat(items, p.duration));
    fs.writeFileSync(srt, toSrt(p));
    const info = await probe(p.movie), duck = +(s.duck == null ? 0.3 : s.duck);
    const mp4 = s.export_format === "mp4" || outPath.toLowerCase().endsWith(".mp4");
    const graph = info.audio
      ? "[1:a]aformat=sample_rates=48000:channel_layouts=stereo,asplit=2[n1][n2];[0:a:0]aformat=sample_rates=48000:channel_layouts=stereo[m];"
        + `[m][n1]sidechaincompress=threshold=0.01:ratio=${(1.0 / Math.max(0.05, duck) * 2).toFixed(1)}:attack=30:release=500:makeup=1[d];`
        + "[d][n2]amix=inputs=2:normalize=0:duration=first[out]"
      : "[1:a]aformat=sample_rates=48000:channel_layouts=stereo[out]";
    const cmd = ["-nostdin", "-v", "error", "-progress", "pipe:2", "-y", "-i", p.movie, "-f", "concat", "-safe", "0", "-i", concat, "-i", srt,
      "-filter_complex", graph, "-map", "0:v:0", "-map", "[out]"];
    if (info.audio) cmd.push("-map", "0:a:0");
    cmd.push("-map", "2:0", "-c:v", "copy");
    if (mp4) { cmd.push("-c:a:0", "aac", "-b:a:0", "256k", "-c:s", "mov_text"); if (info.audio) cmd.push("-c:a:1", "aac", "-b:a:1", "192k"); }
    else { cmd.push("-c:a:0", "flac", "-sample_fmt:a:0", "s32", "-bits_per_raw_sample:a:0", "24", "-c:s", "srt"); if (info.audio) cmd.push("-c:a:1", "copy"); }
    cmd.push("-ar:a:0", "48000", "-ac:a:0", "2", "-metadata:s:a:0", "title=With audio description", "-metadata:s:a:0", "language=eng", "-disposition:a:0", "default");
    if (info.audio) cmd.push("-metadata:s:a:1", "title=Original sound", "-disposition:a:1", "0");
    cmd.push("-metadata:s:s:0", "title=Audio description text", "-disposition:s:0", "0", "-t", p.duration.toFixed(3), outPath);
    const code = await new Promise((resolve, reject) => {
      const proc = spawn(tool("ffmpeg"), cmd, { windowsHide: true, stdio: ["ignore", "ignore", "pipe"] });
      cancel.procs.add(proc);
      const tail = [];
      let buf = "";
      proc.stderr.on("data", d => {
        buf += d.toString();
        let nl;
        while ((nl = buf.indexOf("\n")) >= 0) {
          const line = buf.slice(0, nl).trim(); buf = buf.slice(nl + 1);
          const m = line.match(/^out_time_us=(\d+)/);
          if (m && p.duration) { const f = Math.min(1, +m[1] / 1e6 / p.duration); say(0.4 + 0.6 * f, `Mixing the new movie: ${Math.floor(f * 100)} percent.`); }
          else if (!line.includes("=")) tail.push(line);
        }
      });
      proc.on("error", () => reject(new DescribeError("The helper program ffmpeg is missing.")));
      proc.on("close", c => { cancel.procs.delete(proc); proc.tail = tail; resolve([c, tail]); });
    });
    if (cancel.set) { try { fs.unlinkSync(outPath); } catch (e) { /* none */ } throw new Cancelled(); }
    if (code[0] !== 0) { try { fs.unlinkSync(outPath); } catch (e) { /* none */ } throw new DescribeError("Mixing failed: " + code[1].slice(-3).join(" ").slice(0, 300)); }
    say(1.0, "The described movie is saved.");
  } finally { fs.rmSync(work, { recursive: true, force: true }); }
}

module.exports = { APP_NAME, VERSION, init, tool, CLAUDE_MODELS, OFFLINE_MODELS, VOICES, DEFAULTS, loadSettings, saveSettings,
  Cancelled, DescribeError, Cancel, fmtTime, srtTime, parseSrt, findGaps, planSlots, dialogueNear, buildPrompt, cleanDescription,
  ClaudeEngine, OllamaServer, OllamaEngine, probe, frameJpeg, sceneChanges, projectPath, newProject, loadProject, saveProject,
  described, toSrt, toVtt, toText, estimateCost, describeMovie, redescribe, speakToWav, speakAll, narrationConcat, exportMovie, wavSeconds };
