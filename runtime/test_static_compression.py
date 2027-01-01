"""Synthetic static-asset negotiation and authorization checks."""
import gzip
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from starlette.testclient import TestClient
import web


class StaticCompression(unittest.TestCase):
    def setUp(self):
        folder = self.enterContext(tempfile.TemporaryDirectory())
        self.app = web.Web(None, Path(folder) / 'missing')
        self.client = self.enterContext(TestClient(self.app, follow_redirects=False))

    def get_raw(self, url, accept):
        with self.client.stream('GET', url, headers={'Accept-Encoding': accept}) as response:
            return response.status_code, dict(response.headers), b''.join(response.iter_raw())

    def test_public_versioned_assets_negotiate_without_changing_content_or_cache(self):
        for path in ('/ui.js', '/rich.js', '/temml.min.js', '/ui.css', '/temml.css'):
            plain, _, query = web.KEPT[path]
            url = path + '?' + query.decode()
            for accept, encoded in (('gzip', True), ('gzip;q=0, *;q=1', False), ('identity', False), ('*;q=0.5', True)):
                with self.subTest(path=path, accept=accept):
                    status, headers, body = self.get_raw(url, accept)
                    self.assertEqual(status, 200)
                    self.assertEqual(headers.get('vary'), 'Accept-Encoding')
                    self.assertEqual(headers['cache-control'], 'public, max-age=31536000, immutable')
                    self.assertEqual(headers.get('content-encoding') == 'gzip', encoded)
                    self.assertEqual(gzip.decompress(body) if encoded else body, plain)
            _, headers, _ = self.get_raw(path + '?v=old', 'gzip')
            self.assertEqual(headers['cache-control'], 'no-store')

    def test_private_entry_and_data_still_require_login(self):
        self.assertEqual(self.client.get('/').status_code, 303)
        self.assertEqual(self.client.get('/api/state').status_code, 401)
        with patch.object(self.app, '_logged_in', return_value=True):
            page = self.client.get('/')
        self.assertEqual(page.status_code, 200)
        self.assertEqual(page.headers['cache-control'], 'no-store')

    def test_existing_diagram_compression_keeps_its_sandbox(self):
        _, plain_headers, plain = self.get_raw('/diagram', 'identity')
        _, packed_headers, packed = self.get_raw('/diagram', 'gzip')
        self.assertEqual(gzip.decompress(packed), plain)
        self.assertEqual(plain_headers['content-security-policy'], packed_headers['content-security-policy'])
        self.assertIn('sandbox allow-scripts', packed_headers['content-security-policy'])


import test_ui


class BrowserEntry(test_ui.Page):
    def test_compressed_ui_loads_and_renders_in_both_engines(self):
        self.c.state()
        self.c.say('H-1', 'Synthetic **content** for browser', cards=[])
        for engine in ('chromium', 'webkit'):
            browser = getattr(self.play, engine).launch()
            context = browser.new_context(viewport={'width': 390, 'height': 844})
            page = context.new_page()
            responses = {}
            page.on('response', lambda response: responses.update({response.url.split('?', 1)[0].rsplit('/', 1)[-1]: response.headers}) if '/api/' not in response.url else None)
            try:
                page.goto(self.url + '#chat/H-1')
                page.locator('.scroll .bubble', has_text='Synthetic content for browser').wait_for()
                page.locator('.composer [type=submit]:not([disabled])').wait_for()
                for name in ('ui.js', 'rich.js', 'temml.min.js', 'ui.css', 'temml.css'):
                    self.assertEqual(responses[name].get('content-encoding'), 'gzip', (engine, name))
                    self.assertEqual(responses[name].get('vary'), 'Accept-Encoding')
                again = context.new_page()
                again.goto(self.url + '#chat/H-1')
                again.locator('.composer [type=submit]:not([disabled])').wait_for()
                transfers = again.evaluate("""() => Object.fromEntries(performance.getEntriesByType('resource')
                    .map(e => [new URL(e.name).pathname, e.transferSize]))""")
                # Playwright's ephemeral WebKit context does not reuse this asset
                # in this fixture; do not infer physical-device cache behavior.
                if engine == 'chromium':
                    self.assertEqual(transfers.get('/ui.js'), 0, (engine, transfers))
            finally:
                context.close()
                browser.close()
