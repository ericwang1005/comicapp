import os
import subprocess
import sys
from html.parser import HTMLParser
from pathlib import Path
from unittest.mock import patch

from django.test import Client, TestCase, override_settings
from django.utils.html import escape

import crawl.crawler as crawling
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


class SearchViewTests(TestCase):
    """搜尋頁的四種情況都要有明確結果，不可 500。爬蟲一律 mock，不開 Chrome。"""

    client_class = ProxiedHttpsClient

    FAILED = '搜尋暫時無法使用'
    NO_KEY = '請輸入要搜尋的漫畫名稱'
    NO_RESULT = '找不到'

    @patch('crawl.crawler.search_comic', return_value=None)
    def test_crawler_failure_shows_message(self, mock_search):
        resp = self.client.get('/search.html', {'key': '海賊王'})
        self.assertContains(resp, self.FAILED)
        self.assertNotContains(resp, self.NO_RESULT)

    @patch('crawl.crawler.search_comic')
    def test_blank_key_shows_message_without_crawling(self, mock_search):
        for params in [{}, {'key': ''}, {'key': '  \u3000 '}]:
            with self.subTest(params=params):
                resp = self.client.get('/search.html', params)
                self.assertContains(resp, self.NO_KEY)
        mock_search.assert_not_called()

    @patch('crawl.crawler.search_comic', return_value=[])
    def test_no_result_shows_escaped_key(self, mock_search):
        resp = self.client.get('/search.html', {'key': '<b>x</b>'})
        self.assertContains(resp, self.NO_RESULT)
        self.assertContains(resp, '&lt;b&gt;x&lt;/b&gt;')
        self.assertNotContains(resp, '<b>x</b>')

    @patch('crawl.crawler.search_comic',
           return_value=[['海賊王', 'https://example.com/op', '簡介', 'https://example.com/op.jpg']])
    def test_results_are_shown_and_key_is_stripped(self, mock_search):
        resp = self.client.get('/search.html', {'key': ' 海賊王 '})
        mock_search.assert_called_once_with(keys='海賊王')
        self.assertContains(resp, '簡介')
        for message in (self.FAILED, self.NO_KEY, self.NO_RESULT):
            self.assertNotContains(resp, message)


class SearchCrawlerFailureTests(TestCase):
    """search_comic 失敗時回傳 None，不可把例外丟給 view。"""

    @patch('crawl.crawler.get_chrome', return_value=None)
    def test_chrome_start_failure_returns_none(self, mock_chrome):
        self.assertIsNone(crawling.search_comic('x'))

    @patch('crawl.crawler.get_chrome')
    def test_page_error_returns_none_and_quits_chrome(self, mock_chrome):
        mock_chrome.return_value.find_element.side_effect = RuntimeError('版面改了')
        self.assertIsNone(crawling.search_comic('x'))
        mock_chrome.return_value.quit.assert_called_once_with()


class ChromeCleanupTests(TestCase):
    """開了 Chrome 之後不論在哪一步失敗都要 quit，否則會殘留行程吃光記憶體。"""

    @patch('crawl.crawler.webdriver.Chrome')
    def test_get_chrome_quits_when_page_load_fails(self, mock_chrome):
        mock_chrome.return_value.get.side_effect = RuntimeError('連不上')
        self.assertIsNone(crawling.get_chrome('https://example.com', hide=True))
        mock_chrome.return_value.quit.assert_called_once_with()

    @patch('crawl.crawler.webdriver.Chrome')
    def test_get_chrome_keeps_chrome_open_on_success(self, mock_chrome):
        self.assertIs(crawling.get_chrome('https://example.com'), mock_chrome.return_value)
        mock_chrome.return_value.quit.assert_not_called()

    @patch('crawl.crawler.get_chrome')
    def test_quick_pick_quits_and_still_raises_when_click_fails(self, mock_chrome):
        """例外要照樣往外丟，build.sh 靠 fetch_comics 失敗來印警告。"""
        mock_chrome.return_value.find_element.side_effect = RuntimeError('版面改了')
        with self.assertRaisesMessage(RuntimeError, '版面改了'):
            crawling.quick_pick_comic('https://example.com')
        mock_chrome.return_value.quit.assert_called_once_with()

    @patch('crawl.crawler.scroll_window')
    @patch('crawl.crawler.get_chrome')
    def test_quick_pick_returns_data_and_quits(self, mock_chrome, mock_scroll):
        mock_chrome.return_value.page_source = (
            '<ul class="manga-list-2"><li><a href="/m1/"><img src="i.jpg"></a>'
            '<p>海賊王</p><p class="manga-list-2-tip">第1話</p></li></ul>')
        self.assertEqual(crawling.quick_pick_comic('https://example.com'),
                         [['海賊王', '第1話', 'https://www.manhuaren.com/m1/', 'i.jpg']])
        mock_chrome.return_value.quit.assert_called_once_with()


