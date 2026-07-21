/**
 * ATLAS v4 — Electron preload script
 *
 * Exposes version info and IPC channels to the renderer.
 * No node integration in renderer for security.
 */

const { contextBridge, ipcRenderer } = require("electron");

contextBridge.exposeInMainWorld("atlas", {
  platform: process.platform,
  electron: process.versions.electron,
  node: process.versions.node,
  version: "4.0.0",
  onStop: (callback) => ipcRenderer.on("atlas:stop", callback),
  // Bring the ATLAS window to the foreground (used when wake word fires)
  requestFocus: () => ipcRenderer.send("atlas:focus-request"),
});
