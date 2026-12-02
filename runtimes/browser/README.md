# Browser runtime

Reference MCP server for the browser tools. The manifests in `catalog/browser/` are the contract. This package loads each tool's name, description, and schemas from those files at startup.

The server speaks MCP over stdio. A remote agent drives one headed Chrome session. On a login wall it calls `handoff`. Benny opens the returned URL, uses the same live browser through noVNC, and presses Done or Cancel. The page is one slim dark bar with the handoff reason, or "Sign in or finish the step, then click Done." when no reason was given, and compact Done and Cancel buttons. The remote screen fills the rest. Optional `done_when` names the page after sign-in. `url_matches` is matched against the page URL without the query string or fragment (`scheme://host[:port]/path`). `selector_present` and `text_present` count only visible elements. Auto-complete waits until that condition has been false once in the handoff and then true on two consecutive polls. A condition that is already true on the first poll does not auto-complete. The result then has `completed_by` `auto` and `reason` `auto_detected`.

## Run

From the repo root, with nothing installed globally:

```
uv run --project runtimes/browser python -m agent_tools_browser
```

The default browser is the system binary `/usr/bin/google-chrome` (Playwright channel `chrome`). The process starts Xvfb on a free display and does not attach to a display that is already in use. `x11vnc` and `websockify` start only during `handoff` and stop when the call returns. The next handoff waits until the previous page server and websockify have closed their ports, so a fixed port such as the container's `8765` and `8766` can be bound again. A bind that still fails returns `share_failed` with a `detail` naming the port, the errno, and the process that holds it when that is cheap to read. websockify serves a small `view.html` plus the noVNC trees that page imports (`core` and `vendor`, including pako) from `/usr/share/novnc`. The frame scales to fit and does not show noVNC's control bar.

To run that server inside a container, register `runtimes/browser/bin/agent-tools-browser` instead of this command. The section below is that launcher.

## Environment

Set these in the server process. The repo never stores their values.

- `AGENT_TOOLS_BROWSER_PROFILE`: directory for the persistent Chrome profile and the shared auth store. The primary session also writes an X authority file and handoff token files under a sibling directory named `<profile-name>.runtime`. A second live session does not point Chrome at this directory. See Profile lock and auth store.
- `AGENT_TOOLS_NOTIFY_WEBHOOK`: URL that receives one JSON POST when a handoff starts. The body is `reason`, `url`, and `expires_at`. No variable, or a failed POST, returns `notify_failed` and tears the share down.
- `AGENT_TOOLS_BROWSER_CHANNEL`: `chrome` (the default when unset) uses system Chrome. `chromium` uses Playwright's bundled Chromium. Install that browser once with `uv run --project runtimes/browser playwright install chromium`. The container image sets `chromium` because linux/arm64 has no Google Chrome package.
- `AGENT_TOOLS_HANDOFF_PORT`: TCP port the handoff page binds. Unset chooses a free port. `0` is rejected here. The container launcher, not this process, turns unset, empty, `0`, and `auto` into a published host port and passes that port as `AGENT_TOOLS_PUBLIC_HANDOFF_PORT`.
- `AGENT_TOOLS_NOVNC_PORT`: TCP port websockify binds. Unset chooses a free port. `0` is rejected here. x11vnc stays on its own free localhost port. The launcher passes the published host port as `AGENT_TOOLS_PUBLIC_NOVNC_PORT`.
- `AGENT_TOOLS_PUBLIC_HANDOFF_PORT`: port in the URL posted to the webhook. Unset uses the bound handoff port.
- `AGENT_TOOLS_PUBLIC_NOVNC_PORT`: port in the page's noVNC frame. Unset uses the bound noVNC port. The page's `data-novnc-port` stays the bound port.
- `AGENT_TOOLS_BIND_ADDRESS`: address the handoff page and websockify bind. Unset is `127.0.0.1`. A container sets `0.0.0.0` so published ports reach the listeners.
- `AGENT_TOOLS_PUBLIC_HOST`: host in the URL posted to the webhook and in the page's noVNC frame. Unset is `127.0.0.1`. Benny's browser loads this host, so it is the address published on the machine in front of the container.