class TagCollector(HTMLParser):
    def __init__(self):
        super().__init__()
        self.tags = []

    def handle_starttag(self, tag, attrs):
        self.tags.append((tag, dict(attrs)))


def parse_tags(resp):
    parser = TagCollector()
    parser.feed(resp.content.decode())
    return parser.tags


class TemplateAttributeTests(TestCase):
    """爬來的資料放進 HTML 屬性時要有引號：含空白的值不可被截斷或變成新屬性。"""

    client_class = ProxiedHttpsClient

    TITLE = 'One Piece onerror=alert(1) "x"'
    URL = 'https://example.com/c?a=1 onclick=alert(2)'
    IMG = 'https://example.com/i.jpg onload=alert(3)'

    def assert_card_intact(self, resp):
        tags = parse_tags(resp)
        img = next(a for t, a in tags if t == 'img')
        self.assertEqual(img, {'src': self.IMG, 'alt': '', 'width': '180',
                               'height': '240', 'loading': 'lazy'})
        link = next(a for t, a in tags if t == 'a' and a.get('class') == 'comic-link')
        self.assertEqual(link, {'href': self.URL, 'class': 'comic-link'})
        self.assertContains(resp, escape(self.TITLE))

    def test_index_card(self):
        Comic.objects.create(title=self.TITLE, new_update='第1話',
                             comic_url=self.URL, img_url=self.IMG)
        self.assert_card_intact(self.client.get('/'))

    def test_search_card(self):
        with patch('crawl.crawler.search_comic',
                   return_value=[[self.TITLE, self.URL, '簡介', self.IMG]]):
            self.assert_card_intact(self.client.get('/search.html', {'key': 'x'}))


class CardTextTests(TestCase):
    """卡片上爬來的話數與簡介要顯示，而且要跳脫。"""

    client_class = ProxiedHttpsClient

    def test_new_update_is_shown_escaped(self):
        Comic.objects.create(title='t', new_update='<i>第1話</i>',
                             comic_url='https://example.com/1', img_url='https://example.com/1.jpg')
        self.assertContains(self.client.get('/'), '&lt;i&gt;第1話&lt;/i&gt;')

    @patch('crawl.crawler.search_comic',
           return_value=[['t', 'https://example.com/1', '<i>簡介</i>', 'https://example.com/1.jpg']])
    def test_info_is_shown_escaped(self, mock_search):
        self.assertContains(self.client.get('/search.html', {'key': 'x'}),
                            '&lt;i&gt;簡介&lt;/i&gt;')


class NavSearchFormTests(TestCase):
    """每個有導覽列的頁面，搜尋框都要能送到搜尋頁，且不把 CSRF token 帶進網址。"""

    client_class = ProxiedHttpsClient

    def test_search_form_works_on_every_page(self):
        for path in ['/', '/home.html', '/books.html', '/favorite.html', '/search.html']:
            with self.subTest(path=path):
                resp = self.client.get(path)
                tags = parse_tags(resp)
                forms = [a for t, a in tags if t == 'form']
                self.assertEqual(len(forms), 1)
                self.assertEqual(forms[0].get('action'), '/search.html')
                self.assertEqual(forms[0].get('method'), 'get')
                self.assertEqual([a.get('name') for t, a in tags if t == 'input'], ['key'])


class LayoutTests(TestCase):
    client_class = ProxiedHttpsClient

    def test_login_form_posts_so_password_stays_out_of_url(self):
        tags = parse_tags(self.client.get('/login.html'))
        form = next(a for t, a in tags if t == 'form' and a.get('class') == 'login-form')
        self.assertEqual(form.get('method'), 'post')
        self.assertIn('csrfmiddlewaretoken', [a.get('name') for t, a in tags if t == 'input'])

    @patch('crawl.crawler.search_comic', return_value=[])
    def test_search_box_keeps_key_intact(self, mock_search):
        key = 'a" onfocus="alert(1)'
        tags = parse_tags(self.client.get('/search.html', {'key': key}))
        box = next(a for t, a in tags if t == 'input')
        self.assertEqual(box.get('value'), key)
        self.assertNotIn('onfocus', box)

    def test_nav_marks_current_page(self):
        for path in ['/', '/books.html', '/favorite.html', '/login.html']:
            with self.subTest(path=path):
                tags = parse_tags(self.client.get(path))
                current = [a['href'] for t, a in tags if 'aria-current' in a]
                self.assertEqual(current, [path])

    def test_empty_index_explains_itself(self):
        self.assertContains(self.client.get('/'), '目前還沒有漫畫資料')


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
