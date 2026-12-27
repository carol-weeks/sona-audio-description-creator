// Sona Audio Description Creator for Windows: the window. Plain labelled controls for NVDA, JAWS and Narrator,
// the keys from the menus, a status line the screen reader reads when it changes, and the player.
// Copyright (C) 2026 Carol and Josh (jhdrummer3)
// License: GNU AGPL version 3 or later. See LICENSE.
"use strict";
const $ = id => document.getElementById(id);
const bridge = window.AD;
let v = null, busy = false, settings = {}, lists = {}, lastTenth = -1;
const call = async (name, ...args) => { const r = await bridge.call(name, ...args); return r || {}; };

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
  return h ? `${h}:${String(m).padStart(2, "0")}:${String(s).padStart(2, "0")}` : `${m}:${String(s).padStart(2, "0")}`;
}
let flip = false;
function status(text) { flip = !flip; $("status").textContent = text + (flip ? " " : ""); }
function setProgress(frac, msg) {
  if (frac != null) {
    const f = Math.max(0, Math.min(1, frac));
    $("bar").value = Math.round(f * 100);
    const tenth = Math.floor(f * 10 + 1e-6);
    if (tenth !== lastTenth) { lastTenth = tenth; $("bar").setAttribute("aria-valuetext", tenth * 10 + " percent done"); }
  }
  if (msg) status(msg);
}
bridge.onProgress(setProgress);
bridge.onBusy(b => { busy = b; buttons(); });

// ---------- dialogs ----------
function dialog(title, build) {
  return new Promise(done => {
    const d = $("dlg"), body = $("dlg-body");
    $("dlg-title").textContent = title; body.textContent = "";
    let result = null;
    const back = document.activeElement;
    d.onclose = () => { done(result); if (back && back.isConnected) back.focus(); };
    build(body, x => { result = x; d.close(); });
    d.showModal();
    const first = body.querySelector("input, button"); if (first) first.focus();
  });
}
const button = (label, f) => { const b = document.createElement("button"); b.textContent = label; b.onclick = f; return b; };
function message(title, text) {
  return dialog(title, (body, finish) => { const p = document.createElement("p"); p.textContent = text; body.append(p, button("OK", () => finish(true))); });
}
function ask(title, text, yes, no) {
  return dialog(title, (body, finish) => {
    const p = document.createElement("p"); p.textContent = text;
    body.append(p, button(yes || "Yes", () => finish(true)), button(no || "No", () => finish(false)));
  }).then(x => !!x);
}
function editBox(title, start) {
  return dialog(title, (body, finish) => {
    const l = document.createElement("label"), e = document.createElement("input");
    e.id = "dlg-edit"; l.htmlFor = "dlg-edit"; l.textContent = "Description"; e.value = start;
    e.onkeydown = ev => { if (ev.key === "Enter") finish(e.value); };
    body.append(l, e, button("Save", () => finish(e.value)), button("Cancel", () => finish(null)));
  });
}

// ---------- the open movie ----------
function buttons() {
  const has = !!v, ready = has && v.items.length > 0;
  $("b-desc").disabled = !has || busy;
  $("b-play").disabled = !ready || busy;
  $("b-export").disabled = !ready || busy;
  $("b-text").disabled = !ready;
  $("b-stop").disabled = !busy && !player.on;
  $("notes").disabled = !has || busy;
}
function refresh(view, selectStart) {
  v = view;
  const list = $("list"), keep = list.selectedIndex;
  list.textContent = "";
  if (v) for (const it of v.items) {
    const o = document.createElement("option");
    o.value = it.i; o.textContent = `${fmtTime(it.start)}. ${it.text}`;
    list.append(o);
  }
  if (selectStart != null && v) { const n = v.items.findIndex(it => Math.abs(it.start - selectStart) < 0.01); if (n >= 0) list.selectedIndex = n; }
  else if (keep >= 0 && keep < list.options.length) list.selectedIndex = keep;
  buttons();
}
bridge.onItems(view => { if (view) { refresh(view); if (!$("notes").value) $("notes").value = view.notes; } });
function movieText() {
  if (!v) return "No movie is open. Press Control O to open one.";
  let t = `Movie: ${v.title}.`;
  const n = v.items.length;
  if (n) { t += ` ${n} descriptions are saved.`; if (v.todo) t += ` ${v.todo} moments are not described yet; press F5 to go on.`; }
  else if (v.total) t += " Describing was started; press F5 to go on.";
  else t += " Type any character names in the notes, then press F5 to describe it.";
  return t;
}
async function open() {
  if (busy) return message("Please wait", "Stop the current job first with Control Period.");
  stopPlayer();
  const r = await call("open");
  if (r.error) return message("Cannot open", r.error);
  if (!r.value) return;
  shown(r.value);
}
function shown(view) {
  refresh(view);
  $("notes").value = view.notes;
  const t = movieText();
  $("movie").textContent = t; lastTenth = -1; setProgress(0, t);
  $("notes").focus();
}
$("notes").addEventListener("change", () => call("notes", $("notes").value));
const saveNotes = () => v ? call("notes", $("notes").value) : null;

