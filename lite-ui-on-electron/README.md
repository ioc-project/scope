# SCOPE Lite desktop (Electron)

An Electron window around the SCOPE Lite dashboard. The `scope-lite` daemon already serves the
built Lite UI and the SCOPE API from one address (`http://127.0.0.1:8088`), so this app only makes
sure the daemon is running and opens that address. `lite-ui` is not modified, and there is no CORS
setting to change.

- If a daemon already answers on the port, it is reused and left running when the app closes.
- Otherwise the app starts `scope-lite run` and stops it (SIGTERM, so jobs drain) on quit.
- Navigation stays on the dashboard; other links open in the system browser.

## Prerequisites

- Node 20+ and corepack
- `scope-lite` installed and initialised (see below), with Neo4j reachable as set in
  `~/.scope-lite/.env`
- The Lite UI built: `npm run build:ui` (runs the `lite-ui` build)

## Run

Install the backend from the repository root:

```bash
cd backend
uv sync --package ioc-scope-lite
uv run --package ioc-scope-lite scope-lite init
cd ..
```

Set the Neo4j credentials in `~/.scope-lite/.env` and make sure Neo4j is running.
Then start the desktop shell:

```bash
cd lite-ui-on-electron
npm install
npm run build:ui
npm start
```

Run `npm run build:ui` once and after UI changes. Copy commands without trailing inline comments:
interactive zsh may pass the `#` and following words as arguments instead of treating them as a comment.

## Settings

| Variable | Default | |
|---|---|---|
| `SCOPE_LITE_UI_HOST` | `127.0.0.1` | where the dashboard listens |
| `SCOPE_LITE_UI_PORT` | `8088` | same variable the daemon reads |
| `SCOPE_LITE_BIN` | checkout's `backend/.venv`, then `scope-lite` on `PATH` | path of the executable |
| `SCOPE_LITE_UI_DIR` | `lite-ui/dist` of the checkout | built UI the daemon serves |

When the app is opened from the Dock or Finder, `PATH` is minimal: `~/.local/bin`,
`/opt/homebrew/bin` and `/usr/local/bin` are added, or set `SCOPE_LITE_BIN`.
An unpackaged checkout also finds `backend/.venv/bin/scope-lite` automatically
(`backend/.venv/Scripts/scope-lite.exe` on Windows). Packaged apps require an installed command or
an explicit `SCOPE_LITE_BIN`. For example, from `lite-ui-on-electron`:

```bash
SCOPE_LITE_BIN="$PWD/../backend/.venv/bin/scope-lite" npm start
```

`spawn scope-lite ENOENT` means the executable could not be found; building the UI does not install
the Python backend. Run the backend installation commands above before retrying.

## Package

```bash
npm run dist
```

Electron-builder writes the dmg/AppImage/nsis packages to `out/`.

This packages the shell only. `scope-lite` and Neo4j are still expected on the machine. To ship the
daemon too, build it into a standalone executable (for example with PyInstaller), add it under
`extraResources` in `package.json`, and point `SCOPE_LITE_BIN` at it from `main.js`.
