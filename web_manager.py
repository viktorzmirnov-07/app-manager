"""Phone-friendly manager, exposed only on localhost and this PC's Tailscale IP."""
import asyncio
import json
import logging
import secrets
import os
import socket
import ipaddress
import subprocess
import sys
import webbrowser
import html
from urllib.parse import urlencode, urlsplit
from aiohttp import web
from yarl import URL
import manager
from auth_store import AuthStore, COOKIE, SESSION_SECONDS
from hub_proxy import proxy, proxy_context

from app_config import DATA, PORT, PROXIED, internal_key, load_apps
TOKEN = secrets.token_urlsafe(32)
APPS = load_apps()
states, operations = {}, {}
AUTH = None

def tailscale_ip():
    result = subprocess.run(['powershell.exe','-NoProfile','-Command',
        "Get-NetIPAddress -AddressFamily IPv4 | Where-Object { $_.InterfaceAlias -like '*Tailscale*' } | Select-Object -ExpandProperty IPAddress"],
        capture_output=True, text=True, creationflags=subprocess.CREATE_NO_WINDOW, timeout=10)
    return next((line.strip() for line in result.stdout.splitlines() if line.strip().startswith('100.')), None)

def lan_ips():
    """Use private physical-network addresses with a gateway, not virtual adapters."""
    result = subprocess.run(['powershell.exe','-NoProfile','-Command',
        "Get-NetIPConfiguration | Where-Object { $_.IPv4DefaultGateway } | ForEach-Object { $_.IPv4Address.IPAddress }"],
        capture_output=True,text=True,creationflags=subprocess.CREATE_NO_WINDOW,timeout=10,check=True)
    addresses=[]
    for value in result.stdout.splitlines():
        try:
            ip=ipaddress.ip_address(value.strip())
            if ip.version==4 and ip.is_private and not ip.is_loopback and not ip.is_link_local:
                addresses.append(str(ip))
        except ValueError:
            pass
    return addresses

def tailscale_names():
    """Accept only names belonging to this PC, never arbitrary tailnet hosts."""
    executable = os.path.join(os.environ.get('ProgramFiles', r'C:\Program Files'), 'Tailscale', 'tailscale.exe')
    try:
        result = subprocess.run([executable, 'status', '--json'], capture_output=True,
                                text=True, creationflags=subprocess.CREATE_NO_WINDOW, timeout=10, check=True)
        identity = json.loads(result.stdout)['Self']
        return {name.lower().rstrip('.') for name in
                [identity.get('DNSName', ''), identity.get('HostName', '')] if name}
    except Exception:
        logging.exception('Could not discover Tailscale names')
        return {socket.gethostname().lower()}

STANDALONE = frozenset({'gallery', 'screening'})
APP_ROOTS = tuple(prefix + name for prefix in ('/', '/modules/') for name in sorted(STANDALONE))
APP_PAGE_PREFIXES = tuple(root + '/' for root in APP_ROOTS)
APP_API_PREFIXES = ('/api/',) + tuple(root + '/api/' for root in APP_ROOTS)

@web.middleware
async def guard(request, handler):
    if request.host.lower() not in request.app['hosts']:
        raise web.HTTPForbidden(text='Unknown host')
    if request.method not in ('GET', 'HEAD'):
        origin = request.headers.get('Origin')
        if origin and urlsplit(origin).netloc != request.host:
            raise web.HTTPForbidden(text='Origin rejected')
        if request.path.startswith('/api/') and request.headers.get('X-Manager-Token') != TOKEN:
            raise web.HTTPForbidden(text='Reload the page before trying again')
        if request.path.startswith(('/modules/', '/screening/api/', '/gallery/')) and not origin:
            raise web.HTTPForbidden(text='Origin required')
    if request.path != '/login':
        authenticated = await asyncio.to_thread(AUTH.valid,request.cookies.get(COOKIE))
        if not authenticated:
            if request.path.startswith(APP_API_PREFIXES):
                return web.json_response({'error':'Sign in required'},status=401)
            if request.method in ('GET', 'HEAD') and (request.path in APP_ROOTS or request.path.startswith(APP_PAGE_PREFIXES)):
                return web.HTTPSeeOther('/login?' + urlencode({'next':request.rel_url.raw_path_qs}))
            return web.HTTPSeeOther('/login')
        if request.path not in ('/account/password','/logout') and await asyncio.to_thread(AUTH.must_change):
            if request.path.startswith(APP_API_PREFIXES):
                return web.json_response({'error':'Change the temporary password first'},status=403)
            return web.HTTPSeeOther('/account/password')
    response = await handler(request)
    if not request.path.startswith('/modules/bridge/'):
        response.headers['Cache-Control'] = 'no-store'
    response.headers['X-Frame-Options'] = 'SAMEORIGIN'
    response.headers['X-Content-Type-Options'] = 'nosniff'
    return response

