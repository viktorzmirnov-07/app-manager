"""Windows AI app launcher. All operations target configured, verified processes."""
import concurrent.futures
import ctypes
import json
import logging
import os
from pathlib import Path
import queue
import subprocess
import sys
import threading
import time
import urllib.request
import webbrowser

from app_config import DATA, OVERRIDES, PORT, PROXIED, ROOT, internal_key, load_apps
import psutil

def norm(value):
    return os.path.normcase(os.path.abspath(value))

def matches(app, info):
    if app.get('kind') == 'link':
        return False
    args = info.get('cmdline') or []
    cwd = info.get('cwd') or ''
    exe = info.get('exe') or ''
    if app.get('matchNames'):
        return Path(exe).name.lower() in app['matchNames'] and norm(Path(exe).parent) in {
            norm(app['cwd']), norm(Path(os.environ.get('LOCALAPPDATA', '')) / 'Programs/Ollama')}
    target = app.get('match', '')
    for arg in args:
        if norm(arg) == norm(target) and os.path.isabs(target):
            return True
        if arg.lower() == target.lower() and norm(cwd) == norm(app['cwd']):
            return True
        if target.lower().endswith('.exe') and Path(arg).name.lower() == target.lower():
            return norm(Path(exe).parent) == norm(app.get('matchDirectory') or app['cwd'])
    return False

def processes(app, include_helpers=True):
    found = []
    for proc in psutil.process_iter(['pid', 'cmdline', 'exe', 'cwd']):
        try:
            if matches(app, proc.info):
                found.append(proc)
            elif include_helpers and any(norm(arg) == norm(helper) for arg in (proc.info['cmdline'] or [])
                     for helper in app.get('helpers', [])):
                found.append(proc)
        except (psutil.Error, OSError):
            pass
    return found

def configured(app):
    required = app.get('requires')
    command = app.get('command', [])
    return (not required or Path(required).is_file()) and (
        bool(app.get('scheduledTask')) or not command or not Path(command[0]).is_absolute()
        or Path(command[0]).is_file())


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def health(app):
    if app.get('kind') == 'link':
        return True, 'Website'
    if not configured(app):
        return False, 'Setup needed'
    if app.get('processHealth'):
        running=bool(processes(app,include_helpers=False))
        return running,'Running' if running else 'Stopped'
    try:
        headers = {}
        if app['id'] in PROXIED:
            headers['X-Hub-Internal-Key'] = internal_key()
        opener = urllib.request.build_opener(NoRedirect()) if headers else urllib.request.build_opener()
        with opener.open(urllib.request.Request(app['health'],headers=headers), timeout=1.5) as response:
            data = response.read(65536)
        detail = 'Ready'
        if app['id'] == 'comfy':
            state = json.loads(data)
            running, pending = len(state.get('queue_running', [])), len(state.get('queue_pending', []))
            if running or pending:
                detail = f'{running} running · {pending} queued'
        elif app['id'] == 'ollama':
            count = len(json.loads(data).get('models', []))
            detail = f'{count} model(s) loaded' if count else 'No models loaded'
        elif app['id'] == 'gallery' and data.lstrip().startswith(b'{'):
            state = json.loads(data)
            active = [label for key, label in [('tag', 'Tagging'), ('videos', 'Video preparation'),
                       ('duplicates', 'Duplicate scan')] if state.get(key, {}).get('active')]
            detail = ' · '.join(active) or detail
        return True, detail
    except Exception:
        return False, 'Starting / not responding' if processes(app, include_helpers=False) else 'Stopped'

def scheduled_task(app, action):
    if action not in ('Start', 'Stop'):
        raise ValueError('Unsupported scheduled task operation.')
    env = dict(os.environ, APP_MANAGER_TASK_NAME=app['scheduledTask'])
    command = "$ErrorActionPreference='Stop'\n$task = @(Get-ScheduledTask -TaskName $env:APP_MANAGER_TASK_NAME -ErrorAction Stop)\n"
    command += "if ($task.Count -ne 1 -or $task[0].TaskName -ne $env:APP_MANAGER_TASK_NAME) { throw 'Task name is ambiguous.' }\n"
    if app['id'] == 'telegram':
        env['APP_MANAGER_TASK_EXE'] = os.path.abspath(app['command'][0])
        env['APP_MANAGER_TASK_SCRIPT'] = os.path.abspath(app['match'])
        command += """
$entry = $task[0].Actions
if ($entry.Count -ne 1 -or
    [IO.Path]::GetFullPath($entry[0].Execute) -ne $env:APP_MANAGER_TASK_EXE -or
    [IO.Path]::GetFullPath($entry[0].Arguments.Trim().Trim('"')) -ne $env:APP_MANAGER_TASK_SCRIPT) {
    throw 'The scheduled task belongs to a different Telegram Bridge instance.'
}
"""
    command += f"{action}-ScheduledTask -InputObject $task[0]"
    subprocess.run(['powershell.exe', '-NoProfile', '-NonInteractive', '-Command', command],
                   check=True, capture_output=True, env=env, creationflags=subprocess.CREATE_NO_WINDOW)


