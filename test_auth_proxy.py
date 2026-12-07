import asyncio
from pathlib import Path
import tempfile
import secrets
import unittest
from unittest.mock import patch
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from auth_store import AuthStore
import hub_proxy
import web_manager as wm

class AuthTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.store=AuthStore(Path(self.temp.name)/'auth.sqlite')
        self.password=self.store.initialize()
    def tearDown(self):self.temp.cleanup()
    def test_first_login_and_password_change_revoke_sessions(self):
        self.assertTrue(self.store.must_change())
        token=self.store.session()
        self.assertTrue(self.store.valid(token))
        self.store.change(self.password,'new-secure-password-123')
        self.assertFalse(self.store.must_change())
        self.assertFalse(self.store.valid(token))
        self.assertFalse(self.store.verify(self.password))
        self.assertTrue(self.store.verify('new-secure-password-123'))
        self.assertNotIn(self.password.encode(),self.store.path.read_bytes())
    def test_rate_limit(self):
        for _ in range(8):self.store.failure('client')
        self.assertTrue(self.store.blocked('client'))
        self.assertFalse(self.store.blocked('other'))

class ProxyTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.received=[]
        self.raw_paths=[]
        upstream=web.Application()
        async def resource(request):
            self.received.append((request.path,dict(request.headers),await request.read()))
            self.raw_paths.append(request.rel_url.raw_path_qs)
            if request.path in ('/clip', '/media/clip'):
                return web.Response(status=206,body=b'abcdef',headers={'Content-Range':'bytes 0-5/12','Accept-Ranges':'bytes'},content_type='video/mp4')
            if request.path in ('/app.js', '/assets/app.js'):
                return web.Response(text="fetch('/api/status'); const img=`/media/${id}`;",content_type='application/javascript')
            if request.path=='/api/prompt':
                return web.json_response({'prompt':'/api/test is user text'})
            return web.Response(body=await request.read())
        upstream.router.add_route('*','/{path:.*}',resource)
        self.upstream=TestServer(upstream);await self.upstream.start_server()
        self.mapping=patch.dict(hub_proxy.MODULES,{'bridge':str(self.upstream.make_url('')).rstrip('/')})
        self.mapping.start()
        self.temp=tempfile.TemporaryDirectory()
        store=AuthStore(Path(self.temp.name)/'auth.sqlite');password=store.initialize();store.change(password,'secure-proxy-test-123')
        self.store_patch=patch.object(wm,'AUTH',store);self.store_patch.start()
        self.headers={'Host':'manager.test','Cookie':wm.COOKIE+'='+store.session()}
        app=web.Application(middlewares=[wm.guard]);app['hosts']={'manager.test', '127.0.0.1:8092', 'localhost:8092'}
        app['internal_key'] = secrets.token_hex(32)
        app['page_launch'] = {name: asyncio.Lock() for name in wm.STANDALONE}
        app.router.add_get('/login', wm.login)
        wm.add_app_routes(app)
        app.cleanup_ctx.append(hub_proxy.proxy_context)
        self.client=TestClient(TestServer(app));await self.client.start_server()
    async def asyncTearDown(self):
        await self.client.close();await self.upstream.close();self.mapping.stop();self.store_patch.stop();self.temp.cleanup()
    async def test_module_requires_login(self):
        res=await self.client.get('/modules/bridge/clip',headers={'Host':'manager.test'},allow_redirects=False)
        self.assertEqual(res.status,303)
        self.assertEqual(len(self.received),0)
    async def test_range_streaming_and_credentials_not_forwarded(self):
        res=await self.client.get('/modules/bridge/clip',headers={**self.headers,'Range':'bytes=0-5'})
        self.assertEqual(res.status,206)
        self.assertEqual(res.headers['Content-Range'],'bytes 0-5/12')
        self.assertEqual(await res.read(),b'abcdef')
        self.assertNotIn('Cookie',self.received[-1][1])
        self.assertEqual(self.received[-1][1]['Range'],'bytes=0-5')
    async def test_static_paths_rewritten_but_user_text_untouched(self):
        res=await self.client.get('/modules/bridge/app.js',headers=self.headers)
        self.assertIn("fetch('/modules/bridge/api/status')",await res.text())
        res=await self.client.get('/modules/bridge/api/prompt',headers=self.headers)
        self.assertEqual((await res.json())['prompt'],'/api/test is user text')
        rewritten=hub_proxy.rewrite_text('const r=/abc/g; fetch("/api/status"); <a href="/">','/modules/bridge','bridge')
        self.assertIn('const r=/abc/g;',rewritten)
        self.assertIn('href="/modules/bridge/"',rewritten)
    async def test_json_and_rewritten_scripts_are_compressed(self):
        for path in ('api/prompt','app.js'):
            res=await self.client.get('/modules/bridge/'+path,headers={**self.headers,'Accept-Encoding':'gzip'})
            self.assertEqual(res.headers.get('Content-Encoding'),'gzip')
            self.assertIn('Accept-Encoding',res.headers.get('Vary',''))
            self.assertTrue(await res.read())
    async def test_thumbnail_cache_is_private_and_immutable(self):
        res=await self.client.get('/modules/bridge/gallery-thumbnails/hash.jpg',headers=self.headers)
        self.assertEqual(res.status,200)
        self.assertIn('private',res.headers['Cache-Control'])
        self.assertIn('immutable',res.headers['Cache-Control'])

    async def test_module_upload_and_origin(self):
        res=await self.client.post('/modules/bridge/api/upload',headers={**self.headers,'Origin':'http://manager.test'},data=b'upload-data')
        self.assertEqual(res.status,200)
        self.assertEqual(self.received[-1][2],b'upload-data')
        self.assertEqual(self.received[-1][1]['Origin'],hub_proxy.MODULES['bridge'])

    async def test_local_and_remote_bookmarks_keep_their_paths_and_queries(self):
        gallery = {**wm.APPS['gallery'], 'tailnetUrl':'https://pc.home.ts.net:8443/'}
        screening = {**wm.APPS['screening'], 'tailnetUrl':'https://pc.home.ts.net:8444/screening/'}
        paths = [
            ('/modules/gallery/#/nsfw', 'gallery', ''),
            ('/modules/gallery/index.html?view=albums#/library', 'gallery', '?view=albums'),
            ('/gallery?view=albums', 'gallery', '?view=albums'),
            ('/gallery/comics/year%2Fchapter%231?page=3&tag=one&tag=two', 'gallery',
             'comics/year%2Fchapter%231?page=3&tag=one&tag=two'),
            ('/modules/gallery/settings/vision', 'gallery', 'settings/vision'),
            ('/screening/titles/123/?season=2', 'screening', 'titles/123/?season=2'),
            ('/modules/screening/titles/42', 'screening', 'titles/42'),
        ]
        with (patch.dict(wm.APPS, gallery=gallery, screening=screening),
              patch.object(wm.manager, 'health', return_value=(True, 'Ready'))):
            for host, field in [('127.0.0.1:8092', 'url'), ('manager.test', 'tailnetUrl')]:
                for path, module, suffix in paths:
                    with self.subTest(host=host, path=path):
                        response = await self.client.get(path, headers={**self.headers, 'Host':host}, allow_redirects=False)
                        self.assertEqual(response.status, 302)
                        self.assertEqual(response.headers['Location'], wm.APPS[module][field] + suffix)
                        self.assertNotIn('#', response.headers['Location'])
        self.assertEqual(self.received, [])

    async def test_remote_without_tailnet_url_does_not_start_an_unreachable_app(self):
        with patch.object(wm.manager,'launch') as launch:
            response = await self.client.get('/gallery/', headers=self.headers, allow_redirects=False)
        self.assertEqual(response.status, 503)
        launch.assert_not_called()

    async def test_login_returns_to_the_original_encoded_bookmark(self):
        path = '/gallery/comics/year%2Fchapter%231?page=3&tag=one&tag=two'
        response = await self.client.get(path, headers={'Host':'manager.test'}, allow_redirects=False)
        self.assertEqual(response.status, 303)
        form = await self.client.get(response.headers['Location'], headers={'Host':'manager.test'})
        self.assertIn('method="post" action=""', await form.text())
        response = await self.client.get(response.headers['Location'], headers=self.headers, allow_redirects=False)
        self.assertEqual(response.status, 303)
        self.assertEqual(response.headers['Location'], path)

    async def test_manager_never_forwards_writes_to_standalone_apps(self):
        for prefix in ('/gallery', '/screening', '/modules/gallery', '/modules/screening'):
            response = await self.client.get(prefix + '/api/prompt', headers={'Host':'manager.test'})
            self.assertEqual(response.status, 401)
            response = await self.client.put(prefix + '/api/upload',
                headers={**self.headers,'Origin':'http://manager.test'}, data=b'change', allow_redirects=False)
            self.assertEqual(response.status, 405)
        self.assertEqual(self.received, [])

if __name__=='__main__':unittest.main()
