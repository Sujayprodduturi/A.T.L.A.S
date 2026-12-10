/**
 * ATLAS v4 — Electron main process
 *
 * 1. Spawns Python FastAPI backend as child process
 * 2. Waits for /health to respond
 * 3. Opens BrowserWindow at http://localhost:8787
 * 4. On close → kills Python process
 */

const { app, BrowserWindow, globalShortcut, ipcMain, Notification, shell } = require("electron");
const { spawn } = require("child_process");
const fs = require("fs");
const path = require("path");
const http = require("http");

const { setupTray } = require("./tray");
const { registerHotkey } = require("./hotkey");

// ── Config ──
const BACKEND_PORT = 8787;
const BACKEND_URL = `http://127.0.0.1:${BACKEND_PORT}`;
const HEALTH_URL = `${BACKEND_URL}/health`;
const HEALTH_POLL_MS = 500;
const HEALTH_TIMEOUT_MS = 30000;

let mainWindow = null;
let pythonProcess = null;
let logStream = null;
let restartAttempts = 0;
let restartTimer = null;
let watchdogTimer = null;
let consecutiveHealthFails = 0;

function appendLog(line) {
  const stamp = new Date().toISOString();
  const entry = `[${stamp}] ${line}\n`;
  try {
    if (!logStream) {
      const logDir = path.join(getProjectRoot(), "logs");
      fs.mkdirSync(logDir, { recursive: true });
      logStream = fs.createWriteStream(path.join(logDir, "backend.log"), { flags: "a" });
    }
    logStream.write(entry);
  } catch (_) {}
}

// ── Resolve paths ──
function getBackendDir() {
  // In dev: project_root/backend
  // In packaged: resources/backend
  if (app.isPackaged) {
    return path.join(process.resourcesPath, "backend");
  }
  return path.join(__dirname, "..", "backend");
}

function getProjectRoot() {
  if (app.isPackaged) {
    return path.dirname(process.resourcesPath);
  }
  return path.join(__dirname, "..");
}

// ── Spawn Python backend (with persistent logs + auto-restart supervisor) ──
function startBackend() {
  if (pythonProcess || app.isQuitting) return;
  const backendDir = getBackendDir();
  const pythonCmd = process.platform === "win32" ? "python" : "python3";

  console.log(`[ATLAS] Starting backend in: ${backendDir}`);
  appendLog(`[ATLAS] Starting backend in: ${backendDir}`);

  pythonProcess = spawn(pythonCmd, ["-u", "main.py"], {
    cwd: backendDir,
    env: {
      ...process.env,
      PYTHONUNBUFFERED: "1",
    },
    stdio: ["ignore", "pipe", "pipe"],
  });

  pythonProcess.stdout.on("data", (data) => {
    const s = data.toString();
    process.stdout.write(`[backend] ${s}`);
    appendLog(`[stdout] ${s.trimEnd()}`);
  });

  pythonProcess.stderr.on("data", (data) => {
    const s = data.toString();
    process.stderr.write(`[backend] ${s}`);
    appendLog(`[stderr] ${s.trimEnd()}`);
  });

  pythonProcess.on("error", (err) => {
    console.error("[ATLAS] Failed to start Python backend:", err.message);
    appendLog(`[ERROR] Failed to start Python backend: ${err.message}`);
  });

  pythonProcess.on("exit", (code, signal) => {
    console.log(`[ATLAS] Backend exited: code=${code} signal=${signal}`);
    appendLog(`[EXIT] Backend exited: code=${code} signal=${signal}`);
    pythonProcess = null;

    if (!app.isQuitting) {
      restartAttempts += 1;
      const delayMs = Math.min(30000, 2000 * Math.pow(2, Math.min(restartAttempts - 1, 4)));
      console.log(`[ATLAS] Auto-restarting backend in ${delayMs / 1000}s (attempt ${restartAttempts})...`);
      appendLog(`[SUPERVISOR] Auto-restarting backend in ${delayMs / 1000}s (attempt ${restartAttempts})`);
      if (restartTimer) clearTimeout(restartTimer);
      restartTimer = setTimeout(async () => {
        restartTimer = null;
        startBackend();
        try {
          await waitForHealth();
          restartAttempts = 0;
          consecutiveHealthFails = 0;
          if (mainWindow && !mainWindow.isDestroyed()) {
            mainWindow.webContents.executeJavaScript(
              "if (typeof checkConnectors==='function'){checkConnectors();connectWS();loadOrchestratorJobs();loadStudioPulse();}"
            ).catch(() => {});
          }
        } catch (err) {
          appendLog(`[SUPERVISOR] Restart health check failed: ${err.message}`);
        }
      }, delayMs);
    }
  });
}

function startWatchdog() {
  if (watchdogTimer) clearInterval(watchdogTimer);
  watchdogTimer = setInterval(() => {
    if (app.isQuitting) return;
    const req = http.get(HEALTH_URL, { timeout: 5000 }, (res) => {
      res.resume();
      if (res.statusCode === 200) {
        consecutiveHealthFails = 0;
        restartAttempts = 0;
      } else {
        consecutiveHealthFails += 1;
      }
    });
    req.on("error", () => {
      consecutiveHealthFails += 1;
      if (consecutiveHealthFails >= 3 && !restartTimer) {
        appendLog("[WATCHDOG] 3 consecutive /health failures — restarting backend");
        consecutiveHealthFails = 0;
        killBackend();
        startBackend();
      }
    });
    req.on("timeout", () => {
      req.destroy();
    });
  }, 30000);
}

