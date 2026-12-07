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
            if request.path.startswith(('/settings/', '/comics/')):
                return web.Response(text='<html><head><base href="/" /><script src="./assets/app.js"></script></head>'
                    '<body style="margin:0"><div id="root"></div></body></html>', content_type='text/html')
            return web.Response(body=await request.read())
        upstream.router.add_route('*','/{path:.*}',resource)
        self.upstream=TestServer(upstream);await self.upstream.start_server()
        self.mapping=patch.dict(hub_proxy.MODULES,{'gallery':str(self.upstream.make_url('')).rstrip('/'),'bridge':str(self.upstream.make_url('')).rstrip('/')})
        self.mapping.start()
        self.temp=tempfile.TemporaryDirectory()
        store=AuthStore(Path(self.temp.name)/'auth.sqlite');password=store.initialize();store.change(password,'secure-proxy-test-123')
        self.store_patch=patch.object(wm,'AUTH',store);self.store_patch.start()
        self.headers={'Host':'manager.test','Cookie':wm.COOKIE+'='+store.session()}
        app=web.Application(middlewares=[wm.guard]);app['hosts']={'manager.test'}
        app['internal_key'] = secrets.token_hex(32)
        app['page_launch'] = {'gallery': asyncio.Lock()}
        app.router.add_get('/login', wm.login)
        app.router.add_get('/{module:gallery}', wm.app_root)
        app.router.add_route('*', '/{module:gallery}/{path:.*}', wm.app_page)
        app.router.add_route('*','/modules/{module}/{path:.*}',hub_proxy.proxy)
        app.cleanup_ctx.append(hub_proxy.proxy_context)
        self.client=TestClient(TestServer(app));await self.client.start_server()
    async def asyncTearDown(self):
        await self.client.close();await self.upstream.close();self.mapping.stop();self.store_patch.stop();self.temp.cleanup()
    async def test_module_requires_login(self):
        res=await self.client.get('/modules/gallery/clip',headers={'Host':'manager.test'},allow_redirects=False)
        self.assertEqual(res.status,303)
        self.assertEqual(len(self.received),0)
    async def test_range_streaming_and_credentials_not_forwarded(self):
        res=await self.client.get('/modules/gallery/clip',headers={**self.headers,'Range':'bytes=0-5'})
        self.assertEqual(res.status,206)
        self.assertEqual(res.headers['Content-Range'],'bytes 0-5/12')
        self.assertEqual(await res.read(),b'abcdef')
        self.assertNotIn('Cookie',self.received[-1][1])
        self.assertEqual(self.received[-1][1]['Range'],'bytes=0-5')
    async def test_static_paths_rewritten_but_user_text_untouched(self):
        res=await self.client.get('/modules/gallery/app.js',headers=self.headers)
        self.assertIn("fetch('/modules/gallery/api/status')",await res.text())
        res=await self.client.get('/modules/gallery/api/prompt',headers=self.headers)
        self.assertEqual((await res.json())['prompt'],'/api/test is user text')
        rewritten=hub_proxy.rewrite_text('const r=/abc/g; fetch("/api/status"); <a href="/">','/modules/gallery','gallery')
        self.assertIn('const r=/abc/g;',rewritten)
        self.assertIn('href="/modules/gallery/"',rewritten)
    async def test_json_and_rewritten_scripts_are_compressed(self):
        for path in ('api/prompt','app.js'):
            res=await self.client.get('/modules/gallery/'+path,headers={**self.headers,'Accept-Encoding':'gzip'})
            self.assertEqual(res.headers.get('Content-Encoding'),'gzip')
            self.assertIn('Accept-Encoding',res.headers.get('Vary',''))
            self.assertTrue(await res.read())
    async def test_thumbnail_cache_is_private_and_immutable(self):
        res=await self.client.get('/modules/bridge/gallery-thumbnails/hash.jpg',headers=self.headers)
        self.assertEqual(res.status,200)
        self.assertIn('private',res.headers['Cache-Control'])
        self.assertIn('immutable',res.headers['Cache-Control'])

    async def test_module_upload_and_origin(self):
        res=await self.client.post('/modules/gallery/api/upload',headers={**self.headers,'Origin':'http://manager.test'},data=b'upload-data')
        self.assertEqual(res.status,200)
        self.assertEqual(self.received[-1][2],b'upload-data')
        self.assertEqual(self.received[-1][1]['Origin'],hub_proxy.MODULES['gallery'])

    async def test_gallery_deep_link_returns_workspace_and_mounts_relative_assets(self):
        with patch.object(wm.manager, 'health', return_value=(True, 'Ready')):
            response = await self.client.get('/gallery/settings/vision', headers=self.headers)
        self.assertEqual(response.status, 200)
        page = await response.text()
        self.assertNotIn('<iframe', page)
        self.assertIn('<base href="/gallery/" />', page)
        self.assertIn('aria-label="Workspace"', page)
        self.assertIn('href="/account/password"', page)
        self.assertIn('<div id="root">', page)
        self.assertEqual(self.raw_paths[-1], '/settings/vision')

    async def test_canonical_gallery_preserves_bundles_api_and_video_ranges(self):
        for prefix in ('/gallery', '/modules/gallery'):
            script = await self.client.get(prefix + '/assets/app.js', headers=self.headers)
            self.assertEqual(await script.text(), "fetch('/api/status'); const img=`/media/${id}`;")
            data = await self.client.get(prefix + '/api/prompt', headers=self.headers)
            self.assertEqual((await data.json())['prompt'], '/api/test is user text')
            video = await self.client.get(prefix + '/media/clip', headers={**self.headers, 'Range': 'bytes=0-5'})
            self.assertEqual(video.status, 206)
            self.assertEqual(video.headers['Content-Range'], 'bytes 0-5/12')
            self.assertEqual(await video.read(), b'abcdef')

    async def test_gallery_legacy_bookmarks_redirect_without_replacing_fragment(self):
        for old, destination in (
                ('/modules/gallery/#/nsfw', '/gallery/'),
                ('/modules/gallery/index.html?view=albums#/library', '/gallery/?view=albums'),
                ('/gallery?view=albums', '/gallery/?view=albums'),
                ('/modules/gallery/settings/vision', '/gallery/settings/vision')):
            response = await self.client.get(old, headers={**self.headers, 'Accept': 'text/html'}, allow_redirects=False)
            self.assertIn(response.status, (307, 308))
            self.assertEqual(response.headers['Location'], destination)
        self.assertEqual(self.received, [])

    async def test_encoded_comic_path_and_filters_round_trip_through_login_and_proxy(self):
        path = '/gallery/comics/year%2Fchapter%231?page=3&tag=one&tag=two'
        response = await self.client.get(path, headers={'Host': 'manager.test'}, allow_redirects=False)
        self.assertEqual(response.status, 303)
        form = await self.client.get(response.headers['Location'], headers={'Host': 'manager.test'})
        self.assertIn('method="post" action=""', await form.text())
        response = await self.client.get(response.headers['Location'], headers=self.headers, allow_redirects=False)
        self.assertEqual(response.status, 303)
        self.assertEqual(response.headers['Location'], path)
        with patch.object(wm.manager, 'health', return_value=(True, 'Ready')):
            response = await self.client.get(path, headers=self.headers)
        self.assertEqual(response.status, 200)
        self.assertEqual(self.raw_paths[-1], path.removeprefix('/gallery'))

    async def test_gallery_api_requires_login_and_same_origin_for_writes(self):
        for prefix in ('/gallery', '/modules/gallery'):
            response = await self.client.get(prefix + '/api/prompt', headers={'Host': 'manager.test'})
            self.assertEqual(response.status, 401)
        for headers in (self.headers, {**self.headers, 'Origin': 'http://elsewhere.test'}):
            response = await self.client.put('/gallery/api/upload', headers=headers, data=b'change')
            self.assertEqual(response.status, 403)
        self.assertEqual(self.received, [])
        response = await self.client.put('/gallery/api/upload',
            headers={**self.headers, 'Origin': 'http://manager.test'}, data=b'change')
        self.assertEqual(response.status, 200)
        self.assertEqual(self.received[-1][1]['Origin'], hub_proxy.MODULES['gallery'])
        self.assertEqual(self.received[-1][2], b'change')

if __name__=='__main__':unittest.main()
