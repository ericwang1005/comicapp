import os
import subprocess
import sys
from pathlib import Path
from unittest.mock import patch

from django.test import Client, TestCase, override_settings

from main.models import Comic

BASE_DIR = Path(__file__).resolve().parent.parent


class ProxiedHttpsClient(Client):
    """模擬 Render：TLS 在邊緣終結，轉給 gunicorn 的請求帶 X-Forwarded-Proto: https。
    正式環境開了 SECURE_SSL_REDIRECT，不帶這個標頭的請求會被 301 轉到 https。"""

    def __init__(self, *args, **kwargs):
        kwargs.setdefault('HTTP_X_FORWARDED_PROTO', 'https')
        super().__init__(*args, **kwargs)


class ViewSmokeTests(TestCase):
    """基本 smoke test：確認各頁面可正常回應，且首頁已從即時爬蟲抽離為讀 DB。"""

    client_class = ProxiedHttpsClient

    def test_index_empty_db_returns_200(self):
        """DB 為空時首頁仍正常渲染（不再依賴即時爬蟲開 Chrome）。"""
        resp = self.client.get('/')
        self.assertEqual(resp.status_code, 200)

    def test_index_shows_comics_from_db(self):
        """首頁顯示資料庫中的漫畫（fetch_comics 寫入後的資料來源）。"""
        Comic.objects.create(
            title='測試漫畫',
            new_update='第1話',
            comic_url='https://example.com/comic/1',
            img_url='https://example.com/1.jpg',
        )
        resp = self.client.get('/')
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, '測試漫畫')

    def test_static_pages_return_200(self):
        for path in ['/home.html', '/books.html', '/favorite.html', '/login.html']:
            with self.subTest(path=path):
                self.assertEqual(self.client.get(path).status_code, 200)

    @patch('crawl.crawler.search_comic', return_value=[])
    def test_search_get_returns_200(self, mock_search):
        """搜尋維持即時爬（此處 mock 掉爬蟲），GET 應正常回應。"""
        resp = self.client.get('/search.html', {'key': 'test'})
        self.assertEqual(resp.status_code, 200)

    @patch('crawl.crawler.search_comic', return_value=[])
    def test_search_non_get_does_not_crash(self, mock_search):
        """P1 回歸測試：非 GET 請求不應觸發 UnboundLocalError。"""
        resp = self.client.post('/search.html')
        self.assertEqual(resp.status_code, 200)


class ComicModelTests(TestCase):
    def test_str_returns_title(self):
        comic = Comic(title='海賊王', comic_url='https://example.com/op')
        self.assertEqual(str(comic), '海賊王')


class CsrfProxyRegressionTest(TestCase):
    """回歸測試：Render 在邊緣終結 TLS 並以 HTTP 轉發，帶 https Origin 的 admin 登入 POST
    不應被 Django 4.0+ 的 CSRF Origin 檢查誤判為 403。守護 settings 的
    SECURE_PROXY_SSL_HEADER / CSRF_TRUSTED_ORIGINS；若被誤刪此測試會失敗。"""

    def test_admin_login_post_with_https_origin_not_csrf_blocked(self):
        host = 'comicapp-wccw.onrender.com'
        client = Client(enforce_csrf_checks=True)
        # GET 先取得 csrftoken（GET 不觸發 Origin 檢查）
        get_resp = client.get('/admin/login/', SERVER_NAME=host,
                              HTTP_X_FORWARDED_PROTO='https')
        token = get_resp.cookies['csrftoken'].value
        # 模擬 Render：wsgi scheme 是 http，但帶 X-Forwarded-Proto=https 與 https Origin
        resp = client.post(
            '/admin/login/',
            {'username': 'x', 'password': 'y',
             'csrfmiddlewaretoken': token, 'next': '/admin/'},
            SERVER_NAME=host,
            HTTP_ORIGIN='https://comicapp-wccw.onrender.com',
            HTTP_X_FORWARDED_PROTO='https',
        )
        self.assertNotEqual(
            resp.status_code, 403,
            'admin 登入被 CSRF Origin 檢查誤判 403，請確認 settings 的 '
            'SECURE_PROXY_SSL_HEADER 設定仍在')


@override_settings(SECURE_SSL_REDIRECT=True)
class SslRedirectTests(TestCase):
    """正式環境的 HTTPS 轉址：純 http 要被轉到 https；Render 轉發的請求
    （帶 X-Forwarded-Proto: https）不可再被轉址，否則會無限轉址。"""

    def test_plain_http_is_redirected_to_https(self):
        resp = self.client.get('/home.html')
        self.assertEqual(resp.status_code, 301)
        self.assertTrue(resp['Location'].startswith('https://'))

    def test_request_forwarded_as_https_is_not_redirected(self):
        resp = self.client.get('/home.html', HTTP_X_FORWARDED_PROTO='https')
        self.assertEqual(resp.status_code, 200)


class SettingsSecurityTests(TestCase):
    """用子行程重新載入 settings，鎖住 DEBUG／SECRET_KEY 環境變數的三種組合。
    （測試行程本身的 settings 已載入，而且 test runner 會強制 DEBUG=False，
    只能用新的行程看 settings.py 在各種環境變數下的真實結果。）"""

    PROBE = (
        'import django, os; os.environ["DJANGO_SETTINGS_MODULE"] = "comicapp.settings"; '
        'django.setup(); from django.conf import settings as s; '
        'print(s.DEBUG, s.SESSION_COOKIE_SECURE, s.CSRF_COOKIE_SECURE, '
        's.SECURE_SSL_REDIRECT, s.SECRET_KEY.startswith("django-insecure-"))'
    )

    def run_probe(self, **env_overrides):
        env = {k: v for k, v in os.environ.items() if k not in ('DEBUG', 'SECRET_KEY')}
        env.update(env_overrides)
        env['PYTHONDONTWRITEBYTECODE'] = '1'
        return subprocess.run([sys.executable, '-c', self.PROBE], cwd=BASE_DIR,
                              env=env, capture_output=True, text=True)

    def test_production_without_secret_key_refuses_to_start(self):
        # 比對 settings.py 自己的訊息，而不只是 ImproperlyConfigured：Django 在 SECRET_KEY
        # 為空字串時也會丟 ImproperlyConfigured（但要等到第一次讀它），只比對類別會讓
        # 「拿掉 settings.py 的 raise」這種退化仍然過關。
        r = self.run_probe()
        self.assertNotEqual(r.returncode, 0)
        self.assertIn('正式環境（DEBUG=False）必須設定環境變數 SECRET_KEY', r.stderr)

    def test_manage_check_fails_without_secret_key(self):
        """manage.py check 不讀 SECRET_KEY；只有 settings.py 在載入時就拒絕，check 才會失敗。"""
        env = {k: v for k, v in os.environ.items() if k not in ('DEBUG', 'SECRET_KEY')}
        env['PYTHONDONTWRITEBYTECODE'] = '1'
        r = subprocess.run([sys.executable, 'manage.py', 'check'], cwd=BASE_DIR,
                           env=env, capture_output=True, text=True)
        self.assertNotEqual(r.returncode, 0)
        self.assertIn('正式環境（DEBUG=False）必須設定環境變數 SECRET_KEY', r.stderr)

    def test_production_with_secret_key_enables_https_settings(self):
        r = self.run_probe(SECRET_KEY='unit-test-secret-key')
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stdout.split(), ['False', 'True', 'True', 'True', 'False'])

    def test_local_debug_uses_dev_fallback_and_plain_http(self):
        r = self.run_probe(DEBUG='True')
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stdout.split(), ['True', 'False', 'False', 'False', 'True'])