// ---------- describing ----------
async function describe(again) {
  if (!v || busy) return;
  stopPlayer();
  await saveNotes();
  lastTenth = -1;
  const r = await call(again ? "describeAgain" : "describe");
  if (!r || (r.value == null && !r.error)) return;
  const view = await call("view"); refresh(view.value); $("movie").textContent = movieText();
  if (r.error) {
    if (!r.stopped) await message("Describing stopped", r.error);
    else { setProgress(null, "Stopped. The work so far is saved; press F5 to go on."); }
    return;
  }
  const n = v.items.length, extra = v.cost ? ` Claude cost about $${v.cost.toFixed(2)} in all.` : "";
  setProgress(1, `Finished. ${n} descriptions are ready.${extra}`);
  await message("Describing finished", `${n} descriptions are ready.${extra} Press Control P to play the movie with them, or Control E to save a described copy.`);
}
const selected = () => { const o = $("list").selectedOptions[0]; return o ? +o.value : null; };
async function redescribe() {
  const i = selected();
  if (i == null || busy) return;
  const r = await call("redescribe", i);
  if (r.error) { if (!r.stopped) await message("Could not describe again", r.error); return; }
  refresh(r.value.view, r.value.start);
  setProgress(null, r.value.text ? `New description at ${fmtTime(r.value.start)}: ${r.value.text}` : "The AI found nothing new to say there.");
  $("list").focus();
}
async function edit() {
  const i = selected();
  if (i == null) return;
  const it = v.items.find(x => x.i === i);
  const text = await editBox(`Edit description at ${fmtTime(it.start)}`, it.text);
  if (text && text.trim()) { refresh((await call("edit", i, text)).value, it.start); status("Saved."); }
}
async function remove() {
  const i = selected();
  if (i == null) return;
  const it = v.items.find(x => x.i === i);
  if (await ask("Remove this description?", it.text)) { refresh((await call("remove", i)).value); status("Removed."); }
}
$("list").addEventListener("keydown", e => {
  if (e.key === "Delete") { e.preventDefault(); remove(); }
  else if (e.key === "Enter") { e.preventDefault(); playFromSelected(); }
});
$("list").addEventListener("dblclick", () => playFromSelected());

// ---------- saving ----------
async function saveText() {
  const r = await call("saveText");
  if (r.error) return message("Could not save", r.error);
  if (r.value) message("Saved", `Saved three files next to each other: a text file to read, and SRT and VTT subtitle files. ${r.value}`);
}
async function exportMovie() {
  if (!v || !v.items.length || busy) return;
  stopPlayer(); lastTenth = -1;
  const r = await call("exportMovie");
  if (!r || (r.value == null && !r.error)) return;
  if (r.error) { setProgress(null, r.stopped ? "Saving was stopped." : r.error); return message("The movie was not saved", r.stopped ? "Saving was stopped." : r.error); }
  message("The described movie is saved", `${r.value}. Its first sound track has the descriptions. The second one is the original sound, and the descriptions are also inside as subtitles.`);
}