def auth_page(change=False,error=''):
    template = (manager.ROOT/'login.html').read_text(encoding='utf-8')
    values = {'TITLE':'Choose your password' if change else 'Welcome back',
        'DESCRIPTION':'Set your own password to continue. At least 12 characters.' if change else 'Sign in to your private workspace.',
        # Posting to the current login URL keeps both its return query and legacy Gallery fragments.
        'ACTION':'/account/password' if change else '', 'TOKEN':TOKEN,
        'FIELDS':('<label for="password">Current password</label>' if change else '<label for="password">Password</label>')+
            '<input id="password" name="password" type="password" autocomplete="current-password" required maxlength="256" autofocus>'+
            ('<label for="new">New password</label><input id="new" name="new" type="password" autocomplete="new-password" minlength="12" maxlength="256" required>'+
             '<label for="confirm">Confirm new password</label><input id="confirm" name="confirm" type="password" autocomplete="new-password" minlength="12" maxlength="256" required>' if change else ''),
        'BUTTON':'Save password' if change else 'Sign in', 'ERROR':html.escape(error),
        'BACK':'<p class="note"><a href="/">Back to launcher</a></p>' if change else ''}
    for key,value in values.items(): template=template.replace('__'+key+'__',value)
    return web.Response(text=template,content_type='text/html')

def session_response(token,path='/'):
    response = web.HTTPSeeOther(path)
    response.set_cookie(COOKIE,token,max_age=SESSION_SECONDS,httponly=True,samesite='Strict',path='/')
    return response

async def login(request):
    target = request.query.get('next','')
    parsed_target = urlsplit(target)
    if (len(target) > 2048 or parsed_target.scheme or parsed_target.netloc or '\\' in target or
            not (parsed_target.path in APP_ROOTS or parsed_target.path.startswith(APP_PAGE_PREFIXES))):
        target = ''
    if request.method=='GET':
        if await asyncio.to_thread(AUTH.valid,request.cookies.get(COOKIE)):
            return web.HTTPSeeOther(target or '/')
        return auth_page()
    form = await request.post()
    if form.get('csrf')!=TOKEN: raise web.HTTPForbidden(text='Reload the login page.')
    address = request.remote or 'unknown'
    if await asyncio.to_thread(AUTH.blocked,address):
        response=auth_page(error='Too many attempts. Try again in 15 minutes.');response.set_status(429);return response
    if not await asyncio.to_thread(AUTH.verify,form.get('password','')):
        await asyncio.to_thread(AUTH.failure,address)
        response=auth_page(error='Incorrect password.');response.set_status(401);return response
    token = await asyncio.to_thread(AUTH.session,address)
    return session_response(token,'/account/password' if await asyncio.to_thread(AUTH.must_change) else target or '/')

async def change_password(request):
    if request.method=='GET': return auth_page(change=True)
    form = await request.post()
    if form.get('csrf')!=TOKEN: raise web.HTTPForbidden(text='Reload the page.')
    if form.get('new')!=form.get('confirm'):
        return auth_page(change=True,error='The new passwords do not match.')
    try:
        await asyncio.to_thread(AUTH.change,form.get('password',''),form.get('new',''))
    except ValueError as exc:
        return auth_page(change=True,error=str(exc))
    return session_response(await asyncio.to_thread(AUTH.session))

async def logout(request):
    form=await request.post()
    if form.get('csrf')!=TOKEN: raise web.HTTPForbidden()
    await asyncio.to_thread(AUTH.revoke,request.cookies.get(COOKIE))
    response=web.HTTPSeeOther('/login');response.del_cookie(COOKIE,path='/');return response

def hub_nav(active=''):
    links = ''.join(
        f'<a href="/{app_id}/" class="{"active" if app_id == active else ""}">{html.escape(label)}</a>'
        for app_id, label in [('gallery', 'Gallery'), ('bridge', 'Bridge'), ('screening', 'Screening Room')]
        if app_id in APPS)
    return '''<style>.hub-nav{overflow-x:auto;white-space:nowrap;height:44px;display:flex;align-items:center;gap:4px;padding:0 12px;background:#17181a;border-bottom:1px solid #34363b;font:12px system-ui;color:#ddd;box-sizing:border-box}.hub-nav a{color:#a5a9b2;text-decoration:none;padding:8px;border-radius:6px}.hub-nav a.active{background:#303238;color:#fff}.hub-nav .spacer{flex:1}.hub-nav form{margin:0}.hub-nav button{background:none;border:0;color:#a5a9b2;padding:8px;cursor:pointer;font:inherit}</style>'''+f'''<nav class="hub-nav" aria-label="Workspace"><a href="/" class="{'active' if not active else ''}">Apps</a>{links}<span class="spacer"></span><a href="/account/password" title="Change password" aria-label="Change password">⚙</a><form method="post" action="/logout"><input type="hidden" name="csrf" value="{TOKEN}"><button title="Sign out" aria-label="Sign out">↪</button></form></nav>'''

