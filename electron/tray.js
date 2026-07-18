/**
 * ATLAS v4 — System tray
 *
 * Right-click menu: Show, Hide, Separator, Quit
 * Left-click: toggle window visibility
 */

const { Tray, Menu, nativeImage } = require("electron");
const path = require("path");

let tray = null;

function setupTray(mainWindow, app) {
  // Create a simple 16x16 tray icon programmatically (cyan dot)
  // In production, replace with a proper .ico / .png
  const iconPath = path.join(__dirname, "assets", "tray-icon.png");

  let trayIcon;
  try {
    trayIcon = nativeImage.createFromPath(iconPath);
    if (trayIcon.isEmpty()) throw new Error("empty");
  } catch {
    // Fallback: create a 16x16 cyan square programmatically
    trayIcon = nativeImage.createEmpty();
    const size = 16;
    const buffer = Buffer.alloc(size * size * 4);
    for (let i = 0; i < size * size; i++) {
      buffer[i * 4] = 79;      // R
      buffer[i * 4 + 1] = 209; // G
      buffer[i * 4 + 2] = 255; // B
      buffer[i * 4 + 3] = 255; // A
    }
    trayIcon = nativeImage.createFromBuffer(buffer, { width: size, height: size });
  }

  tray = new Tray(trayIcon);
  tray.setToolTip("A.T.L.A.S — Autonomous Tactical Liaison & Advisory System");

  const contextMenu = Menu.buildFromTemplate([
    {
      label: "Show ATLAS",
      click: () => {
        if (mainWindow) {
          mainWindow.show();
          mainWindow.focus();
        }
      },
    },
    {
      label: "Hide",
      click: () => {
        if (mainWindow) mainWindow.hide();
      },
    },
    { type: "separator" },
    {
      label: "Quit",
      click: () => {
        app.isQuitting = true;
        app.quit();
      },
    },
  ]);

  tray.setContextMenu(contextMenu);

  // Left-click toggles visibility
  tray.on("click", () => {
    if (mainWindow) {
      if (mainWindow.isVisible()) {
        mainWindow.hide();
      } else {
        mainWindow.show();
        mainWindow.focus();
      }
    }
  });
}

module.exports = { setupTray };