def launch(app):
    if app.get('kind') == 'link' or not configured(app):
        raise ValueError('Configure a local installation before starting this app.')
    if health(app)[0] or processes(app, include_helpers=False):
        return 'Already running'
    if app.get('scheduledTask'):
        scheduled_task(app,'Start')
    else:
        logs = DATA / 'logs'
        logs.mkdir(parents=True, exist_ok=True)
        with open(logs / (app['id'] + '.log'), 'ab') as log:
            child = subprocess.Popen(app['command'], cwd=app['cwd'], stdout=log, stderr=log, env={**os.environ, **app.get('env', {})},
                                     creationflags=subprocess.CREATE_NO_WINDOW)
            threading.Thread(target=child.wait, daemon=True).start()
    for _ in range(60):
        if health(app)[0]:
            return 'Started'
        time.sleep(1)
    raise RuntimeError(f"Startup timed out. See {DATA / 'logs'}.")

def stop(app):
    # Never use port ownership to select a process: Tailscale also listens on 8188.
    if app.get('scheduledTask'):
        # Stop the task intentionally so its restart-on-failure policy cannot relaunch the bot.
        scheduled_task(app,'Stop')
    roots = processes(app)
    if not roots:
        return 'Already stopped'
    targets = {}
    for root in roots:
        try:
            for child in root.children(recursive=True):
                targets[child.pid] = child
            targets[root.pid] = root
        except psutil.Error:
            pass
    # Stop launcher parents first so Ollama's desktop app cannot restart its server.
    for proc in roots:
        try:
            proc.terminate()
        except psutil.NoSuchProcess:
            pass
    for proc in targets.values():
        try:
            proc.terminate()
        except psutil.NoSuchProcess:
            pass
    _, alive = psutil.wait_procs(list(targets.values()), timeout=5)
    for proc in alive:
        try:
            proc.kill()
        except psutil.NoSuchProcess:
            pass
    return 'Stopped'