`AGENT_TOOLS_ROOT` is optional. It points at the repo root when the process cannot find `catalog/browser/` from its own files or the working directory.

## Register with a harness

Point the MCP client at the stdio command above. Put `AGENT_TOOLS_BROWSER_PROFILE` and `AGENT_TOOLS_NOTIFY_WEBHOOK` in the server environment. A typical client entry:

```json
{
  "mcpServers": {
    "browser": {
      "command": "uv",
      "args": ["run", "--project", "runtimes/browser", "python", "-m", "agent_tools_browser"]
    }
  }
}
```

Add `AGENT_TOOLS_BROWSER_PROFILE` and `AGENT_TOOLS_NOTIFY_WEBHOOK` to that server's environment in the host that launches the harness. Do not commit the values.

The MCP tool names are `navigate`, `read`, `screenshot`, `handoff`, `click`, `type`, `scroll`, `select`, `wait_for`, and `upload`. Each one is the tool segment of the catalog manifest name (`browser.navigate` and the rest stay fully qualified in `catalog/browser/`). Register this server as `browser` so that server name is the namespace. Grok Build and Claude Code admit only letters, digits, underscores, and hyphens in a tool name. Inputs that fail the manifest schema, and results that fail it, come back as that tool's declared error codes. The error JSON also has `detail` naming what to send next. Published schemas are flat objects. The server still accepts a bare scroll number as an absolute page offset and a bare click string as a target. `scroll` also accepts top-level `dx` and `dy`, `scroll_y` or `y`, and `delta` as a number of pixels down. A point or locator scroll moves the nearest ancestor that can scroll on that axis, including inside a frame, and the result includes `scrolled`. `type` reports `typed.value` and waits briefly for a debounced render before the screenshot. Locators are searched in every frame. `navigate` includes `status` when a response arrived. A download URL returns `navigation_failed` with a detail that says so.

## Run in a container

`runtimes/browser/bin/agent-tools-browser` is the stdio command to register. It is POSIX sh. It chooses an engine, then runs that engine with `run -i --rm` under a unique container name. The harness speaks MCP on the container's stdin and stdout. When the client closes stdin or signals the launcher, the launcher stops and removes that container. The handoff page and noVNC are published on `127.0.0.1`.

Benny's Mac is Apple Silicon. Podman runs the image in a linux/arm64 virtual machine. The same launcher uses Docker on Linux.

### Engine

- `AGENT_TOOLS_CONTAINER_ENGINE` when it is set (`docker` or `podman`).
- Otherwise `docker`, when `docker` is on `PATH` and `docker info` succeeds.
- Otherwise `podman`.

A `docker` binary whose `--version` or `info` text contains `podman` is Podman's compat shim. The launcher treats that shim as Podman. A Mac that has only Podman works, including when `docker` is that shim.

### Stopped engine

If the chosen engine's VM or daemon is not running, the launcher starts it.

- Podman: `podman machine list` shows a machine and none of them are running or starting. The launcher starts the default stopped machine, or the first stopped machine when none is the default. It does not create a machine. Podman 5 prints a trailing `*` on the default machine's name. The launcher strips that character before `podman machine start`. A machine whose `Starting` field is true is left alone. The launcher waits for `podman info` instead of calling start again.
- Docker Desktop: `docker desktop status` reports that Desktop is stopped. The launcher runs `docker desktop start`. A `docker info` failure with no Desktop status is not treated as Docker Desktop. The launcher then keeps the Podman fallback above.

`AGENT_TOOLS_AUTO_START_ENGINE` chooses what happens when a stopped machine or Desktop can be started:

- `always` (the default). Start without asking.
- `ask`. On macOS the launcher shows an osascript dialog with Start and Cancel. Elsewhere it prompts on `/dev/tty` when that terminal can be opened. The prompt is not read from the MCP stdin.
- `never`. Do not start. The MCP connection stays up in degraded mode, and tool calls explain how to start the engine.

Cancel, a declined prompt, a missing `osascript`, or no openable `/dev/tty` does not start the engine. The degraded connection says the start was cancelled, or that there was no way to ask.

