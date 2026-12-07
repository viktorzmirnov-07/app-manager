# App Manager

App Manager is a Windows launcher with a tray interface and a sign-in-protected web hub. Home Gallery and Screening Room open at their own addresses. Bridge uses the hub’s authenticated proxy. Each application is installed separately.

## Run locally

Use Python 3.12 with Tk support. In PowerShell from this checkout:

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe auth_store.py
.\.venv\Scripts\python.exe web_manager.py --open
```

The setup command displays a random temporary password once. Open the launcher at `http://127.0.0.1:8092/`, sign in and choose a new password. Run `auth_store.py --reset` from the same environment to reset the password and invalidate existing sessions. For the Windows tray interface use `.\.venv\Scripts\pythonw.exe manager.py`. The tray can open Gallery and Screening Room directly even when the web hub is stopped.

## ComfyUI and Ollama

The [upstream versions](upstreams.json) record the installed ComfyUI revision, seven third-party custom node revisions, and the Ollama desktop version. To reproduce this setup, check out ComfyUI at its recorded commit and install its dependencies in its own virtual environment. For each plugin you use, check out the listed repository at its commit under `custom_nodes/<name>`. Install the matching Ollama Windows release separately.

The stock `comfy` profile starts `main.py --listen 127.0.0.1` on port 8188. The `ollama` profile starts the desktop app and checks its local API on port 11434. Use the ignored `apps.local.json` for machine-specific launch settings, such as ComfyUI's `--output-directory` and `--extra-model-paths-config` arguments or Ollama's `env.OLLAMA_MODELS` directory. You can keep a private list of model requirements in `upstreams.local.md` for manual setup.

## Configure installed apps

`apps.json` contains six external application profiles. An unavailable installation displays **Setup needed**. Copy `apps.local.example.json` to `apps.local.json` and edit entries by ID. Restart the launcher to apply changes. Set `APP_MANAGER_APPS` to read the overrides from a different file. The sample disables Telegram until its installation is configured.

Each profile can override the working directory (`cwd`), command argument array, exact process matcher (`match` or `matchNames`), required startup file (`requires`), URL, and health endpoint. `helpers` lists additional processes the launcher owns, by exact script path. For an existing Windows scheduled task set `scheduledTask` to its name. Set `env` for child process environment variables. An entry with `enabled: false` is hidden. A link-only profile has a unique ID, name, description, `kind: "link"` and an HTTP(S) URL.

| Placeholder | Resolves to |
| --- | --- |
| `{appsRoot}` | `APP_MANAGER_APPS_ROOT`, or the parent directory of the checkout |
| `{cwd}` | The profile’s resolved working directory |
| `{root}` | This App Manager checkout |
| `{localAppData}` | The Windows user's local application data directory |

Home Gallery opens at `http://127.0.0.1:8091/` and Screening Room opens at `http://127.0.0.1:8095/screening/`. Both publish a local `/health` endpoint. Gallery manages its own password and Screening Room opens directly. Existing hub bookmarks start the application if needed and redirect to its page, retaining filters and browser fragments. The launcher offers Start and Open for these two apps.

Build Gallery from its checkout with `.\scripts\Build.ps1 -OutputDirectory publish`. Its launcher profile uses the sibling `home-gallery/publish` directory. To use an existing library, keep its `Gallery:Root` and `Gallery:State` values in the app’s configuration. To launch either app using its own existing Windows task, set `scheduledTask` in its local profile.

For remote launching, first configure a private Tailscale endpoint for each application. Set each profile’s `tailnetUrl` in `apps.local.json` to its full private base URL, including the assigned port and the trailing `/screening/` for Screening Room. A local browser uses `url`. A remote browser uses the configured `tailnetUrl` even when it opens the launcher using another hostname.

For example, set `APP_MANAGER_APPS_ROOT` to the applications folder if their installations live outside this checkout's parent. Python-based profiles default to each app's own virtual environment. Override its command to use an existing interpreter. Screening Room defaults to the sibling `screening-room/publish` folder. If you publish elsewhere, set its `cwd` to the directory containing `ScreeningRoom.dll`. Keep an existing installation's own library/data path when changing where its executable is launched. For an Ollama desktop installation in a custom location, override its `cwd`. Telegram Bridge defaults to the sibling `telegram-bridge` checkout and uses that checkout's virtual environment and `bot.py`. For a direct launch, set per-instance environment variables such as `TELEGRAM_BRIDGE_DATA_DIR` under its `env`. For an instance managed by Windows Task Scheduler, set `scheduledTask` to the task name selected during Telegram Bridge installation. The launcher verifies the task targets that checkout before starting or stopping it. A scheduled instance uses the environment configured for the Windows task. Set `url` locally to open the correct bot in Telegram.

## Runtime files and shared authentication

The hub stores its login database, shared module key and logs in `%LOCALAPPDATA%\AppManager`; override with `APP_MANAGER_DATA_DIR`. Set `APP_MANAGER_KEY_FILE` to reuse an existing internal key or to share it with services expecting a different location. A path supplied via this override must exist. A new installation generates its own random key when initialized.

Bridge uses the hub’s shared key for its configured loopback proxy and health endpoint. Keep runtime files under a directory accessible only to your Windows account and system services. Use a private backup for runtime files and local configuration.

## Private network access

The web hub binds to loopback by default. `APP_MANAGER_PORT` overrides its port. With Tailscale connected, `web_manager.py --tailscale` also binds to the machine’s Tailscale address. `Enable-Phone.ps1` configures the Windows login and desktop shortcuts for that mode using this checkout's virtual environment.

To opt into LAN access, create `network.json` containing `{"lan": true}` in the runtime directory. `Enable-OpenVPN-Firewall.ps1` can configure a Windows firewall rule for an already-running hub and requires an elevated shell. Run those setup scripts only on a machine where you intend to enable that access.

## Tests

```powershell
.\.venv\Scripts\python.exe -m unittest discover -v
```

Tests use generated keys, temporary databases, and local dummy processes. No installed applications or online accounts are required.
