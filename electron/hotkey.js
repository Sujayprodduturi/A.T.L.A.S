/**
 * ATLAS v4 — Global hotkeys
 *
 * Ctrl+Space  — toggle ATLAS window visibility
 * Ctrl+Shift+S — stop ATLAS response + TTS (works even when minimized)
 */

const { globalShortcut } = require("electron");

function registerHotkey(mainWindow) {
  // Toggle visibility
  const toggleOk = globalShortcut.register("CommandOrControl+Space", () => {
    if (!mainWindow) return;
    if (mainWindow.isVisible()) {
      mainWindow.hide();
    } else {
      mainWindow.show();
      mainWindow.focus();
    }
  });

  if (toggleOk) {
    console.log("[ATLAS] Global hotkey registered: Ctrl+Space (toggle)");
  } else {
    console.warn("[ATLAS] Failed to register Ctrl+Space — may conflict with another app");
  }

  // Global stop — kills TTS and in-flight response from anywhere
  const stopOk = globalShortcut.register("CommandOrControl+Shift+S", () => {
    if (!mainWindow) return;
    mainWindow.webContents.send("atlas:stop");
    console.log("[ATLAS] Stop signal sent");
  });

  if (stopOk) {
    console.log("[ATLAS] Global hotkey registered: Ctrl+Shift+S (stop)");
  } else {
    console.warn("[ATLAS] Failed to register Ctrl+Shift+S — may conflict with another app");
  }
}

module.exports = { registerHotkey };