After a start, and when the machine is already running or starting but `info` still fails, the launcher waits until `docker info` or `podman info` succeeds. The wait stops after `AGENT_TOOLS_ENGINE_START_TIMEOUT` seconds (default 120). If `machine start` or `desktop start` exits non-zero, its stderr is logged and the launcher still waits for `info` before it gives up. That covers a second launcher that already started the machine.

Ready means `info` succeeded and the image exists (`podman image exists`, or `docker image inspect`). Only a ready engine runs the container. A missing image stays on the degraded connection and names `agent-tools-browser --build`.

### Degraded mode

When the engine or the image is not usable, and `python3` is on `PATH`, the launcher keeps stdout open and speaks MCP itself. `initialize` and `tools/list` succeed. `tools/call` tries to bring the engine up again. If it is still not ready, the call returns an error with the reason, a concrete fix, and the log path. If the engine becomes ready, that same call starts the container and the rest of the session is proxied to it. Without `python3`, the launcher logs the reason and exits.

### Log

Every launcher decision is appended, with an ISO timestamp and a pid, to a log file. On macOS that file is `~/Library/Logs/agent-tools-browser.log`. Elsewhere it is `${XDG_STATE_HOME:-$HOME/.local/state}/agent-tools/browser.log`. `AGENT_TOOLS_LOG_FILE` overrides the path. When the browser tools fail, `tail ~/Library/Logs/agent-tools-browser.log`.

Podman mounts the profile volume with `:U` and uses the host alias `host.containers.internal`. Docker omits `:U`, uses `host.docker.internal`, and on Linux adds `--add-host=host.docker.internal:host-gateway`.

### Build

`runtimes/browser/Containerfile` builds on linux/arm64 and linux/amd64. The image contains Xvfb, x11vnc, websockify, noVNC, uv, the runtime, and Playwright Chromium with its OS packages. It sets `AGENT_TOOLS_BROWSER_CHANNEL` to `chromium`. The entrypoint is the MCP stdio server. The process user is `agent` (uid 1000). The profile directory is the volume path `/var/lib/agent-tools/profile`. The image contains no webhook URL and no other secret.

From the repo root, `--build` builds that image with the chosen engine and exits. It does not start the server:

```
runtimes/browser/bin/agent-tools-browser --build
```

With no arguments, the launcher starts the server.

### Environment

The launcher reads these names. Defaults are in parentheses. None of them is a secret.

- `AGENT_TOOLS_CONTAINER_ENGINE` (unset: the choice above)
- `AGENT_TOOLS_IMAGE` (`agent-tools-browser`)
- `AGENT_TOOLS_PROFILE_VOLUME` (`agent-tools-browser-profile`)
- `AGENT_TOOLS_HANDOFF_PORT` (unset, empty, `0`, or `auto`: a free host port). An explicit number is the published host port. The container still listens on `8765`.
- `AGENT_TOOLS_NOVNC_PORT` (unset, empty, `0`, or `auto`: a free host port). An explicit number is the published host port. The container still listens on `8766`.
- `AGENT_TOOLS_NOTIFY_PORT` (`8767`)
- `AGENT_TOOLS_NOTIFY_WEBHOOK` (unset: `http://` plus the engine host alias, plus `AGENT_TOOLS_NOTIFY_PORT`)
- `AGENT_TOOLS_BIND_ADDRESS` (`0.0.0.0`)
- `AGENT_TOOLS_PUBLIC_HOST` (`127.0.0.1`)
- `AGENT_TOOLS_BROWSER_CHANNEL` (`chromium`)
- `AGENT_TOOLS_AUTO_START_ENGINE` (`always`: `always`, `ask`, or `never`)
- `AGENT_TOOLS_ENGINE_START_TIMEOUT` (`120`, seconds)
- `AGENT_TOOLS_LOG_FILE` (unset: the path in the Log section)