def main():
    import tkinter as tk
    from tkinter import ttk
    import pystray
    from PIL import Image, ImageDraw

    # A second launch opens the existing window via a local event.
    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    kernel.CreateMutexW.restype = ctypes.c_void_p
    mutex = kernel.CreateMutexW(None, False, 'Local\\BridgeAppManager')
    already_running = ctypes.get_last_error() == 183
    kernel.CreateEventW.restype = ctypes.c_void_p
    event = kernel.CreateEventW(None, False, False, 'Local\\BridgeAppManagerShow')
    kernel.SetEvent.argtypes = [ctypes.c_void_p]
    kernel.WaitForSingleObject.argtypes = [ctypes.c_void_p, ctypes.c_ulong]
    if already_running:
        kernel.SetEvent(event)
        return

    apps = list(load_apps().values())
    root = tk.Tk()
    root.title('App Manager')
    extra_height=max(0,len(apps)-4)*80
    root.geometry(f'720x{570+extra_height}')
    root.minsize(600, 520+extra_height)
    root.configure(bg='#161719')
    style = ttk.Style(root)
    style.theme_use('clam')
    style.configure('TButton', background='#33363d', foreground='#f1f1f2', borderwidth=0,
                    padding=(14, 9), font=('Segoe UI', 10))
    style.map('TButton', background=[('active', '#474b55')])
    style.configure('Start.TButton', background='#34534a')
    tk.Label(root, text='Your apps', font=('Segoe UI Semibold', 22), fg='#f5f5f5', bg='#161719').pack(anchor='w', padx=24, pady=(20, 2))
    tk.Label(root, text='Starts with Windows · Closing this window keeps the manager in the tray',
             font=('Segoe UI', 10), fg='#a5a8b0', bg='#161719').pack(anchor='w', padx=24, pady=(0, 16))
    events = queue.Queue()
    pool = concurrent.futures.ThreadPoolExecutor(max_workers=6)
    busy, controls, statuses = set(), {}, {}

    def show():
        root.deiconify()
        root.lift()
        root.focus_force()

    def action(app, operation):
        if app['id'] in busy:
            return
        busy.add(app['id'])
        statuses[app['id']].set({'start':'Starting…','stop':'Stopping…','open':'Opening…'}[operation])
        for button in controls[app['id']]:
            button.configure(state='disabled')
        def work():
            try:
                if operation == 'start':
                    message = launch(app)
                elif operation == 'stop':
                    message = stop(app)
                else:
                    if not health(app)[0]:
                        launch(app)
                    if app['id'] in PROXIED:
                        webbrowser.open(f"http://127.0.0.1:{PORT}/{app['id']}/")
                    elif app.get('url'):
                        webbrowser.open(app.get('openUrl') or app['url'])
                    elif app.get('openCommand'):
                        subprocess.Popen(app['openCommand'], cwd=app['cwd'], creationflags=subprocess.CREATE_NO_WINDOW)
                    message = 'Opened'
                events.put(('done', app['id'], message))
            except Exception as exc:
                logging.exception('App operation failed')
                events.put(('done', app['id'], str(exc)))
        pool.submit(work)

    for app in apps:
        card = tk.Frame(root, bg='#222428', padx=16, pady=12)
        card.pack(fill='x', padx=24, pady=5)
        left = tk.Frame(card, bg='#222428')
        left.pack(side='left', fill='x', expand=True)
        tk.Label(left, text=app['name'], font=('Segoe UI Semibold', 13), fg='#eeeef0', bg='#222428').pack(anchor='w')
        statuses[app['id']] = tk.StringVar(value='Checking…')
        tk.Label(left, textvariable=statuses[app['id']], font=('Segoe UI', 10), fg='#a9c4b8', bg='#222428').pack(anchor='w', pady=(4,0))
        controls[app['id']] = []
        actions = [] if app.get('kind') == 'link' else [('start', 'Start'), ('stop', 'Stop')]
        if app.get('url') or app.get('openCommand'):
            actions.append(('open', 'Open ↗'))
        for operation, label in actions:
            button = ttk.Button(card, text=label, width=7, style='Start.TButton' if operation == 'start' else 'TButton',
                                command=lambda a=app, op=operation: action(a, op))
            button.pack(side='left', padx=(7,0))
            controls[app['id']].append(button)

    message = tk.StringVar(value='Stop ends the app and its current tasks. Saved files are kept.')
    tk.Label(root, textvariable=message, wraplength=660, justify='left', fg='#a5a8b0', bg='#161719',
             font=('Segoe UI', 10)).pack(anchor='w', padx=24, pady=12)
    footer = tk.Frame(root, bg='#161719')
    footer.pack(fill='x', padx=24)
    ttk.Button(footer, text='App settings', command=lambda: os.startfile(OVERRIDES if OVERRIDES.exists() else ROOT / 'apps.local.example.json')).pack(side='left')
    ttk.Button(footer, text='Logs', command=lambda: os.startfile(DATA / 'logs')).pack(side='left', padx=8)

    image = Image.new('RGB', (64,64), '#222428')
    draw = ImageDraw.Draw(image)
    for x,y in [(12,12),(36,12),(12,36),(36,36)]:
        draw.rounded_rectangle((x,y,x+16,y+16), radius=4, fill='#9fc8b7')
    def quit_manager():
        icon.stop()
        root.destroy()
        pool.shutdown(wait=False, cancel_futures=True)
        os._exit(0)
    icon = pystray.Icon('AppManager', image, 'App Manager', menu=pystray.Menu(
        pystray.MenuItem('Open manager', lambda: events.put(('show',)), default=True),
        pystray.MenuItem('Exit manager (apps keep running)', lambda: events.put(('quit',)))))
    threading.Thread(target=icon.run, daemon=True).start()
    root.protocol('WM_DELETE_WINDOW', root.withdraw)
    ttk.Button(footer, text='Hide to tray', command=root.withdraw).pack(side='right')

    def poll():
        if kernel.WaitForSingleObject(event, 0) == 0:
            show()
        try:
            while True:
                item = events.get_nowait()
                if item[0] == 'show': show()
                elif item[0] == 'quit': quit_manager(); return
                elif item[0] == 'done':
                    busy.discard(item[1])
                    message.set(next(a['name'] for a in apps if a['id']==item[1]) + ': ' + item[2])
                    for button in controls[item[1]]: button.configure(state='normal')
                elif item[0] == 'status' and item[1] not in busy:
                    statuses[item[1]].set(('● ' if item[2][0] else '○ ') + item[2][1])
                    profile = next(a for a in apps if a['id'] == item[1])
                    if profile.get('kind') != 'link':
                        for button in controls[item[1]]:
                            disabled = not configured(profile) or (button['text'] == 'Start' and item[2][0])
                            button.configure(state='disabled' if disabled else 'normal')
        except queue.Empty:
            pass
        root.after(150, poll)
    def refresh():
        for app in apps:
            if app['id'] not in busy:
                pool.submit(lambda a=app: events.put(('status', a['id'], health(a))))
        root.after(4000, refresh)
    if '--background' in sys.argv:
        root.withdraw()
    refresh()
    poll()
    root.mainloop()

if __name__ == '__main__':
    (DATA / 'logs').mkdir(exist_ok=True, parents=True)
    logging.basicConfig(filename=DATA / 'logs/manager.log', level=logging.INFO)
    try:
        main()
    except Exception:
        logging.exception('Manager failed')
        raise