// ---------- the player ----------
const player = { on: false, items: [], next: 0, narrating: null, held: false, last: "" };
const video = $("video"), narr = $("narr");
function playFromSelected() {
  const i = selected();
  if (i == null) return;
  const it = v.items.find(x => x.i === i);
  playPause(Math.max(0, it.start - 0.5));
}
async function playPause(startAt) {
  if (!v || !v.items.length) return;
  if (player.on && startAt == null) {
    if (player.held) return;
    if (!video.paused) { video.pause(); if (player.narrating) narr.pause(); status(`Paused at ${fmtTime(video.currentTime)}.`); }
    else { video.play(); if (player.narrating) narr.play(); status("Playing."); }
    return;
  }
  if (busy) return;
  if (player.on) return seekTo(startAt);
  // First play: make sure all descriptions have a voice (kept after the first time).
  setProgress(0, "Getting the voice ready.");
  const r = await call("voices");
  if (r.error) { if (!r.stopped) message("Cannot play", r.error); return; }
  player.items = r.value; player.on = true; player.narrating = null; player.held = false;
  video.hidden = false; video.src = v.url;
  video.onerror = () => {
    stopPlayer();
    message("The movie cannot play here", "This kind of movie file can't be played in this window. Save a described copy as MP4 (Control E, after choosing MP4 in Settings) and play it in any player, or use VLC.");
  };
  video.onended = () => { stopPlayer(); status("The movie has ended."); };
  await new Promise(res => { if (video.readyState >= 1) res(); else video.addEventListener("loadedmetadata", res, { once: true }); setTimeout(res, 5000); });
  seekTo(startAt || 0, true);
  video.play().catch(() => {});
  status("Playing with descriptions. Control P pauses, Control Period stops.");
  buttons();
  tick();
}
function seekTo(t, quiet) {
  if (!player.on) return;
  t = Math.max(0, Math.min(t, v.duration || t));
  endNarration();
  video.currentTime = t;
  player.next = player.items.findIndex(s => s.start >= t - 0.05);
  if (player.next < 0) player.next = player.items.length;
  if (!quiet) status(`At ${fmtTime(t)}.`);
}
function seekBy(sec) { if (player.on) seekTo(video.currentTime + sec); }
function jumpDesc(step) {
  if (!player.on) return;
  const pos = video.currentTime;
  let i = null;
  if (step > 0) { const n = player.items.findIndex(s => s.start > pos + 0.5); if (n >= 0) i = n; }
  else { for (let n = 0; n < player.items.length; n++) if (player.items[n].start < pos - 2.0) i = n; }
  if (i == null) return status("No more descriptions that way.");
  seekTo(Math.max(0, player.items[i].start - 0.3));
}
function tick() {
  if (!player.on) return;
  const pos = video.currentTime, s = settings;
  if (!player.narrating && player.next < player.items.length) {
    const it = player.items[player.next];
    if (pos >= it.start) { player.next++; if (pos - it.start < 1.5) narrate(it); }
  } else if (player.narrating && s.extended && !player.held) {
    const it = player.narrating, nxt = player.next < player.items.length ? player.items[player.next].start : 1e12;
    if (pos >= Math.min(it.end, nxt) - 0.1) { player.held = true; video.pause(); }   // the description needs more time
  }
  setTimeout(tick, 100);
}
function narrate(it) {
  player.narrating = it; player.last = it.text;
  video.volume = Math.max(0, Math.min(1, +(settings.duck == null ? 0.3 : settings.duck)));
  narr.src = it.url; narr.play().catch(() => endNarration());
  // The screen reader shows it as text too, without speaking over the voice twice.
  $("status").textContent = `${fmtTime(it.start)}: ${it.text}`;
}
function endNarration() {
  narr.pause(); narr.removeAttribute("src");
  player.narrating = null;
  video.volume = 1;
  if (player.held) { player.held = false; if (player.on) video.play().catch(() => {}); }
}
narr.onended = endNarration; narr.onerror = () => { if (player.narrating) endNarration(); };
function stopPlayer() {
  if (!player.on) return;
  player.on = false; endNarration();
  video.pause(); video.removeAttribute("src"); video.load(); video.hidden = true;
  buttons();
}
function repeat() {
  if (player.last && player.on && !player.narrating) { const it = player.items.find(x => x.text === player.last); if (it) narrate(it); }
  else if (player.last) status(player.last);
}
function tellTime() { status(player.on ? `${fmtTime(video.currentTime, true)} of ${fmtTime(v.duration, true)}.` : "The movie is not playing."); }
async function stop() {
  if (busy) { await call("stop"); status("Stopping. Please wait."); }
  else if (player.on) { stopPlayer(); status("Stopped playing."); }
}

