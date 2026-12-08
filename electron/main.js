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

// ── Spawn Python backend ──
function startBackend() {
  const backendDir = getBackendDir();
  const pythonCmd = process.platform === "win32" ? "python" : "python3";

  console.log(`[ATLAS] Starting backend in: ${backendDir}`);

  pythonProcess = spawn(pythonCmd, ["-u", "main.py"], {
    cwd: backendDir,
    env: {
      ...process.env,
      PYTHONUNBUFFERED: "1",
    },
    stdio: ["ignore", "pipe", "pipe"],
  });

  pythonProcess.stdout.on("data", (data) => {
    process.stdout.write(`[backend] ${data}`);
  });

  pythonProcess.stderr.on("data", (data) => {
    process.stderr.write(`[backend] ${data}`);
  });

  pythonProcess.on("error", (err) => {
    console.error("[ATLAS] Failed to start Python backend:", err.message);
  });

  pythonProcess.on("exit", (code, signal) => {
    console.log(`[ATLAS] Backend exited: code=${code} signal=${signal}`);
    pythonProcess = null;
  });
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

  // Setup tray + hotkey
  setupTray(mainWindow, app);
  registerHotkey(mainWindow);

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
  globalShortcut.unregisterAll();
  killBackend();
});

app.on("window-all-closed", () => {
  if (process.platform !== "darwin") {
    app.quit();
  }
});

// Export for tray/hotkey modules
module.exports = { getMainWindow: () => mainWindow };
