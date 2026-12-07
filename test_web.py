import unittest
import tempfile
from pathlib import Path
from unittest.mock import patch
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
import web_manager as wm

class WebTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.auth = wm.AuthStore(Path(self.temp.name)/'auth.sqlite')
        password=self.auth.initialize()
        self.auth.change(password,'a-long-test-password-123')
        self.auth_patch=patch.object(wm,'AUTH',self.auth);self.auth_patch.start()
        self.headers={'Host':'manager.test','Cookie':wm.COOKIE+'='+self.auth.session()}
        app = web.Application(middlewares=[wm.guard])
        app['hosts'] = {'manager.test', 'desktop.example.test:8092', 'desktop:8092'}
        app.router.add_get('/',wm.index)
        app.router.add_get('/api/status',wm.status)
        app.router.add_post('/api/apps/{app}/{action}',wm.operate)
        self.client = TestClient(TestServer(app))
        await self.client.start_server()

    async def asyncTearDown(self):
        await self.client.close()
        self.auth_patch.stop()
        self.temp.cleanup()

    async def test_dashboard_and_status(self):
        response = await self.client.get('/', headers=self.headers)
        self.assertEqual(response.status,200)
        self.assertIn(wm.TOKEN,await response.text())
        response = await self.client.get('/api/status',headers=self.headers)
        apps=(await response.json())['apps']
        self.assertEqual(len(apps),6)
        screening=next(app for app in apps if app['id']=='screening')
        self.assertEqual(screening['url'],'/screening/')
        self.assertFalse(screening['canStop'])
        self.assertTrue(next(a for a in apps if a['id']=='bridge')['canStop'])
        self.assertNotIn('finance', [app['id'] for app in apps])
        bot=next(app for app in apps if app['id']=='telegram')
        self.assertIsNone(bot['url'])
        self.assertIsNone(bot['port'])

    async def test_cross_origin_commands_rejected(self):
        response = await self.client.post('/api/apps/comfy/stop', headers={
            'Host':'manager.test','Origin':'http://evil.test','X-Manager-Token':wm.TOKEN})
        self.assertEqual(response.status,403)

    async def test_missing_token_rejected(self):
        response = await self.client.post('/api/apps/comfy/stop',headers={'Host':'manager.test'})
        self.assertEqual(response.status,403)

    async def test_unknown_host_rejected(self):
        response = await self.client.get('/',headers={'Host':'evil.test'})
        self.assertEqual(response.status,403)

    async def test_tailnet_hostname_allowed(self):
        for host in ['desktop.example.test:8092', 'Desktop:8092']:
            response = await self.client.get('/',headers={**self.headers,'Host':host})
            self.assertEqual(response.status,200)

    async def test_unauthenticated_api_is_not_visible(self):
        response=await self.client.get('/api/status',headers={'Host':'manager.test'})
        self.assertEqual(response.status,401)

    async def test_unauthenticated_dashboard_redirects_to_login(self):
        response=await self.client.get('/',headers={'Host':'manager.test'},allow_redirects=False)
        self.assertEqual(response.status,303)
        self.assertEqual(response.headers['Location'],'/login')

    async def test_expired_or_revoked_session_rejected(self):
        self.auth.revoke(self.headers['Cookie'].split('=',1)[1])
        response=await self.client.get('/api/status',headers=self.headers)
        self.assertEqual(response.status,401)

    async def test_temporary_password_cannot_open_dashboard(self):
        with self.auth.db() as db:
            db.execute("UPDATE settings SET value='1' WHERE key='must_change'")
        response=await self.client.get('/',headers=self.headers,allow_redirects=False)
        self.assertEqual(response.headers['Location'],'/account/password')

class ScreeningLaunchTests(unittest.IsolatedAsyncioTestCase):
    async def test_deep_link_starts_backend_after_stale_ready_poll(self):
        import asyncio
        from types import SimpleNamespace
        from yarl import URL
        request = SimpleNamespace(host='localhost:8092', path='/screening/library/',
                                  rel_url=URL('/screening/library/'), match_info={'module': 'screening'},
                                  app={'page_launch': {'screening': asyncio.Lock()}})
        with (patch.dict(wm.states, {'screening': {'running': True}}),
              patch.object(wm.manager, 'health', side_effect=[(False, 'Stopped'), (True, 'Ready')]),
              patch.object(wm.manager, 'launch') as launch):
            response = await wm.app_page(request)
            launch.assert_called_once_with(wm.APPS['screening'])
            self.assertEqual(response.headers['Location'],'http://127.0.0.1:8095/screening/library/')

class NetworkTests(unittest.TestCase):
    def test_lan_discovery_excludes_tailscale_public_and_link_local(self):
        from types import SimpleNamespace
        result=SimpleNamespace(stdout='192.168.0.10\n100.64.0.1\n169.254.1.1\n127.0.0.1\n8.8.8.8\n10.0.2.15\n')
        with patch.object(wm.subprocess,'run',return_value=result):
            self.assertEqual(wm.lan_ips(),['192.168.0.10','10.0.2.15'])

if __name__ == '__main__': unittest.main()
