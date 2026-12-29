import json
import struct

from django.conf import settings
from django.contrib.staticfiles import finders
from django.test import TestCase, override_settings

from main.tests import LoggedInTestCase, ProxiedHttpsClient, parse_tags


def static_file(url):
    path = finders.find(url.removeprefix(settings.STATIC_URL))
    assert path, f'找不到 {url}'
    with open(path, 'rb') as f:
        return f.read()


def png_info(data):
    """（寬, 高, 有沒有透明）。"""
    assert data[:8] == b'\x89PNG\r\n\x1a\n'
    width, height, _, color_type = struct.unpack('>IIBB', data[16:26])
    return width, height, color_type in (4, 6) or b'tRNS' in data


class HomeScreenAppTests(LoggedInTestCase):
    """加到手機主畫面。"""

    def test_every_page_links_manifest_and_icon(self):
        for path in ('/', '/favorite.html', '/video/', '/reader/demo/1/', '/login.html'):
            if path == '/login.html':
                self.client.logout()
            with self.subTest(path=path):
                tags = parse_tags(self.client.get(path))
                links = {a.get('rel'): a['href'] for t, a in tags if t == 'link'}
                self.assertEqual(links['manifest'], '/static/app.webmanifest')
                # iPhone 會把透明的地方變成黑色
                self.assertEqual(png_info(static_file(links['apple-touch-icon'])), (180, 180, False))
                self.assertEqual(len([a for t, a in tags if a.get('name') == 'viewport']), 1)

    def test_manifest_opens_full_screen_from_home(self):
        manifest = json.loads(static_file('/static/app.webmanifest'))
        self.assertEqual((manifest['start_url'], manifest['scope'], manifest['display']), ('/', '/', 'standalone'))
        for icon in manifest['icons']:
            size = int(icon['sizes'].split('x')[0])
            self.assertEqual(png_info(static_file(icon['src'])), (size, size, False))

    def test_page_reaches_behind_status_bar(self):
        """三個要一起有，main.css 的狀態列底色才會出現；少一個，時鐘就會跟封面疊在一起。"""
        metas = {a['name']: a.get('content') for t, a in parse_tags(self.client.get('/')) if t == 'meta' and 'name' in a}
        self.assertIn('viewport-fit=cover', metas['viewport'])
        self.assertEqual(metas['apple-mobile-web-app-capable'], 'yes')
        self.assertEqual(metas['apple-mobile-web-app-status-bar-style'], 'black-translucent')


# 測試環境沒有跑 collectstatic，要讓 WhiteNoise 直接從原始檔供應
@override_settings(WHITENOISE_USE_FINDERS=True, WHITENOISE_AUTOREFRESH=True)
class ManifestIsPublicTests(TestCase):
    def test_phone_can_read_it_without_login(self):
        """手機讀 manifest 時不會帶登入資訊，被轉到登入頁的話就裝不成全螢幕。"""
        client = ProxiedHttpsClient()  # WhiteNoise 在建立時讀設定，要用新的 client
        for name, content_type in (('app.webmanifest', 'application/manifest+json'), ('app-icon-180.png', 'image/png')):
            with self.subTest(name=name):
                resp = client.get(f'/static/{name}')
                self.assertEqual((resp.status_code, resp['Content-Type']), (200, content_type))
