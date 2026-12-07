import unittest
from unittest.mock import patch
import manager

class ManagerTests(unittest.TestCase):
    def setUp(self):
        import tempfile
        from pathlib import Path
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.apps = manager.load_apps(apps_root=self.temp.name, overrides=Path(self.temp.name)/'apps.local.json')
        for profile in self.apps.values():
            profile.pop('requires', None)
            if profile.get('command'):
                profile['command'][0] = manager.sys.executable
        self.apps['telegram']['scheduledTask'] = 'Test bot'
        logs_patch = patch.object(manager, 'DATA', Path(self.temp.name))
        logs_patch.start()
        self.addCleanup(logs_patch.stop)

    def test_matches_comfy_without_matching_other_python(self):
        info = {'cmdline':['python.exe','main.py'], 'cwd':self.apps['comfy']['cwd'], 'exe':'python.exe'}
        self.assertTrue(manager.matches(self.apps['comfy'], info))
        info['cwd'] = r'D:\OtherApp'
        self.assertFalse(manager.matches(self.apps['comfy'], info))

    def test_tailscale_never_matches(self):
        info = {'cmdline':['tailscaled.exe'], 'cwd':r'C:\Windows', 'exe':r'C:\tailscaled.exe'}
        self.assertTrue(all(not manager.matches(app, info) for app in self.apps.values()))

    def test_ollama_junction_and_physical_path(self):
        from pathlib import Path
        import os
        self.apps['ollama']['cwd'] = str(Path(self.temp.name)/'alternate-install')
        for folder in (self.apps['ollama']['cwd'], str(Path(os.environ['LOCALAPPDATA'])/'Programs/Ollama')):
            self.assertTrue(manager.matches(self.apps['ollama'], {'cmdline':[], 'exe':folder+r'\ollama.exe'}))
        self.assertFalse(manager.matches(self.apps['ollama'], {'cmdline':[], 'exe':r'D:\unrelated\ollama.exe'}))

    def test_existing_service_not_started_twice(self):
        with patch.object(manager,'health',return_value=(True,'Ready')), patch.object(manager.subprocess,'Popen') as spawn:
            self.assertEqual(manager.launch(self.apps['gallery']), 'Already running')
            spawn.assert_not_called()

    def test_no_process_stop_is_safe(self):
        with patch.object(manager,'processes',return_value=[]):
            self.assertEqual(manager.stop(self.apps['comfy']), 'Already stopped')

    def test_bot_process_match_is_exact(self):
        app=self.apps['telegram']
        self.assertTrue(manager.matches(app,{'cmdline':['pythonw.exe',self.apps['telegram']['match']]}))
        self.assertFalse(manager.matches(app,{'cmdline':['pythonw.exe',r'D:\unrelated\bot.py']}))
        self.assertFalse(manager.matches(app,{'cmdline':['pythonw.exe',self.apps['comfy']['cwd']+r'\main.py']}))

    def test_bot_status_uses_process_without_http_or_token(self):
        with patch.object(manager,'processes',return_value=[object()]),patch.object(manager.urllib.request,'urlopen') as http:
            self.assertEqual(manager.health(self.apps['telegram']),(True,'Running'))
            http.assert_not_called()
        with patch.object(manager,'processes',return_value=[]):
            self.assertEqual(manager.health(self.apps['telegram']),(False,'Stopped'))

    def test_bot_start_uses_existing_scheduled_task(self):
        with patch.object(manager,'health',side_effect=[(False,'Stopped'),(True,'Running')]),patch.object(manager,'processes',return_value=[]),patch.object(manager,'scheduled_task') as task,patch.object(manager.subprocess,'Popen') as spawn:
            self.assertEqual(manager.launch(self.apps['telegram']),'Started')
            task.assert_called_once_with(self.apps['telegram'],'Start')
            spawn.assert_not_called()

    def test_bot_stop_stops_task_before_process_cleanup(self):
        order=[]
        with patch.object(manager,'scheduled_task',side_effect=lambda *args:order.append('task')),patch.object(manager,'processes',side_effect=lambda *args:order.append('processes') or []):
            manager.stop(self.apps['telegram'])
        self.assertEqual(order,['task','processes'])

    def test_bot_already_running_does_not_create_another_instance(self):
        with patch.object(manager,'health',return_value=(True,'Running')),patch.object(manager,'scheduled_task') as task:
            self.assertEqual(manager.launch(self.apps['telegram']),'Already running')
            task.assert_not_called()

    def test_real_headless_process_start_health_stop(self):
        import sys,tempfile
        from pathlib import Path
        with tempfile.TemporaryDirectory() as folder:
            script=Path(folder)/'headless.py'
            script.write_text("import os,time\nfrom pathlib import Path\n"
                              "Path(os.environ['APP_TEST_MARKER']).write_text('started')\n"
                              "time.sleep(90)\n", encoding='utf-8')
            marker = Path(folder)/'ready'
            app={'id':'headless-selftest','cwd':folder,'command':[sys.executable,str(script)],'match':str(script),'processHealth':True,
                 'env':{'APP_TEST_MARKER':str(marker)}}
            try:
                self.assertEqual(manager.launch(app),'Started')
                self.assertEqual(manager.health(app),(True,'Running'))
                for _ in range(50):
                    if marker.exists(): break
                    manager.time.sleep(.05)
                self.assertEqual(marker.read_text(), 'started')
            finally:manager.stop(app)
            self.assertEqual(manager.health(app),(False,'Stopped'))

    def test_real_start_health_and_stop(self):
        import socket
        import sys
        import tempfile
        from pathlib import Path
        with tempfile.TemporaryDirectory() as folder:
            script = Path(folder) / 'dummy.py'
            script.write_text('import http.server,sys\n'
                'class H(http.server.BaseHTTPRequestHandler):\n'
                ' def do_GET(self):\n'
                '  self.send_response(200); self.end_headers(); self.wfile.write(b"ok")\n'
                'http.server.HTTPServer(("127.0.0.1",int(sys.argv[1])),H).serve_forever()\n')
            with socket.socket() as sock:
                sock.bind(('127.0.0.1',0))
                port = sock.getsockname()[1]
            app = {'id':'selftest','cwd':folder,'command':[sys.executable,str(script),str(port)],
                   'match':str(script),'health':f'http://127.0.0.1:{port}'}
            try:
                self.assertEqual(manager.launch(app), 'Started')
                self.assertTrue(manager.health(app)[0])
            finally:
                manager.stop(app)
            self.assertFalse(manager.health(app)[0])

if __name__ == '__main__': unittest.main()