async def module_page(request):
    module=request.match_info['module']
    if module not in APPS or module != 'bridge': raise web.HTTPNotFound()
    if not manager.configured(APPS[module]):
        raise web.HTTPServiceUnavailable(text='Configure this application in your local launcher profile.')
    page='''<!doctype html><html><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>__NAME__ · Hub</title><style>html,body{margin:0;background:#17181a;color:#eee;height:100%;font:14px system-ui}iframe{display:block;width:100%;height:calc(100dvh - 44px);border:0}#loading{padding:24px;color:#a5a9b2}#loading button{background:#333;color:#eee;border:0;border-radius:6px;padding:10px;cursor:pointer}#loading a{color:#ddd}</style></head><body>__NAV__<div id="loading">Opening __NAME__…</div><iframe id="module" title="__NAME__" allow="fullscreen" allowfullscreen hidden></iframe><script>
const id='__MODULE__',token='__TOKEN__';
async function openModule(){try{let status=await (await fetch('/api/status')).json();let app=status.apps.find(a=>a.id===id);if(!app.running){document.getElementById('loading').textContent='Starting __NAME__…';let r=await fetch('/api/apps/'+id+'/start',{method:'POST',headers:{'X-Manager-Token':token}});if(!r.ok&&r.status!==409)throw Error(await r.text());for(let n=0;n<70;n++){await new Promise(r=>setTimeout(r,1000));status=await(await fetch('/api/status')).json();app=status.apps.find(a=>a.id===id);if(app.running)break;if(!app.operation&&app.message)throw Error(app.message)}if(!app.running)throw Error('Startup timed out.')}const frame=document.getElementById('module');frame.src='/modules/'+id+'/';frame.hidden=false;document.getElementById('loading').hidden=true;}catch(e){document.getElementById('loading').textContent=e.message+' — return to Apps to retry.'}}openModule();
</script></body></html>'''
    for key,value in {'NAME':APPS[module]['name'],'MODULE':module,'TOKEN':TOKEN,'NAV':hub_nav(module)}.items():page=page.replace('__'+key+'__',value)
    return web.Response(text=page,content_type='text/html')

async def start_standalone(request, app):
    module = app['id']
    async with request.app['page_launch'][module]:
        ready, detail = await asyncio.to_thread(manager.health, app)
        result = 'Already running'
        if not ready:
            result = await asyncio.to_thread(manager.launch, app)
            for attempt in range(13):
                ready, detail = await asyncio.to_thread(manager.health, app)
                if ready:
                    break
                if attempt < 12:
                    await asyncio.sleep(.25)
        states.setdefault(module, {}).update(running=ready, detail=detail)
        if not ready:
            raise RuntimeError(f"{app['name']} is still starting. Try again from Apps.")
        return result


async def app_page(request):
    module = request.match_info['module']
    if module not in APPS:
        raise web.HTTPNotFound()
    app = APPS[module]
    local = urlsplit('//' + request.host).hostname in ('localhost', '127.0.0.1', '::1')
    base = app.get('url' if local else 'tailnetUrl')
    if not base:
        raise web.HTTPServiceUnavailable(text=f"Configure the private Tailscale URL for {app['name']} in its launcher profile.")
    prefix = ('/modules/' if request.path.startswith('/modules/') else '/') + module
    path = request.rel_url.raw_path[len(prefix):].lstrip('/')
    if module == 'gallery' and path == 'index.html':
        path = ''
    target = base.rstrip('/') + '/' + path
    if request.rel_url.raw_query_string:
        target += '?' + request.rel_url.raw_query_string
    try:
        await start_standalone(request, app)
    except (OSError, ValueError, RuntimeError) as exc:
        logging.warning('Could not open %s: %s', module, exc)
        raise web.HTTPServiceUnavailable(text=f"{app['name']} could not open. Check its status in Apps.")
    # Browsers carry the original fragment when Location has none.
    return web.HTTPFound(URL(target, encoded=True))


def add_app_routes(app):
    app.router.add_get('/{module:bridge}/', module_page)
    for prefix in ('/', '/modules/'):
        route = prefix + '{module:gallery|screening}'
        app.router.add_get(route, app_page)
        app.router.add_get(route + '/{path:.*}', app_page)
    app.router.add_route('*', '/modules/{module:bridge}/{path:.*}', proxy)


async def index(request):
    page=(manager.ROOT / 'index.html').read_text(encoding='utf-8').replace('__TOKEN__', TOKEN)
    page=page.replace('<body>','<body style="padding:0">'+hub_nav()+'<div style="padding:20px 12px">').replace('</main>','</main></div>')
    return web.Response(text=page, content_type='text/html')