// ── Wait for backend health ──
function waitForHealth() {
  return new Promise((resolve, reject) => {
    const start = Date.now();

    const poll = () => {
      if (Date.now() - start > HEALTH_TIMEOUT_MS) {
        return reject(new Error("Backend health check timed out after 30s"));
      }

      http
        .get(HEALTH_URL, (res) => {
          let body = "";
          res.on("data", (chunk) => (body += chunk));
          res.on("end", () => {
            try {
              const data = JSON.parse(body);
              if (data.ok) {
                console.log(`[ATLAS] Backend healthy: ${body}`);
                return resolve();
              }
            } catch {}
            setTimeout(poll, HEALTH_POLL_MS);
          });
        })
        .on("error", () => {
          setTimeout(poll, HEALTH_POLL_MS);
        });
    };

    poll();
  });
}

// ── Create main window ──
function createWindow() {
  mainWindow = new BrowserWindow({
    width: 1440,
    height: 900,
    minWidth: 1200,
    minHeight: 700,
    title: "A.T.L.A.S",
    backgroundColor: "#020408",
    autoHideMenuBar: true,
    show: false,
    webPreferences: {
      nodeIntegration: false,
      contextIsolation: true,
      preload: path.join(__dirname, "preload.js"),
    },
  });

  mainWindow.loadURL(BACKEND_URL);

  mainWindow.once("ready-to-show", () => {
    mainWindow.show();
  });

  // Minimize to tray instead of closing
  mainWindow.on("close", (e) => {
    if (!app.isQuitting) {
      e.preventDefault();
      mainWindow.hide();
    }
  });

  mainWindow.on("closed", () => {
    mainWindow = null;
  });
}

// ── Kill backend on quit ──
function killBackend() {
  if (pythonProcess) {
    console.log("[ATLAS] Stopping backend...");
    if (process.platform === "win32") {
      // On Windows, spawn taskkill to ensure child tree dies
      spawn("taskkill", ["/pid", pythonProcess.pid.toString(), "/f", "/t"], {
        stdio: "ignore",
      });
    } else {
      pythonProcess.kill("SIGTERM");
    }
    pythonProcess = null;
  }
}

// ── App lifecycle ──
if (process.platform === "win32") {
  app.setAppUserModelId("com.atlas.assistant");
}

app.whenReady().then(async () => {
  // Start backend
  startBackend();

  try {
    await waitForHealth();
  } catch (err) {
    console.error("[ATLAS]", err.message);
    app.quit();
    return;
  }

  // Create window
  createWindow();

  // Setup tray + hotkey + backend health watchdog
  setupTray(mainWindow, app);
  registerHotkey(mainWindow);
  startWatchdog();

  // Wake-word IPC: when the renderer receives the wake WS event, it calls
  // atlas.requestFocus(). Bring the window to the foreground so Wispr Flow
  // or the mic input can capture the user's speech.
  ipcMain.on("atlas:focus-request", () => {
    if (!mainWindow) return;
    if (!mainWindow.isVisible()) mainWindow.show();
    if (mainWindow.isMinimized()) mainWindow.restore();
    mainWindow.focus();
    mainWindow.moveTop();
  });

  // Open web-search source links in the user's default browser. Only http(s)
  // URLs are allowed — never file:, javascript:, or other schemes.
  ipcMain.on("atlas:open-external", (_e, url) => {
    if (typeof url === "string" && /^https?:\/\//i.test(url)) {
      shell.openExternal(url);
    }
  });

  // Native Windows/desktop notification for approval_needed / job_completed
  ipcMain.on("atlas:notify", (_e, payload) => {
    try {
      if (!Notification.isSupported()) return;
      const title = String(payload?.title || "A.T.L.A.S").slice(0, 120);
      const body = String(payload?.body || "").slice(0, 300);
      const n = new Notification({ title, body, silent: false });
      n.on("click", () => {
        if (!mainWindow) return;
        if (!mainWindow.isVisible()) mainWindow.show();
        if (mainWindow.isMinimized()) mainWindow.restore();
        mainWindow.focus();
        mainWindow.moveTop();
      });
      n.show();
    } catch (err) {
      console.error("[ATLAS] Notification failed:", err.message);
    }
  });

  app.on("activate", () => {
    if (BrowserWindow.getAllWindows().length === 0) {
      createWindow();
    } else if (mainWindow) {
      mainWindow.show();
    }
  });
});

app.on("before-quit", () => {
  app.isQuitting = true;
  if (restartTimer) clearTimeout(restartTimer);
  if (watchdogTimer) clearInterval(watchdogTimer);
  globalShortcut.unregisterAll();
  killBackend();
  if (logStream) { try { logStream.end(); } catch (_) {} }
});

app.on("window-all-closed", () => {
  if (process.platform !== "darwin") {
    app.quit();
  }
});

// Export for tray/hotkey modules
module.exports = { getMainWindow: () => mainWindow };