`AGENT_TOOLS_PUBLIC_HOST` stays `127.0.0.1` so the page and the noVNC frame load in the browser on the machine in front of the container. The launcher publishes the handoff page and noVNC on `127.0.0.1` and passes those host ports into the container as `AGENT_TOOLS_PUBLIC_HANDOFF_PORT` and `AGENT_TOOLS_PUBLIC_NOVNC_PORT`. The posted URL and the noVNC frame use those published ports. The process inside the container still binds `8765` and `8766`.

Set `AGENT_TOOLS_HANDOFF_PORT` or `AGENT_TOOLS_NOVNC_PORT` to pin a published port. Leave them unset to let the launcher pick a free port. An empty value, `0`, and `auto` also pick a free port.

### Install the listener

`runtimes/browser/contrib/macos_notify.py` is a stdlib program. It binds `127.0.0.1`. The port comes from `AGENT_TOOLS_MACOS_NOTIFY_PORT`, or from `--port`. The default is `8767`. A POST whose JSON has `reason`, `url`, and `expires_at` runs `osascript` to show `reason` (title `Browser handoff`) and returns 204 before it opens a browser. One handoff opens one browser. A second `open` of that same app brings its windows forward. System Events is not part of the choice, so a verify timeout or a missing Automation grant does not open another browser.

The browser is the first match of `AGENT_TOOLS_HANDOFF_BROWSER` when that is set (a bundle id or an app name), otherwise the frontmost app from `lsappinfo front` (an ASN) resolved with `lsappinfo info <asn>` when the display name or bundle id is Google Chrome, Safari, Arc, Firefox, Microsoft Edge, or Brave Browser, otherwise `AGENT_TOOLS_NOTIFY_BROWSER` or the default http handler in `~/Library/Preferences/com.apple.LaunchServices/com.apple.launchservices.secure.plist` or `com.apple.safari`. A bare `lsappinfo info` is not used. A bundle is opened with `open -b <bundle> <url>` and then `open -b <bundle>`. An app name is opened with `open -a <App> <url>` and then `open -a <App>`. If that URL `open` returns non-zero, the listener tries the next candidate once and logs `open failed app=<name> exit=<code>`. A successful `open` ends the handoff. The POST is still 204.

Before any open, the listener checks whether the screen is locked. It reads `CGSSessionScreenIsLocked` from `ioreg -n Root -d1 -a`. When that probe does not say, it treats `lsappinfo front` containing `loginwindow` as locked. A lock logs `screen locked; waiting for unlock` and polls every 2 seconds until the screen unlocks or `expires_at` passes. No browser is opened while the screen stays locked. Giving up logs `screen locked; gave up`. The notification and the 204 still happen before that wait.

Each request and each command's exit code and stderr are written to stderr, which the LaunchAgent stores in `/tmp/agent-tools-browser-notify.log`. `AGENT_TOOLS_NOTIFY_DIALOG=1` shows an Open dialog only when an activate `open` fails. The dialog is off unless that variable is set. The dialog is best-effort and does not change the 204.

The launchd template is `runtimes/browser/contrib/com.agent-tools.browser-notify.plist`. Copy it and replace the `__REPO_ROOT__` path with the absolute path of this repo:

```
cp runtimes/browser/contrib/com.agent-tools.browser-notify.plist ~/Library/LaunchAgents/
launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/com.agent-tools.browser-notify.plist
```

`launchctl bootout gui/$(id -u) ~/Library/LaunchAgents/com.agent-tools.browser-notify.plist` stops it. The plist sets `AGENT_TOOLS_MACOS_NOTIFY_PORT` to `8767`, which is `AGENT_TOOLS_NOTIFY_PORT` on the launcher.

### Register with Grok Build

Replace `__REPO_ROOT__` with the absolute path of this repo. In `~/.grok/config.toml`:

```toml
[mcp_servers.browser]
command = "__REPO_ROOT__/runtimes/browser/bin/agent-tools-browser"
startup_timeout_sec = 120
```

