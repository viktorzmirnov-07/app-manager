import concurrent.futures
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import app_config


class ConfigTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.override = self.root / 'apps.local.json'

    def profiles(self, overrides):
        self.override.write_text(json.dumps(overrides))
        return app_config.load_apps(overrides=self.override, apps_root=self.root)

    def test_profiles_use_resolved_working_directory_and_optional_apps(self):
        profiles = self.profiles([{'id': 'screening', 'cwd': '{appsRoot}/publish'},
                                  {'id': 'telegram', 'enabled': False}])
        expected = self.root / 'publish' / 'ScreeningRoom.dll'
        self.assertEqual(Path(profiles['screening']['command'][1]), expected)
        self.assertEqual(Path(profiles['screening']['match']), expected)
        self.assertNotIn('telegram', profiles)
        self.assertNotIn('finance', profiles)

    def test_custom_website_has_no_process_controls(self):
        from manager import health, matches
        link = self.profiles([{'id': 'docs', 'name': 'Docs', 'description': 'Reference',
                               'kind': 'link', 'url': 'https://example.org'}])['docs']
        self.assertEqual(health(link), (True, 'Website'))
        self.assertFalse(matches(link, {}))

    def test_packaged_siblings_are_discovered_and_bot_overrides_stay_local(self):
        site = self.root / 'screening-room' / 'publish'
        bot = self.root / 'telegram-bridge'
        profiles = self.profiles([{'id': 'telegram', 'scheduledTask': 'Test bot instance',
                                   'env': {'TELEGRAM_BRIDGE_DATA_DIR': '{cwd}/data-test'}}])
        self.assertEqual(Path(profiles['screening']['cwd']), site)
        gallery = profiles['gallery']
        gallery_dll = self.root / 'home-gallery' / 'publish' / 'HomeGallery.Api.dll'
        self.assertEqual(Path(gallery['command'][1]), gallery_dll)
        self.assertEqual(gallery['command'][2:], ['--Gallery:Mode', 'Standalone'])
        self.assertEqual(Path(gallery['match']), gallery_dll)
        self.assertEqual(Path(gallery['requires']), gallery_dll)
        self.assertEqual(Path(profiles['telegram']['cwd']), bot)
        self.assertEqual(Path(profiles['telegram']['command'][1]), bot / 'bot.py')
        self.assertEqual(Path(profiles['telegram']['env']['TELEGRAM_BRIDGE_DATA_DIR']), bot / 'data-test')
        from manager import scheduled_task
        with patch('manager.subprocess.run') as execute:
            scheduled_task(profiles['telegram'], 'Stop')
        args, kwargs = execute.call_args
        self.assertEqual(kwargs['env']['APP_MANAGER_TASK_NAME'], 'Test bot instance')
        self.assertEqual(Path(kwargs['env']['APP_MANAGER_TASK_SCRIPT']), bot / 'bot.py')
        self.assertEqual(Path(kwargs['env']['APP_MANAGER_TASK_EXE']), bot / '.venv/Scripts/pythonw.exe')
        self.assertIn('Get-ScheduledTask', args[0][-1])

    def test_private_module_key_requires_loopback_health_and_proxy(self):
        for field in ['health', 'proxyUrl']:
            with self.subTest(field=field), self.assertRaises(ValueError):
                self.profiles([{'id': 'bridge', field: 'https://example.org'}])

    def test_first_run_key_is_random_persistent_and_race_safe(self):
        keyfile = self.root / 'state' / 'internal.key'
        with patch.object(app_config, 'KEY_FILE', keyfile), patch.dict(os.environ, APP_MANAGER_KEY_FILE=''):
            with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
                keys = list(pool.map(lambda _: app_config.internal_key(), range(8)))
            self.assertEqual(set(keys), {keyfile.read_text()})
            self.assertEqual(len(keys[0]), 64)
            keyfile.unlink()
            self.assertNotEqual(app_config.internal_key(), keys[0])

    def test_missing_existing_key_does_not_rotate_any_modules(self):
        keyfile = self.root / 'absent.key'
        with patch.object(app_config, 'KEY_FILE', keyfile), patch.dict(os.environ, APP_MANAGER_KEY_FILE=str(keyfile)):
            with self.assertRaises(FileNotFoundError):
                app_config.internal_key()
            self.assertFalse(keyfile.exists())