// ---------- settings ----------
function fill(sel, items, value) {
  sel.textContent = "";
  for (const [k, label] of items) { const o = document.createElement("option"); o.value = k; o.textContent = label; sel.append(o); }
  sel.value = value; if (sel.selectedIndex < 0) sel.selectedIndex = 0;
}
async function openSettings() {
  settings = (await call("settings")).value;
  fill($("s-claude"), lists.claude, settings.claude_model);
  fill($("s-offline"), lists.offline, settings.offline_model);
  fill($("s-voice"), lists.voices, settings.voice);
  $("s-engine").value = settings.engine; $("s-key").value = settings.api_key || ""; $("s-detail").value = settings.detail;
  $("s-rate").value = settings.speech_rate; $("s-duck").value = Math.round(settings.duck * 100); $("s-gap").value = settings.min_gap;
  $("s-extended").checked = !!settings.extended; $("s-format").value = settings.export_format;
  const d = $("settings"), back = document.activeElement;
  d.onclose = () => { if (back && back.isConnected) back.focus(); };
  d.showModal(); $("s-engine").focus();
}
const clamp = (x, lo, hi, dflt) => { x = parseFloat(x); return isNaN(x) ? dflt : Math.max(lo, Math.min(hi, x)); };
$("s-save").onclick = async () => {
  const s = { engine: $("s-engine").value, claude_model: $("s-claude").value, api_key: $("s-key").value.trim(), offline_model: $("s-offline").value,
    detail: $("s-detail").value, voice: $("s-voice").value, speech_rate: Math.round(clamp($("s-rate").value, 0.6, 2, 1) * 100) / 100,
    duck: Math.round(clamp($("s-duck").value, 0, 100, 30)) / 100, min_gap: clamp($("s-gap").value, 1, 10, 2),
    extended: $("s-extended").checked, export_format: $("s-format").value };
  settings = (await call("saveSettings", s)).value;
  $("settings").close(); status("Settings saved.");
};
$("s-cancel").onclick = () => $("settings").close();

const KEYS = `Control O: open a movie.
F5: describe the movie (or go on where it stopped).
Control Period: stop describing, playing or saving.
Control P: play the movie with descriptions, or pause it.
Control Left and Control Right: go back or forward 10 seconds.
Control Shift Left and Control Shift Right: go to the previous or next description.
Control R: say the last description again.
Control T: tell the time in the movie.
Control E: save a copy of the movie with the descriptions mixed in.
Control S: save the descriptions as text and subtitles.
Control Comma: settings.
In the list of descriptions: Enter plays from there, F2 edits, Delete removes, Control D asks the AI to describe that moment again.
F1: this help. Control Q: quit.`;
function keysHelp() {
  return dialog("Keys", (body, finish) => {
    for (const line of KEYS.split("\n")) { const p = document.createElement("p"); p.textContent = line; p.tabIndex = -1; body.append(p); }
    body.append(button("OK", () => finish(true)));
  });
}
const about = () => message("About", `Sona Audio Description Creator ${lists.version} for Windows. Copyright (C) 2026 Carol and Josh (jhdrummer3). Free software under the GNU Affero General Public License, version 3 or later. It uses ffmpeg, whisper.cpp and Piper. Describing movies you own, for your own use, is fine. Do not share copies of whole movies with the descriptions mixed in; sharing only the description text is much safer.`);

// ---------- commands ----------
const CMDS = { open, describe: () => describe(false), describeAgain: () => describe(true), redescribe, edit, stop, play: () => playPause(),
  back: () => seekBy(-10), forward: () => seekBy(10), prev: () => jumpDesc(-1), next: () => jumpDesc(1), repeat, time: tellTime,
  export: exportMovie, saveText, settings: openSettings, keys: keysHelp, about };
bridge.onCommand(c => { if ($("dlg").open || $("settings").open) return; if (CMDS[c]) CMDS[c](); });
for (const [id, c] of [["b-open", "open"], ["b-desc", "describe"], ["b-play", "play"], ["b-export", "export"], ["b-text", "saveText"], ["b-stop", "stop"], ["b-settings", "settings"]]) $(id).onclick = () => CMDS[c]();
(async () => {
  lists = (await call("lists")).value;
  settings = (await call("settings")).value;
  const view = (await call("view")).value;
  if (view) shown(view); else $("b-open").focus();
})();
