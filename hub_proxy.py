"""Authenticated, streaming path proxy for the two launcher modules."""
import asyncio
import re
from app_config import PROXIED, load_apps
from aiohttp import ClientSession, ClientTimeout, web

MODULES = {name: app['proxyUrl'].rstrip('/') for name, app in load_apps().items() if name in PROXIED}
HOP = {'connection','keep-alive','proxy-authenticate','proxy-authorization',
       'te','trailer','transfer-encoding','upgrade','host','cookie','authorization',
       'x-manager-token','x-hub-internal-key','x-screening-hub-host','content-length','accept-encoding','origin','referer'}

def rewrite_text(text, prefix, module):
    # Only rewrite URL literals in HTML/JS/CSS. JSON and user prompt text stay intact.
    text = re.sub(r'''(["'`])/(?!/)(?=[a-zA-Z])''', lambda m:m[1]+prefix+'/',text)
    text = re.sub(r'url\(/(?!/)', 'url('+prefix+'/',text)
    text = re.sub(r'''((?:href|src|action)=["'])/(["'])''',lambda m:m[1]+prefix+'/'+m[2],text)
    if module=='bridge':
        text = text.replace('http://${location.hostname}:8188/view',prefix+'/_comfy/view')
    return text

async def proxy_context(app):
    app['proxy_client'] = ClientSession(timeout=ClientTimeout(total=None,sock_connect=10,sock_read=900),auto_decompress=False)
    yield
    await app['proxy_client'].close()

async def proxy(request, page_nav=''):
    module = request.match_info['module']
    if module not in MODULES:
        raise web.HTTPNotFound()
    path = request.match_info.get('path','')
    legacy_gallery = module == 'gallery' and request.path.startswith('/modules/gallery/')
    prefix = f'/{module}' if request.path.startswith(f'/{module}/') else f'/modules/{module}'
    if legacy_gallery and request.method in ('GET', 'HEAD'):
        # The browser carries the old fragment across this redirect.
        if path in ('', 'index.html'):
            raise web.HTTPTemporaryRedirect(request.rel_url.with_path('/gallery/', keep_query=True))
        if 'text/html' in request.headers.get('Accept', '') and not path.startswith(('api/', 'media/', 'assets/')):
            raise web.HTTPTemporaryRedirect(request.rel_url.raw_path_qs.removeprefix('/modules'))
    base = MODULES[module]
    if path.startswith('_comfy/'):
        if module!='bridge' or path!='_comfy/view' or request.method not in ('GET','HEAD'):
            raise web.HTTPNotFound()
        base,path = 'http://127.0.0.1:8188','view'
    if any(part in ('.','..') for part in path.split('/')) or '\\' in path:
        raise web.HTTPBadRequest()
    from yarl import URL
    if module == 'gallery':
        # Preserve encoded slashes inside comic and album paths, along with repeated query parameters.
        target = URL(base + request.rel_url.raw_path_qs[len(prefix):], encoded=True)
    else:
        target = URL(base+'/'+path).with_query(request.query)
    headers = {k:v for k,v in request.headers.items() if k.lower() not in HOP}
    headers['Accept-Encoding'] = 'identity'
    if base in MODULES.values():
        headers['X-Hub-Internal-Key'] = request.app['internal_key']
    if request.method not in ('GET','HEAD'):
        headers['Origin'] = base
    if module == 'screening':
        headers['X-Screening-Hub-Host'] = request.host.lower()
    try:
        async with request.app['proxy_client'].request(request.method,target,headers=headers,
            data=request.content.iter_chunked(65536) if request.can_read_body else None,
            allow_redirects=False) as upstream:
            response_headers = {k:v for k,v in upstream.headers.items() if k.lower() not in HOP|{
                'set-cookie','content-security-policy','x-frame-options','cache-control'}}
            cache_control = 'private, no-cache'
            if upstream.status in (200, 206, 304):
                if module == 'bridge' and path.startswith('gallery-thumbnails/') and upstream.status in (200, 304):
                    cache_control = 'private, max-age=31536000, immutable'
                elif module == 'screening' and path.startswith('media/'):
                    cache_control = upstream.headers.get('Cache-Control', cache_control)
            response_headers['Cache-Control'] = cache_control
            response_headers['X-Frame-Options'] = 'SAMEORIGIN'
            response_headers['X-Content-Type-Options'] = 'nosniff'
            if upstream.headers.get('Location','').startswith('/'):
                response_headers['Location'] = prefix+upstream.headers['Location']
            kind = upstream.headers.get('Content-Type','').split(';')[0]
            transform_legacy = (module == 'bridge' or (legacy_gallery and not path.startswith('assets/'))) and kind in (
                'text/html', 'text/css', 'text/javascript', 'application/javascript')
            compress_screening = module == 'screening' and kind in ('text/html', 'text/css', 'text/javascript', 'application/javascript')
            if upstream.status == 200 and (transform_legacy or compress_screening or (page_nav and kind == 'text/html')):
                text = (await upstream.read()).decode('utf-8')
                if transform_legacy:
                    text = rewrite_text(text, prefix, module)
                if page_nav and kind == 'text/html':
                    if module == 'gallery':
                        text = text.replace('<base href="/"', '<base href="/gallery/"', 1)
                    text = re.sub(r'<body\b[^>]*>', lambda match: match[0] + page_nav, text, count=1, flags=re.I)
                for header in ('ETag','Last-Modified','Content-Encoding'):
                    response_headers.pop(header,None)
                response = web.Response(body=text.encode(),status=upstream.status,headers=response_headers)
                response.headers['Vary'] = 'Accept-Encoding'
                response.enable_compression()
                return response
            # Preserve byte ranges and stream large videos; never buffer full media files.
            if 'Content-Length' in upstream.headers:
                response_headers['Content-Length'] = upstream.headers['Content-Length']
            response = web.StreamResponse(status=upstream.status,headers=response_headers)
            if upstream.status==200 and kind=='application/json' and request.method!='HEAD' and 'Range' not in request.headers:
                response.headers['Vary'] = 'Accept-Encoding'
                response.enable_compression()
            await response.prepare(request)
            if request.method!='HEAD':
                async for chunk in upstream.content.iter_chunked(65536):
                    await response.write(chunk)
            await response.write_eof()
            return response
    except (ConnectionError,OSError,asyncio.TimeoutError):
        return web.Response(status=503,text='This module is stopped or starting. Return to the launcher to start it.')
