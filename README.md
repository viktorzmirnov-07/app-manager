# App Manager

App Manager starts local Windows apps from a tray icon or a password-protected web dashboard. Check which apps are ready, open running apps, and start configured apps on demand.

![App Manager dashboard with Home Gallery, Bridge, ComfyUI, Ollama, Telegram Bot, and Screening Room, showing example Ready, Stopped, and Setup needed states](docs/screenshots/dashboard.png)

The dashboard shows example app profiles. The arrow-out-of-a-square icon opens an app. The play and stop buttons manage its process when supported.

| App | What opens |
| --- | --- |
| [Home Gallery](https://github.com/viktorzmirnov-07/home-gallery) | Photo and video library on its own local address |
| [Screening Room](https://github.com/viktorzmirnov-07/screening-room) | Movie and TV tracker on its own local address |
| Bridge | Generation workspace through the hub’s authenticated proxy |
| ComfyUI and Ollama | Local image and language model services |
| [Telegram Bridge](https://github.com/viktorzmirnov-07/telegram-bridge) | Telegram bot, with an optional link to open it in Telegram |

Install each app separately, then point App Manager at its launch command or Windows scheduled task.

## Run locally

Use Python 3.12 with Tk support. In PowerShell from this checkout:

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe auth_store.py
.\.venv\Scripts\python.exe web_manager.py --open
```

The setup command displays a random temporary password once. Open [App Manager on this PC](http://127.0.0.1:8092/), sign in, and choose a new password. Run `auth_store.py --reset` from the same environment to reset the password and invalidate existing sessions.

For the Windows tray interface, run `.\.venv\Scripts\pythonw.exe manager.py`. The tray can open Home Gallery and Screening Room when the web hub is stopped.

## Configure installed apps

The [included profiles](apps.json) cover six apps and services. Copy [the local example](apps.local.example.json) to `apps.local.json` and edit entries by ID. An unavailable installation displays **Setup needed**. Restart the launcher to apply changes. Set `APP_MANAGER_APPS` to read the overrides from a different file. The sample disables Telegram until its installation is configured.

Each profile can override the working directory (`cwd`), command argument array, exact process matcher (`match` or `matchNames`), required startup file (`requires`), URL, and health endpoint. `helpers` lists additional processes the launcher owns, by exact script path. For an existing Windows scheduled task set `scheduledTask` to its name. Set `env` for child process environment variables. An entry with `enabled: false` is hidden. A link-only profile has a unique ID, name, description, `kind: "link"` and an HTTP(S) URL.

| Placeholder | Resolves to |
| --- | --- |
| `{appsRoot}` | `APP_MANAGER_APPS_ROOT`, or the parent directory of the checkout |
| `{cwd}` | The profile’s resolved working directory |
| `{root}` | This App Manager checkout |
| `{localAppData}` | The Windows user's local application data directory |

Home Gallery opens at `http://127.0.0.1:8091/` and Screening Room opens at `http://127.0.0.1:8095/screening/`. Both publish a local `/health` endpoint. Gallery manages its own password and Screening Room opens directly. Existing hub bookmarks start the application if needed and redirect to its page, retaining filters and browser fragments. The launcher offers Start and Open for these two apps.

Build Gallery from its checkout with `.\scripts\Build.ps1 -OutputDirectory publish`. Its launcher profile uses the sibling `home-gallery/publish` directory. To use an existing library, keep its `Gallery:Root` and `Gallery:State` values in the app’s configuration. To launch either app using its own existing Windows task, set `scheduledTask` in its local profile.

Set `APP_MANAGER_APPS_ROOT` if your app installations live outside this checkout's parent directory. Python profiles default to each app's own virtual environment. Override a profile's command to use another interpreter.

- **Screening Room** defaults to `screening-room/publish`. For another publish location, set `cwd` to the directory containing `ScreeningRoom.dll`. Keep the existing library data path when moving the executable.
- **Telegram Bridge** defaults to the sibling `telegram-bridge` checkout, its virtual environment, and `bot.py`. For direct launches, set instance variables such as `TELEGRAM_BRIDGE_DATA_DIR` under `env`. For Task Scheduler, set `scheduledTask` to the task name selected during Telegram Bridge installation. App Manager checks that task targets the checkout before starting or stopping it. The scheduled instance uses the task's environment. Set `url` locally to open the correct bot.

## ComfyUI and Ollama

The [upstream versions](upstreams.json) record the ComfyUI revision, seven custom node revisions, and the Ollama desktop version. To reproduce the recorded setup, install ComfyUI in its own virtual environment, check out the plugins you use at the listed commits under `custom_nodes/<name>`, and install the matching Ollama Windows release.

The stock `comfy` profile starts `main.py --listen 127.0.0.1` on port 8188. The `ollama` profile starts the desktop app and checks its local API on port 11434. Override its `cwd` for a custom install location. Set ComfyUI arguments such as `--output-directory` and `--extra-model-paths-config`, or Ollama's `env.OLLAMA_MODELS`, in `apps.local.json`. Keep private model notes in `upstreams.local.md`.

## Runtime files and shared authentication

The hub stores its login database, shared module key and logs in `%LOCALAPPDATA%\AppManager`; override with `APP_MANAGER_DATA_DIR`. Set `APP_MANAGER_KEY_FILE` to reuse an existing internal key or to share it with services expecting a different location. A path supplied via this override must exist. A new installation generates its own random key when initialized.

Bridge uses the hub’s shared key for its configured loopback proxy and health endpoint. Keep runtime files under a directory accessible only to your Windows account and system services. Use a private backup for runtime files and local configuration.

## Private network access

The web hub binds to loopback by default. `APP_MANAGER_PORT` overrides its port. With Tailscale connected, `web_manager.py --tailscale` also binds to the machine’s Tailscale address. `Enable-Phone.ps1` configures the Windows login and desktop shortcuts for that mode using this checkout's virtual environment.

For remote launching, configure a private Tailscale endpoint for each independent app. Set its `tailnetUrl` in `apps.local.json` to the full private address, including the port and the trailing `/screening/` for Screening Room. Local browsers use `url`. Remote browsers use `tailnetUrl`, including when they open the launcher through another hostname.

To opt into LAN access, create `network.json` containing `{"lan": true}` in the runtime directory. `Enable-OpenVPN-Firewall.ps1` can configure a Windows firewall rule for an already-running hub and requires an elevated shell. Run those setup scripts only on a machine where you intend to enable that access.

## Tests

```powershell
.\.venv\Scripts\python.exe -m unittest discover -v
```

Tests use generated keys, temporary databases, and local dummy processes. No installed applications or online accounts are required.