`startup_timeout_sec` gives Xvfb and Chromium time to come up on a cold start. The same path works with `grok mcp add browser -- __REPO_ROOT__/runtimes/browser/bin/agent-tools-browser`. Put no secret values in this file. Set `AGENT_TOOLS_CONTAINER_ENGINE` in the server environment when the automatic choice is wrong. The example leaves the handoff ports unset. Set `AGENT_TOOLS_HANDOFF_PORT` or `AGENT_TOOLS_NOVNC_PORT` only when you want to pin a published port. An empty value, `0`, and `auto` also pick a free port.

### Register with Claude Code

User scope makes the browser available in every project on the Mac. Replace `__REPO_ROOT__` with the absolute path of this repo:

```
claude mcp add --scope user browser -- __REPO_ROOT__/runtimes/browser/bin/agent-tools-browser
```

The same entry in `~/.claude.json`:

```json
{
  "mcpServers": {
    "browser": {
      "type": "stdio",
      "command": "__REPO_ROOT__/runtimes/browser/bin/agent-tools-browser"
    }
  }
}
```

If the handshake times out, set `MCP_TIMEOUT` (milliseconds) in the environment of the Claude Code process.

### Register with OMP

The user file is `~/.omp/agent/mcp.json`. A project file `.omp/mcp.json` uses the same shape. The server name is `agent_browser`, so the tools are `mcp__agent_browser_*`. Replace `__REPO_ROOT__` with the absolute path of this repo. `timeout` is milliseconds. `0` disables the client-side MCP timeout so handoff can block. `PATH` must include `podman`. Do not set `AGENT_TOOLS_HANDOFF_PORT` or `AGENT_TOOLS_NOVNC_PORT`. `AGENT_TOOLS_NOTIFY_PORT` is optional and defaults to `8767`.

```json
{
  "mcpServers": {
    "agent_browser": {
      "type": "stdio",
      "command": "__REPO_ROOT__/runtimes/browser/bin/agent-tools-browser",
      "env": {
        "PATH": "/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin",
        "AGENT_TOOLS_CONTAINER_ENGINE": "podman"
      },
      "timeout": 0
    }
  }
}
```

The example leaves the handoff ports unset. Set `AGENT_TOOLS_HANDOFF_PORT` or `AGENT_TOOLS_NOVNC_PORT` only when you want to pin a published port. An empty value, `0`, and `auto` also pick a free port. The container still listens on `8765` and `8766`. Paste `docs/agent-instructions/browser.md` into `~/.omp/agent/AGENTS.md`. Replace an existing `## Browser tools` section, or append the snippet. The same section goes in `~/.grok/AGENTS.md`. The rule text is `skills/browser-auth-handoff/SKILL.md`.

### Smoke test

On a machine with podman or docker:

```
uv run --project runtimes/browser python runtimes/browser/contrib/smoke_container.py --engine podman
```

`--engine docker` selects Docker. Omit `--engine` to use the launcher's automatic choice. The script runs `runtimes/browser/bin/agent-tools-browser --build`, then starts `runtimes/browser/bin/agent-tools-browser` with no arguments. It checks MCP initialize and tools/list for `navigate`, `read`, `screenshot`, `handoff`, `click`, `type`, `scroll`, `select`, `wait_for`, and `upload`, calls `navigate` on a page served from the host, and uploads `hello.txt` from `AGENT_TOOLS_UPLOAD_DIR`. It exits 2 when the requested engine is not on PATH, or when neither engine is available. It removes only the container and the profile volume it started.

## Uploading files

`upload` puts a file into an `<input type="file">` on the current page. The launcher bind-mounts one host directory read-only at `/uploads` in the container. The browser runs as uid 1000 in the container. On Linux Docker the host file and each folder above it up to the mounted folder must be readable by others (`chmod o+r` on the file, `chmod o+x` on each folder); Podman on macOS does not need this (measured).

