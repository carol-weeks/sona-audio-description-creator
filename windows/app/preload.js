// Sona Audio Description Creator for Windows: what the window may ask of the working part.
// Copyright (C) 2026 Carol and Josh (jhdrummer3)
// License: GNU AGPL version 3 or later. See LICENSE.
"use strict";
const { contextBridge, ipcRenderer } = require("electron");
contextBridge.exposeInMainWorld("AD", {
  call: (name, ...args) => ipcRenderer.invoke("ad", name, args),
  isScreenReaderOn: () => ipcRenderer.sendSync("reader"),
  onProgress: f => ipcRenderer.on("progress", (_e, frac, msg) => f(frac, msg)),
  onItems: f => ipcRenderer.on("items", (_e, v) => f(v)),
  onBusy: f => ipcRenderer.on("busy", (_e, b) => f(b)),
  onCommand: f => ipcRenderer.on("command", (_e, c) => f(c)),
});