async def status(request):
    return web.json_response({'apps':[{'id':a['id'],'name':a['name'],'description':a['description'],
        'port':urlsplit(a.get('url','')).port, 'controllable':a.get('kind') != 'link' and manager.configured(a),
        'url':('/'+a['id']+'/' if a['id'] in PROXIED | STANDALONE else a.get('openUrl') or a.get('url')),
        'canStop':a['id'] not in STANDALONE,
        **states.get(a['id'], {'running':False,'detail':'Checking…'}),
        'operation':operations.get(a['id'])} for a in APPS.values()]})

async def operate(request):
    app_id, action = request.match_info['app'], request.match_info['action']
    if app_id not in APPS or action not in ('start','stop'):
        raise web.HTTPNotFound()
    if APPS[app_id].get('kind') == 'link' or not manager.configured(APPS[app_id]):
        raise web.HTTPConflict(text='No local process is configured for this app.')
    if action == 'stop' and app_id in STANDALONE:
        raise web.HTTPForbidden(text='This app manages its own lifetime.')
    if operations.get(app_id):
        raise web.HTTPConflict(text='An operation is already in progress')
    operations[app_id] = 'Starting…' if action == 'start' else 'Stopping…'
    async def work():
        try:
            if app_id in STANDALONE:
                result = await start_standalone(request, APPS[app_id])
            else:
                result = await asyncio.to_thread(manager.launch if action=='start' else manager.stop, APPS[app_id])
            states.setdefault(app_id,{})['message'] = result
        except Exception as exc:
            logging.exception('Operation failed')
            states.setdefault(app_id,{})['message'] = str(exc)
        finally:
            ready, detail = await asyncio.to_thread(manager.health, APPS[app_id])
            states.setdefault(app_id,{}).update(running=ready,detail=detail)
            operations.pop(app_id,None)
    task = asyncio.create_task(work())
    request.app['tasks'].add(task)
    task.add_done_callback(request.app['tasks'].discard)
    return web.json_response({'accepted':True}, status=202)

async def poll(app):
    while True:
        async def update(a):
            ready, detail = await asyncio.to_thread(manager.health,a)
            states.setdefault(a['id'],{}).update(running=ready,detail=detail)
        await asyncio.gather(*(update(a) for a in APPS.values()))
        await asyncio.sleep(3)

async def lifetime(app):
    task = asyncio.create_task(poll(app))
    yield
    task.cancel()
    await asyncio.gather(task,return_exceptions=True)
    await asyncio.gather(*app['tasks'],return_exceptions=True)

def main():
    global AUTH
    (DATA/'logs').mkdir(parents=True, exist_ok=True)
    logging.basicConfig(filename=DATA/'logs/web-manager.log',level=logging.INFO)
    key = internal_key()
    AUTH = AuthStore(DATA/'auth.sqlite')
    password = AUTH.initialize()
    if password and sys.stdout is not None and sys.stdout.isatty():
        print('Temporary sign-in password (change after login):', password)
    ip = tailscale_ip() if '--tailscale' in sys.argv else None
    hosts = ['127.0.0.1'] + ([ip] if ip else [])
    network_file = DATA/'network.json'
    network = json.loads(network_file.read_text()) if network_file.exists() else {}
    lan = lan_ips() if network.get('lan',False) else []
    hosts = list(dict.fromkeys(hosts+lan))
    app = web.Application(middlewares=[guard])
    app['hosts'] = {f'{host}:{PORT}' for host in hosts} | {f'localhost:{PORT}'}
    if ip:
        app['hosts'].update(f'{name}:{PORT}' for name in tailscale_names())
    if lan:
        app['hosts'].add(f'{socket.gethostname().lower()}:{PORT}')
    app['internal_key'] = key
    app['tasks'] = set()
    app['page_launch'] = {name: asyncio.Lock() for name in STANDALONE}
    app.router.add_route('*','/login',login)
    app.router.add_route('*','/account/password',change_password)
    app.router.add_post('/logout',logout)
    app.router.add_get('/',index)
    app.router.add_get('/api/status',status)
    app.router.add_post('/api/apps/{app}/{action}',operate)
    add_app_routes(app)
    app.cleanup_ctx.append(lifetime)
    app.cleanup_ctx.append(proxy_context)
    if '--open' in sys.argv:
        webbrowser.open(f'http://127.0.0.1:{PORT}/')
    try:
        web.run_app(app,host=hosts,port=PORT,print=None,access_log=None)
    except OSError as exc:
        if getattr(exc,'winerror',None) != 10048 and exc.errno != 10048:
            raise

if __name__ == '__main__': main()