- `AGENT_TOOLS_UPLOAD_DIR`, when set, is that host directory. When it is unset, the directory is the launcher's physical working directory (`pwd -P`). Harnesses start the stdio server in the session directory, so a relative path such as `report.pdf` is a file in that directory.
- The mount is `-v "<dir>:/uploads:ro"` on Docker and on Podman. The launcher does not chown the host files.
- The launcher skips the mount when that directory is `/`, when it is `$HOME` and `AGENT_TOOLS_UPLOAD_DIR` is unset, or when the directory does not exist. It writes one log line, `upload mount skipped:`, and the reason. `inline` still works in that case.
- The container receives `AGENT_TOOLS_UPLOAD_ROOT=/uploads` and `AGENT_TOOLS_UPLOAD_HOST_ROOTS` set to the physical directory. When the logical path is another name for that same directory, that alias is included after a colon.
- `AGENT_TOOLS_UPLOAD_MAX_BYTES` caps the total size of `files` and `inline`. The default is 52428800 (50 MB). Inline content has a separate 5 MB cap. More than 20 files is rejected.
- `inline` is a list of `{name, content_base64}` for a small file that is outside the mounted folder. The server writes those bytes to a temporary directory inside the container and deletes them after the input is set. It logs names and sizes only.
- A hidden file input is filled directly. A button or label that opens a file chooser is clicked. Omit `target` when the page has one file input. `upload` does not click Submit. Call `click` after it.

## Profile lock and auth store

Logins are stored in `{AGENT_TOOLS_BROWSER_PROFILE}/agent-tools-auth.json`. In the container that path is `/var/lib/agent-tools/profile/agent-tools-auth.json`, on the profile volume the launcher already mounts. The file is a Playwright storage state: cookies (including session cookies with no expiry), per-origin localStorage, and IndexedDB when this Playwright build returns it from `storage_state(indexed_db=True)`.

Each write is a merge. The server holds an exclusive fcntl lock on `agent-tools-auth.lock` in that directory, writes a temp file, and renames it into place. Cookies are keyed by name, domain, and path. Values from the session that is saving win. A cookie that session loaded or saved earlier, and no longer has, is removed, which is how logout sticks. Cookies that belong to another session stay. Expired cookies are dropped. localStorage follows the same rule per origin and key. An origin missing from the current snapshot was not visited, so its stored entries stay. When the snapshot includes IndexedDB for an origin, that copy replaces the stored one.

The server saves after each tool call, at most once every 2 seconds, without dropping the last change. It also saves immediately when a handoff ends, every 15 seconds while the browser is up, and on shutdown before Chrome is closed. The next session restores those cookies, including session cookies, and restores localStorage once per tab.

Only one Chromium uses the profile directory. The server takes a non-blocking fcntl lock on `.agent-tools-primary.lock`. The holder is the primary. It removes a stale `SingletonLock`, `SingletonCookie`, and `SingletonSocket`, then launches on the profile directory. A session that does not get the lock is the secondary. It uses a private temp directory, not the volume, and its own X authority files. It still loads and saves the shared auth store at `{profile}/agent-tools-auth.json`, so a login the primary already saved is present when the secondary starts, and a login the secondary saves is still there for the next primary. The log line is `browser profile role primary` or `browser profile role secondary`. Shutting down a secondary does not signal the primary's Chrome.

SIGTERM, SIGINT, and SIGHUP run that same shutdown: save, close the browser context (5 seconds), stop Playwright, stop Xvfb, then reap leftover processes. The launcher closes the container stdin, waits up to about 4 seconds for that exit, then stops the container with `stop -t 10` and removes it.

## Tests

```
uv run --project runtimes/browser --with pytest pytest runtimes/browser/tests -q
```

The behavior tests use a local HTTP server and a local webhook. They do not use the internet. They run once with the default system Chrome channel and once with `AGENT_TOOLS_BROWSER_CHANNEL=chromium`. Install bundled Chromium before that second run. A separate test sets fixed bind ports and different public ports, binds `0.0.0.0`, and checks that the posted URL uses `AGENT_TOOLS_PUBLIC_HOST` and `AGENT_TOOLS_PUBLIC_HANDOFF_PORT`. The page is fetched on the bind port. `data-novnc-port` stays the bound noVNC port, and the frame source uses the public noVNC port.

The macOS listener test stubs `osascript` and `open`. It does not need macOS.

GitHub-hosted `ubuntu-latest` does not have the display stack, so the catalog job stays on the checker. A separate `ubuntu-latest` job builds the image with Docker and runs `smoke_container.py --engine docker`.
