/*
 * Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
 * SPDX-License-Identifier: Apache-2.0
 */

// Electron shell for the SCOPE Lite dashboard.
//
// The `scope-lite` daemon serves the built Lite UI and the SCOPE API from one origin, so the
// window just loads that address: the UI needs no change and no CORS setting. If a daemon already
// answers there it is reused (and left running on quit); otherwise one is started and stopped
// with the app.
//
// Settings (environment variables):
//   SCOPE_LITE_UI_HOST   default 127.0.0.1
//   SCOPE_LITE_UI_PORT   default 8088 (same variable the daemon reads)
//   SCOPE_LITE_BIN       executable override (otherwise checkout backend/.venv, then PATH)
//   SCOPE_LITE_UI_DIR    built UI the daemon serves (default: lite-ui/dist of the checkout)

const { app, BrowserWindow, dialog, shell } = require('electron');
const { spawn } = require('child_process');
const fs = require('fs');
const os = require('os');
const path = require('path');

const HOST = process.env.SCOPE_LITE_UI_HOST || '127.0.0.1';
const PORT = Number(process.env.SCOPE_LITE_UI_PORT || 8088);
const ORIGIN = `http://${HOST}:${PORT}`;
const START_TIMEOUT_MS = 60_000;
const STOP_TIMEOUT_MS = 10_000;

let daemon = null; // the process this app started, if any
let logTail = '';
let quitting = false;

const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));

// Apps started from the Dock or Finder do not get the PATH of the shell: add the usual places.
function daemonEnv() {
  const extra = [
    path.join(os.homedir(), '.local', 'bin'),
    '/opt/homebrew/bin',
    '/usr/local/bin',
  ];
  const parts = (process.env.PATH || '').split(path.delimiter).filter(Boolean);
  return {
    ...process.env,
    SCOPE_LITE_UI_HOST: HOST,
    SCOPE_LITE_UI_PORT: String(PORT),
    PATH: [...parts, ...extra.filter((p) => !parts.includes(p))].join(path.delimiter),
  };
}

// 'ready': the dashboard answers with its page. 'api-only': something answers but there is no
// page (the UI is not built). 'down': nothing answers.
async function probe() {
  try {
    const res = await fetch(`${ORIGIN}/`, { signal: AbortSignal.timeout(2000) });
    const type = res.headers.get('content-type') || '';
    return res.ok && type.includes('text/html') ? 'ready' : 'api-only';
  } catch {
    return 'down';
  }
}

function startDaemon() {
  const checkoutBin = path.join(
    __dirname,
    '..',
    'backend',
    '.venv',
    process.platform === 'win32' ? 'Scripts' : 'bin',
    process.platform === 'win32' ? 'scope-lite.exe' : 'scope-lite'
  );
  const bin = process.env.SCOPE_LITE_BIN ||
    (!app.isPackaged && fs.existsSync(checkoutBin) ? checkoutBin : 'scope-lite');
  daemon = spawn(bin, ['run'], { env: daemonEnv(), stdio: ['ignore', 'pipe', 'pipe'] });
  const keep = (chunk) => {
    logTail = (logTail + chunk.toString()).slice(-4000);
  };
  daemon.stdout.on('data', keep);
  daemon.stderr.on('data', keep);
  daemon.on('error', (err) => {
    logTail += `\nCannot run "${bin}": ${err.message}`;
    if (err.code === 'ENOENT') {
      logTail += '\n\nInstall and initialise SCOPE Lite from the checkout:\n' +
        '  cd backend\n' +
        '  uv sync --package ioc-scope-lite\n' +
        '  uv run --package ioc-scope-lite scope-lite init\n\n' +
        'Set the Neo4j credentials in ~/.scope-lite/.env, then restart this app.\n' +
        'If scope-lite is installed elsewhere, set SCOPE_LITE_BIN to its full executable path.';
    }
    daemon = null;
  });
  daemon.on('exit', (code, signal) => {
    logTail += `\nscope-lite exited (code ${code}, signal ${signal}).`;
    daemon = null;
    if (!quitting) {
      dialog.showErrorBox('SCOPE Lite stopped', logTail.slice(-1500));
      app.quit();
    }
  });
}

async function waitUntilReady() {
  const deadline = Date.now() + START_TIMEOUT_MS;
  while (Date.now() < deadline) {
    const state = await probe();
    if (state === 'ready') return;
    if (state === 'api-only') {
      throw new Error(
        'The daemon is running but does not serve the dashboard: the Lite UI is not built.\n\n' +
          'Build it with:\n  cd lite-ui && corepack enable && yarn install --immutable && yarn build'
      );
    }
    if (!daemon) throw new Error(`scope-lite is not running.\n\n${logTail.slice(-1500)}`);
    await sleep(500);
  }
  throw new Error(`scope-lite did not answer on ${ORIGIN} within ${START_TIMEOUT_MS / 1000}s.\n\n${logTail.slice(-1500)}`);
}

async function ensureDaemon() {
  const state = await probe();
  if (state === 'ready') return;
  if (state === 'api-only') await waitUntilReady(); // throws the build hint
  startDaemon();
  await waitUntilReady();
}

function stopDaemon() {
  return new Promise((resolve) => {
    if (!daemon) return resolve();
    const child = daemon;
    const timer = setTimeout(() => child.kill('SIGKILL'), STOP_TIMEOUT_MS);
    child.once('exit', () => {
      clearTimeout(timer);
      resolve();
    });
    child.kill('SIGTERM'); // the daemon drains its jobs on shutdown
  });
}

function createWindow() {
  const win = new BrowserWindow({
    width: 1440,
    height: 900,
    title: 'SCOPE Lite',
    webPreferences: { contextIsolation: true, nodeIntegration: false, sandbox: true },
  });
  // The window shows the dashboard and nothing else: other addresses open in the system browser.
  const external = (url) => {
    if (/^https?:/i.test(url)) shell.openExternal(url);
  };
  win.webContents.setWindowOpenHandler(({ url }) => {
    external(url);
    return { action: 'deny' };
  });
  win.webContents.on('will-navigate', (event, url) => {
    if (new URL(url).origin !== ORIGIN) {
      event.preventDefault();
      external(url);
    }
  });
  win.loadURL(ORIGIN);
  return win;
}

if (!app.requestSingleInstanceLock()) {
  app.quit();
} else {
  app.on('second-instance', () => {
    const [win] = BrowserWindow.getAllWindows();
    if (win) {
      if (win.isMinimized()) win.restore();
      win.focus();
    }
  });

  app.whenReady().then(async () => {
    try {
      await ensureDaemon();
    } catch (err) {
      dialog.showErrorBox('SCOPE Lite cannot start', err.message);
      await stopDaemon();
      app.quit();
      return;
    }
    createWindow();
    app.on('activate', () => {
      if (BrowserWindow.getAllWindows().length === 0) createWindow();
    });
  });

  app.on('window-all-closed', () => app.quit());

  app.on('before-quit', (event) => {
    if (quitting || !daemon) return;
    quitting = true;
    event.preventDefault();
    stopDaemon().then(() => app.quit());
  });
}
