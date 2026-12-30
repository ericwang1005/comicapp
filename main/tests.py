import json
import os
import re
import subprocess
import sys
import time
from datetime import timedelta
from html.parser import HTMLParser
from io import StringIO
from pathlib import Path
from unittest.mock import Mock, patch
from urllib.parse import urlencode

import requests
from axes.models import AccessAttempt
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.contrib.sessions.models import Session
from django.core.cache import cache
from django.core.management import CommandError, call_command
from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from django.test import Client, TestCase, TransactionTestCase, override_settings
from django.urls import get_resolver, reverse
from django.utils import timezone
from django.utils.html import escape

import crawl.crawler as crawling
from main.models import Comic

BASE_DIR = Path(__file__).resolve().parent.parent
# settings.py 會讀的環境變數；子行程測試要先清掉，結果才不受執行環境影響
SETTINGS_ENV = ('DEBUG', 'SECRET_KEY', 'DATABASE_URL')


class ProxiedHttpsClient(Client):
    """模擬 Render：TLS 在邊緣終結，轉給 gunicorn 的請求帶 X-Forwarded-Proto: https。
    正式環境開了 SECURE_SSL_REDIRECT，不帶這個標頭的請求會被 301 轉到 https。"""

    def __init__(self, *args, **kwargs):
        kwargs.setdefault('HTTP_X_FORWARDED_PROTO', 'https')
        super().__init__(*args, **kwargs)


class LoggedInTestCase(TestCase):
    """全站都要登入才能看；測頁面內容的測試先登入。"""

    client_class = ProxiedHttpsClient

    def setUp(self):
        super().setUp()
        self.client.force_login(get_user_model().objects.create_user('reader'))


class ViewSmokeTests(LoggedInTestCase):
    """基本 smoke test：確認各頁面可正常回應，且首頁已從即時爬蟲抽離為讀 DB。"""

    def test_index_empty_db_returns_200(self):
        """DB 為空時首頁仍正常渲染（不依賴即時爬蟲）。"""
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
        for path in ['/home.html', '/books.html', '/favorite.html']:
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


class SearchViewTests(LoggedInTestCase):
    """搜尋頁的四種情況都要有明確結果，不可 500。爬蟲一律 mock，不連網。"""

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


def fake_response(html):
    resp = Mock()
    resp.text = html
    return resp


def search_item(n, title='海賊王'):
    return (f'<li><div><a href="/manhua-{n}/" title="{title}"><img src="https://example.com/{n}.jpg"></a></div>'
            f'<p class="book-list-info-desc"> 簡介{n} </p></li>')


def list_item(slug, title='海賊王'):
    """第一個連結是封面；來源網站第一頁的網址會多帶 ?from=。"""
    return (f'<li><a href="/{slug}/?from=%2fmanhua-list%2f"><img src="https://example.com/{slug}.jpg"></a>'
            f'<p class="manga-list-2-title"><a href="/{slug}/">{title}</a></p>'
            f'<p class="manga-list-2-tip"><a href="/m1/">最新 第1話</a></p></li>')


@patch('crawl.crawler.requests.get')
class SearchCrawlerTests(TestCase):
    """search_comic：成功回清單、失敗回 None。HTTP 一律 mock，不連網。"""

    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)

    def page(self, *items):
        return fake_response(f'<ul class="book-list">{"".join(items)}</ul>')

    def test_parses_results(self, mock_get):
        mock_get.return_value = self.page(search_item(1))
        self.assertEqual(crawling.search_comic('海賊王'), [
            ['海賊王', 'https://www.manhuaren.com/manhua-1/', '簡介1', 'https://example.com/1.jpg']])
        self.assertTrue(mock_get.call_args.kwargs['timeout'])

    def test_searches_in_simplified_chinese(self, mock_get):
        """來源網站的片名是簡體；沒帶中文語言時還會藏起部分作品。"""
        mock_get.return_value = self.page(search_item(1))
        for key, sent in [('拳願', '拳愿'), ('進擊的巨人', '进击的巨人'), ('拳愿阿修罗', '拳愿阿修罗'),
                          ('ワンピース', 'ワンピース'), ('One Piece 2', 'One Piece 2')]:
            with self.subTest(key):
                crawling.search_comic(key)
                self.assertEqual(mock_get.call_args.kwargs['params']['title'], sent)
                self.assertTrue(mock_get.call_args.kwargs['headers']['Accept-Language'].startswith('zh-TW'))

    def test_empty_list_is_no_result(self, mock_get):
        mock_get.return_value = self.page()
        self.assertEqual(crawling.search_comic('x'), [])

    def test_failures_return_none(self, mock_get):
        bad_status = Mock()
        bad_status.raise_for_status.side_effect = requests.HTTPError('503')
        cases = {
            '連線失敗': {'side_effect': requests.ConnectionError('連不上')},
            'HTTP 錯誤': {'return_value': bad_status},
            '版面改了': {'return_value': fake_response('<p>改版</p>')},
            '每一筆都解析失敗': {'return_value': self.page('<li>壞資料</li>')},
        }
        for name, behaviour in cases.items():
            with self.subTest(name), self.assertLogs('crawl.crawler', 'WARNING'):
                mock_get.reset_mock(return_value=True, side_effect=True)
                mock_get.configure_mock(**behaviour)
                self.assertIsNone(crawling.search_comic('x'))

    def test_one_bad_item_does_not_drop_the_rest(self, mock_get):
        bad_url = search_item(1).replace('/manhua-1/', 'http://[broken')
        mock_get.return_value = self.page('<li>壞資料</li>', bad_url, search_item(2))
        with self.assertLogs('crawl.crawler', 'WARNING'):
            self.assertEqual(len(crawling.search_comic('x')), 1)

    def test_same_key_is_cached_but_other_keys_are_not(self, mock_get):
        mock_get.return_value = self.page(search_item(1))
        first = crawling.search_comic('海賊王 1')
        self.assertEqual(crawling.search_comic('海賊王 1'), first)
        self.assertEqual(mock_get.call_count, 1)
        crawling.search_comic('火影')
        self.assertEqual(mock_get.call_count, 2)

    def test_cache_expires_after_ten_minutes(self, mock_get):
        mock_get.return_value = self.page(search_item(1))
        start = time.time()
        for seconds, expected_requests in [(0, 1), (599, 1), (601, 2)]:
            with patch('time.time', return_value=start + seconds):
                crawling.search_comic('x')
            self.assertEqual(mock_get.call_count, expected_requests, f'{seconds} 秒')

    def test_failure_is_not_cached(self, mock_get):
        mock_get.side_effect = requests.ConnectionError('連不上')
        with self.assertLogs('crawl.crawler', 'WARNING'):
            self.assertIsNone(crawling.search_comic('x'))
        mock_get.side_effect = None
        mock_get.return_value = self.page(search_item(1))
        self.assertEqual(len(crawling.search_comic('x')), 1)


@patch('crawl.crawler.time.sleep')
@patch('crawl.crawler.requests.get')
class FetchComicsTests(TestCase):
    """fetch_comics：逐頁抓清單寫進資料庫。章節檢查另外測，這裡不連網。"""

    def setUp(self):
        super().setUp()
        patcher = patch('crawl.crawler.comic_statuses', return_value={})
        patcher.start()
        self.addCleanup(patcher.stop)

    def page(self, *items):
        return fake_response(f'<ul class="manga-list-2">{"".join(items)}</ul>')

    def run_command(self):
        out = StringIO()
        call_command('fetch_comics', stdout=out)
        return out.getvalue()

    def test_saves_all_pages_with_clean_unique_urls(self, mock_get, mock_sleep):
        # 每頁都重複出現 manhua-same：抓取途中清單順序變動時會發生
        mock_get.side_effect = [self.page(list_item(f'manhua-{n}'), list_item('manhua-same'))
                                for n in range(crawling.LIST_PAGES)]
        self.run_command()
        self.assertEqual(Comic.objects.count(), crawling.LIST_PAGES + 1)
        self.assertFalse(Comic.objects.filter(comic_url__contains='?').exists())
        comic = Comic.objects.get(comic_url='https://www.manhuaren.com/manhua-0/')
        self.assertEqual((comic.title, comic.new_update, comic.img_url),
                         ('海賊王', '最新 第1話', 'https://example.com/manhua-0.jpg'))
        urls = [c.args[0] for c in mock_get.call_args_list]
        self.assertEqual(len(set(urls)), crawling.LIST_PAGES)

    def test_second_run_updates_instead_of_duplicating(self, mock_get, mock_sleep):
        for title in ('舊名', '新名'):
            mock_get.side_effect = [self.page(list_item('manhua-1', title))] * crawling.LIST_PAGES
            self.run_command()
        self.assertEqual(Comic.objects.get().title, '新名')

    def test_any_page_failure_makes_command_fail(self, mock_get, mock_sleep):
        """例外要往外丟，build.sh 靠指令失敗來印警告；資料庫不可只寫一半。"""
        for name, second_page, error in [
            ('連線失敗', requests.ConnectionError('連不上'), requests.ConnectionError),
            ('版面改了', fake_response('<p>改版</p>'), ValueError),
        ]:
            with self.subTest(name):
                mock_get.side_effect = [self.page(list_item('manhua-1')), second_page] + \
                    [self.page(list_item('manhua-3'))] * crawling.LIST_PAGES
                with self.assertRaises(error):
                    self.run_command()
                self.assertEqual(Comic.objects.count(), 0)

    def test_empty_list_makes_command_fail(self, mock_get, mock_sleep):
        """清單全空代表來源網站有問題；當成成功的話，每日更新壞了也不會有人發現。"""
        mock_get.side_effect = [self.page()] * crawling.LIST_PAGES
        with self.assertRaises(CommandError):
            self.run_command()

    def test_write_error_leaves_nothing_half_written(self, mock_get, mock_sleep):
        rows = [[f'漫畫{i}', '第1話', f'https://www.manhuaren.com/m{i}/', 'https://example.com/a.jpg'] for i in (1, 2)]
        save = Comic.objects.update_or_create
        with patch('crawl.crawler.quick_pick_comic', return_value=rows), \
                patch.object(Comic.objects, 'update_or_create', side_effect=lambda **kw: (
                    save(**kw) if kw['defaults']['title'] == '漫畫1' else 1 / 0)):
            with self.assertRaises(ZeroDivisionError):
                self.run_command()
        self.assertEqual(Comic.objects.count(), 0)


def detail_page(latest='/m9/', items='<li><a class="chapteritem" href="/m1/">第1話</a></li>'):
    title = f'<a class="detail-list-title-2" href="{latest}">第9話</a>' if latest else ''
    return f'<p class="detail-main-info-title">漫畫</p>{title}<ul>{items}</ul>'


@patch('crawl.crawler.time.sleep')
@patch('crawl.crawler.requests.get')
class ComicStatusTests(TestCase):
    """comic_status：看作品頁與最新話，判斷能不能看。"""

    URL = 'https://www.manhuaren.com/manhua-1/'

    def test_status_from_pages(self, mock_get, mock_sleep):
        for expected, pages in [
            ('ok', [detail_page(), 'var newImgs=[]']),
            ('paid', [detail_page(), '<p>需付费后阅读</p>']),
            ('empty', [detail_page(latest='', items='')]),
            # 以下都不能當成沒有章節，否則會誤藏
            (None, ['<p>請完成驗證</p>']),
            (None, [detail_page(latest='')]),
            (None, [detail_page(), '<p>不認得的頁面</p>']),
        ]:
            with self.subTest(expected=expected, pages=pages):
                mock_get.reset_mock()
                mock_get.side_effect = [fake_response(p) for p in pages]
                self.assertEqual(crawling.comic_status(self.URL), expected)
                self.assertEqual([c.args[0] for c in mock_get.call_args_list],
                                 [self.URL, 'https://www.manhuaren.com/m9/'][:len(pages)])
                for call in mock_get.call_args_list:
                    self.assertTrue(call.kwargs['headers']['Accept-Language'].startswith('zh-TW'))
                    self.assertTrue(call.kwargs['timeout'])

    def test_connection_or_http_error_is_unknown(self, mock_get, mock_sleep):
        broken = fake_response(detail_page(latest='', items=''))
        broken.raise_for_status.side_effect = requests.HTTPError('503')
        for effect in (requests.ConnectionError('連不上'), [broken]):
            with self.subTest(effect=effect):
                mock_get.side_effect = effect
                self.assertIsNone(crawling.comic_status(self.URL))

    def test_unknown_is_left_out(self, mock_get, mock_sleep):
        with patch('crawl.crawler.comic_status', side_effect={'a': 'ok', 'b': None, 'c': 'empty'}.get):
            self.assertEqual(crawling.comic_statuses(['a', 'b', 'c']), {'a': 'ok', 'c': 'empty'})

    def test_stops_when_time_is_up(self, mock_get, mock_sleep):
        with patch('crawl.crawler.CHECK_SECONDS', 0), patch('crawl.crawler.comic_status') as check:
            self.assertEqual(crawling.comic_statuses(['a', 'b']), {})
        check.assert_not_called()


class UpdateStatusTests(TestCase):
    """fetch_comics 存好清單後，依檢查結果更新 status。"""

    def run_command(self, statuses, count=20):
        rows = [[str(i), '第1話', f'https://example.com/{i}/', ''] for i in range(count)]
        out, err = StringIO(), StringIO()
        with patch('crawl.crawler.quick_pick_comic', return_value=rows), \
                patch('crawl.crawler.comic_statuses',
                      return_value={f'https://example.com/{i}/': s for i, s in statuses.items()}) as check:
            call_command('fetch_comics', stdout=out, stderr=err)
        self.checked_urls = check.call_args.args[0]
        return out.getvalue(), err.getvalue()

    def status(self, *titles):
        return [Comic.objects.get(title=t).status for t in titles]

    def test_saves_status_and_keeps_old_one_when_unknown(self):
        out, err = self.run_command({0: 'empty', 1: 'paid', 2: 'ok'})
        self.assertEqual(self.status('0', '1', '2', '3'), ['empty', 'paid', 'ok', 'ok'])
        self.assertIn('隱藏 1 部、最新話需付費 1 部、這次無法確認 17 部', out)
        self.assertEqual(err, '')
        self.run_command({0: 'ok'})  # 0 恢復了；1 這次無法確認
        self.assertEqual(self.status('0', '1'), ['ok', 'paid'])

    def test_too_many_empty_is_not_trusted(self):
        self.run_command({0: 'empty', 1: 'empty'})
        self.assertEqual(self.status('0', '1'), ['empty', 'empty'])  # 剛好 10% 還可以相信
        out, err = self.run_command({**{i: 'empty' for i in range(5, 8)}, 9: 'paid'})
        self.assertEqual(self.status('0', '5', '6', '7', '9'), ['empty', 'ok', 'ok', 'ok', 'paid'])
        self.assertIn('WARNING', err)
        self.assertIn('隱藏 2 部、最新話需付費 1 部、這次無法確認 16 部', out)

    def test_already_hidden_comics_do_not_count_as_new(self):
        self.run_command({0: 'empty', 1: 'empty'})
        _, err = self.run_command({i: 'empty' for i in range(4)})
        self.assertEqual(self.status('0', '1', '2', '3'), ['empty'] * 4)
        self.assertEqual(err, '')

    def test_one_empty_is_trusted_in_a_short_list(self):
        self.run_command({0: 'empty'}, count=5)
        self.assertEqual(self.status('0'), ['empty'])

    def test_comics_no_longer_listed_are_still_checked(self):
        for title, status in (('舊1', 'ok'), ('舊2', 'empty')):
            Comic.objects.create(title=title, comic_url=f'https://example.com/{title}/', status=status)
        self.run_command({'舊1': 'empty', '舊2': 'ok'})
        self.assertEqual(self.status('舊1', '舊2'), ['empty', 'ok'])
        urls = self.checked_urls
        self.assertEqual(len(urls), 22)
        self.assertEqual(set(urls[-2:]), {'https://example.com/舊1/', 'https://example.com/舊2/'})

    def test_order_does_not_change(self):
        self.run_command({})
        before = list(Comic.objects.values_list('title', 'fetched_at'))
        with patch('crawl.crawler.comic_statuses', return_value={'https://example.com/5/': 'paid'}):
            from main.management.commands.fetch_comics import Command
            Command(stdout=StringIO()).update_statuses()
        self.assertEqual(list(Comic.objects.values_list('title', 'fetched_at')), before)

    def test_list_is_saved_even_if_check_crashes(self):
        with patch('crawl.crawler.quick_pick_comic', return_value=[['a', '第1話', 'https://example.com/a/', '']]), \
                patch('crawl.crawler.comic_statuses', side_effect=RuntimeError):
            with self.assertRaises(RuntimeError):
                call_command('fetch_comics', stdout=StringIO())
        self.assertEqual(Comic.objects.count(), 1)


class StatusDisplayTests(LoggedInTestCase):
    def setUp(self):
        super().setUp()
        for status in Comic.Status:
            comic = Comic.objects.create(title=f'作品-{status}', new_update='第1話', status=status,
                                         comic_url=f'https://example.com/{status}/')
            get_user_model().objects.get(username='reader').favorites.create(url=comic.comic_url, title=comic.title)

    def test_index_hides_empty_and_marks_paid(self):
        resp = self.client.get('/')
        self.assertContains(resp, '作品-ok')
        self.assertContains(resp, '作品-paid')
        self.assertNotContains(resp, '作品-empty')
        self.assertContains(resp, '共 2 部')
        self.assertContains(resp, 'class="comic-note"', count=1)
        self.assertContains(resp, '最新話需付費', count=1)

    def test_favorites_keep_everything_with_notes(self):
        resp = self.client.get('/favorite.html')
        for text in ('作品-ok', '作品-paid', '作品-empty'):
            self.assertContains(resp, text)
        self.assertContains(resp, 'class="comic-note"', count=2)
        self.assertContains(resp, '最新話需付費', count=1)
        self.assertContains(resp, '來源已沒有章節', count=1)


class NormalizeComicUrlMigrationTests(TransactionTestCase):
    """0002：去掉網址的 ?from=，已有乾淨網址的那筆就合併。"""

    def migrate(self, name):
        executor = MigrationExecutor(connection)
        executor.migrate([('main', name)])
        return executor.loader.project_state([('main', name)]).apps.get_model('main', 'Comic')

    def test_urls_are_cleaned_and_merged(self):
        self.addCleanup(call_command, 'migrate', verbosity=0)
        OldComic = self.migrate('0001_initial')
        base = 'https://www.manhuaren.com/'
        for title, url in [('a', 'manhua-a/?from=%2fmanhua-list%2f'), ('b', 'manhua-b/'),
                           ('b舊', 'manhua-b/?from=%2fmanhua-list%2f'), ('c', 'manhua-c/')]:
            OldComic.objects.create(title=title, comic_url=base + url)
        fetched_at = OldComic.objects.get(title='a').fetched_at
        NewComic = self.migrate('0002_normalize_comic_url')
        self.assertEqual(sorted(NewComic.objects.values_list('title', 'comic_url')),
                         [(t, f'{base}manhua-{t}/') for t in 'abc'])
        self.assertEqual(NewComic.objects.get(title='a').fetched_at, fetched_at)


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


class TemplateAttributeTests(LoggedInTestCase):
    """爬來的資料放進 HTML 屬性時要有引號：含空白的值不可被截斷或變成新屬性。"""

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


class CardTextTests(LoggedInTestCase):
    """卡片上爬來的話數與簡介要顯示，而且要跳脫。"""

    def test_new_update_is_shown_escaped(self):
        Comic.objects.create(title='t', new_update='<i>第1話</i>',
                             comic_url='https://example.com/1', img_url='https://example.com/1.jpg')
        self.assertContains(self.client.get('/'), '&lt;i&gt;第1話&lt;/i&gt;')

    @patch('crawl.crawler.search_comic',
           return_value=[['t', 'https://example.com/1', '<i>簡介</i>', 'https://example.com/1.jpg']])
    def test_info_is_shown_escaped(self, mock_search):
        self.assertContains(self.client.get('/search.html', {'key': 'x'}),
                            '&lt;i&gt;簡介&lt;/i&gt;')


class NavSearchFormTests(LoggedInTestCase):
    """每個有導覽列的頁面，搜尋框都要能送到搜尋頁，且不把 CSRF token 帶進網址。"""

    def test_search_form_works_on_every_page(self):
        for path in ['/', '/home.html', '/books.html', '/favorite.html', '/search.html']:
            with self.subTest(path=path):
                resp = self.client.get(path)
                tags = parse_tags(resp)
                starts = [i for i, (t, a) in enumerate(tags) if t == 'form' and a.get('role') == 'search']
                self.assertEqual(len(starts), 1)
                form = tags[starts[0]][1]
                self.assertEqual(form.get('action'), '/search.html')
                self.assertEqual(form.get('method'), 'get')
                # 整個表單只能有 key 一個欄位：多了 CSRF token 就會被帶進網址
                html = resp.content.decode()
                start = html.index('<form name="search"')
                self.assertEqual(re.findall(r'<input[^>]* name="([^"]*)"', html[start:html.index('</form>', start)]),
                                 ['key'])


class LayoutTests(LoggedInTestCase):
    def test_login_form_posts_so_password_stays_out_of_url(self):
        self.client.logout()
        tags = parse_tags(self.client.get('/login.html'))
        form = next(a for t, a in tags if t == 'form' and a.get('class') == 'login-form')
        self.assertEqual(form.get('method'), 'post')
        self.assertIn('csrfmiddlewaretoken', [a.get('name') for t, a in tags if t == 'input'])

    @patch('crawl.crawler.search_comic', return_value=[])
    def test_search_box_keeps_key_intact(self, mock_search):
        key = 'a" onfocus="alert(1)'
        tags = parse_tags(self.client.get('/search.html', {'key': key}))
        box = next(a for t, a in tags if t == 'input' and a.get('name') == 'key')
        self.assertEqual(box.get('value'), key)
        self.assertNotIn('onfocus', box)

    def test_nav_marks_current_page(self):
        for path in ['/', '/books.html', '/favorite.html', '/login.html']:
            if path == '/login.html':
                self.client.logout()
            with self.subTest(path=path):
                tags = parse_tags(self.client.get(path))
                current = [a['href'] for t, a in tags if a.get('aria-current') == 'page']
                self.assertEqual(current, [path])

    def test_empty_index_explains_itself(self):
        self.assertContains(self.client.get('/'), '目前還沒有漫畫資料')


# 正式的密碼雜湊刻意很慢，測試用快的就好
@override_settings(PASSWORD_HASHERS=['django.contrib.auth.hashers.MD5PasswordHasher'])
class LoginTests(TestCase):
    """登入、登出。帳號只能由管理員在後台建立，網站上沒有註冊入口。"""

    client_class = ProxiedHttpsClient
    PASSWORD = 'correct-horse-9'

    @classmethod
    def setUpTestData(cls):
        cls.user = get_user_model().objects.create_user('eric', password=cls.PASSWORD)

    def login(self, **data):
        return self.client.post('/login.html', {'username': 'eric', 'password': self.PASSWORD, **data})

    def assert_logged_in(self, expected):
        self.assertEqual('_auth_user_id' in self.client.session, expected)

    def test_login_then_logout(self):
        self.assertRedirects(self.login(), '/', fetch_redirect_response=False)
        self.assert_logged_in(True)
        self.assertRedirects(self.client.post('/logout/'), '/', fetch_redirect_response=False)
        self.assert_logged_in(False)

    def test_wrong_credentials_give_same_message_and_never_echo_password(self):
        get_user_model().objects.create_user('inactive', password=self.PASSWORD, is_active=False)
        errors = set()
        for data in ({'password': 'wrong-pass-1'}, {'username': 'nobody', 'password': 'wrong-pass-1'},
                     {'username': 'inactive'}):
            with self.subTest(data=data):
                resp = self.login(**data)
                self.assertEqual(resp.status_code, 200)
                self.assert_logged_in(False)
                self.assertContains(resp, 'role="alert"')
                self.assertNotContains(resp, data.get('password', self.PASSWORD))
                errors.add(str(resp.context['form'].non_field_errors()))
        # 訊息不同的話，外人就能試出哪些帳號存在
        self.assertEqual(len(errors), 1)

    def test_username_is_kept_and_escaped_after_failure(self):
        name = '"><b>eric'
        resp = self.login(username=name, password='wrong')
        box = next(a for t, a in parse_tags(resp) if t == 'input' and a.get('name') == 'username')
        self.assertEqual(box['value'], name)
        self.assertNotContains(resp, '<b>eric')

    def test_next_only_redirects_within_this_site(self):
        for target, expected in [('/favorite.html', '/favorite.html'), ('https://evil.example/', '/'),
                                 ('//evil.example/', '/'), ('javascript:alert(1)', '/')]:
            with self.subTest(target=target):
                form = parse_tags(self.client.get('/login.html', {'next': target}))
                hidden = next(a for t, a in form if t == 'input' and a.get('name') == 'next')
                self.assertRedirects(self.login(next=target), expected, fetch_redirect_response=False)
                self.assertEqual(hidden['value'], target if expected == target else '')
                self.client.logout()

    def test_logout_requires_post(self):
        """用 GET 登出的話，別的網站放一張圖片就能把人登出。"""
        self.login()
        for path in ('/logout/', '/admin/logout/'):
            with self.subTest(path=path):
                self.assertRedirects(self.client.get(path), '/')
                self.assert_logged_in(True)

    def test_login_and_logout_require_csrf_token(self):
        client = ProxiedHttpsClient(enforce_csrf_checks=True)
        client.force_login(self.user)
        for path in ('/login.html', '/logout/'):
            with self.subTest(path=path):
                self.assertEqual(client.post(path).status_code, 403)

    def test_blank_username_shows_message(self):
        self.assertContains(self.login(username='   '), 'role="alert"')

    def test_rendered_forms_can_be_submitted(self):
        """其他測試直接 POST；這裡確認畫面上的表單真的送得出去。"""
        def form_parts(path, action):
            tags = parse_tags(self.client.get(path))
            start = next(i for i, (t, a) in enumerate(tags)
                         if t == 'form' and a.get('action') == action and a.get('method') == 'post')
            end = next(i for i in range(start, len(tags)) if tags[i][0] == 'button')
            fields = {a['name']: a.get('type') for t, a in tags[start:end] if t == 'input'}
            return fields, tags[end][1].get('type')
        self.assertEqual(form_parts('/login.html', None), (
            {'csrfmiddlewaretoken': 'hidden', 'next': 'hidden', 'username': 'text', 'password': 'password'},
            'submit'))
        self.login()
        self.assertEqual(form_parts('/', '/logout/'), ({'csrfmiddlewaretoken': 'hidden'}, 'submit'))

    def test_username_in_nav_is_escaped(self):
        self.client.force_login(get_user_model().objects.create_user('"><b>x'))
        self.assertNotContains(self.client.get('/'), '<b>x')

    def test_no_registration_page(self):
        for path in ('/register/', '/signup/', '/register.html', '/accounts/signup/'):
            with self.subTest(path=path):
                self.assertEqual(self.client.get(path).status_code, 404)

    def test_nav_shows_login_or_logout(self):
        def nav(path):
            tags = parse_tags(self.client.get(path))
            return ([a['href'] for t, a in tags if t == 'a' and 'login' in a.get('href', '')],
                    [a['method'] for t, a in tags if t == 'form' and a.get('action') == '/logout/'])
        self.assertEqual(nav('/login.html'), (['/login.html'], []))
        self.login()
        for path in ('/', '/books.html', '/favorite.html', '/search.html', '/reader/'):
            with self.subTest(path=path):
                self.assertEqual(nav(path), ([], ['post']))

    def test_login_never_returns_to_logout(self):
        """另一個分頁已登出、這頁再按登出時，會帶著 next=/logout/ 來登入。"""
        resp = self.client.post('/logout/')
        self.assertIn('next=/logout/', resp['Location'])
        for target in ('/logout/', '/logout', 'logout', '/log%6Fut/', '/admin/logout/'):
            with self.subTest(target=target):
                self.login(next=target)
                resp = self.client.get(target if target[0] == '/' else '/' + target, follow=True)
                self.assertEqual(resp.redirect_chain[-1][0], '/')
                self.assertEqual(resp.status_code, 200)
                self.assert_logged_in(True)
                self.client.logout()

    def test_logged_in_user_skips_login_page(self):
        self.login()
        # next 指回登入頁自己時，不可無限轉址或回 500
        for target in ('', '/login.html', '/login.html?a=1', '#', '#x', '?next=%23x', '/./login.html'):
            params = {'next': target}
            with self.subTest(params=params):
                self.assertRedirects(self.client.get('/login.html', params), '/',
                                     fetch_redirect_response=False)


def site_views(patterns=None, prefix=''):
    """列出網站所有網址與 view（不含 admin，它有自己的登入檢查）。"""
    for p in get_resolver().url_patterns if patterns is None else patterns:
        path = prefix + str(p.pattern)
        if getattr(p, 'app_name', None) == 'admin':
            continue
        if hasattr(p, 'url_patterns'):
            yield from site_views(p.url_patterns, path)
        else:
            yield path, p.callback


class LoginRequiredTests(TestCase):
    """網站只給自己用：除了登入頁，沒登入什麼都看不到。"""

    client_class = ProxiedHttpsClient

    def test_only_login_page_is_public(self):
        public = [path for path, view in site_views() if not getattr(view, 'login_required', True)]
        self.assertEqual(public, ['login.html'])
        self.assertEqual(self.client.get('/login.html').status_code, 200)
        self.assertEqual(self.client.get('/admin/login/').status_code, 200)

    @patch('crawl.crawler.search_comic')
    def test_anonymous_is_sent_to_login_and_never_crawls(self, mock_search):
        for path in ('/', '/home.html', '/books.html', '/favorite.html', '/search.html?key=x',
                     '/reader/', '/reader/demo/1/', '/reader/demo/1/1.svg'):
            with self.subTest(path=path):
                resp = self.client.get(path)
                self.assertRedirects(resp, '/login.html?' + urlencode({'next': path}, safe='/'),
                                     fetch_redirect_response=False)
        mock_search.assert_not_called()

    def test_login_returns_to_requested_page(self):
        get_user_model().objects.create_user('eric', password='correct-horse-9')
        login_url = self.client.get('/reader/demo/1/')['Location']
        hidden = next(a for t, a in parse_tags(self.client.get(login_url)) if a.get('name') == 'next')
        resp = self.client.post('/login.html', {
            'username': 'eric', 'password': 'correct-horse-9', 'next': hidden['value']})
        self.assertRedirects(resp, '/reader/demo/1/')

    def test_visitors_never_create_sessions(self):
        """假的 cookie 亂打網址，不可在資料庫留下空的 session。"""
        for path in ('/', '/login.html', '/favicon.ico', '/nope', '/reader'):
            with self.subTest(path=path):
                self.client.cookies['sessionid'] = 'x' * 32
                self.client.get(path)
                self.assertEqual(Session.objects.count(), 0)

    def test_session_is_written_once_a_day(self):
        self.client.force_login(get_user_model().objects.create_user('eric'))
        self.assertIn('sessionid', self.client.get('/books.html').cookies)
        self.assertNotIn('sessionid', self.client.get('/books.html').cookies)

    def test_login_lasts_90_days_from_last_visit(self):
        days = 24 * 60 * 60
        self.client.force_login(get_user_model().objects.create_user('eric'))
        start = timezone.now()
        # 每次造訪都重新計算 90 天；超過 90 天沒來才要重新登入
        for day, status in [(0, 200), (89, 200), (178, 200), (269, 302)]:
            with self.subTest(day=day), patch('django.utils.timezone.now',
                                              return_value=start + timedelta(days=day)):
                resp = self.client.get('/books.html')
                self.assertEqual(resp.status_code, status)
                if status == 200:
                    self.assertEqual(resp.cookies['sessionid']['max-age'], 90 * days)


@override_settings(PASSWORD_HASHERS=['django.contrib.auth.hashers.MD5PasswordHasher'])
class LoginLockoutTests(TestCase):
    """同一帳號連續錯 10 次鎖 15 分鐘，可在後台解除。"""

    client_class = ProxiedHttpsClient
    PASSWORD = 'correct-horse-9'

    @classmethod
    def setUpTestData(cls):
        User = get_user_model()
        cls.user = User.objects.create_user('eric', password=cls.PASSWORD)
        cls.admin = User.objects.create_superuser('boss', password=cls.PASSWORD)

    def login(self, password, username='eric', path='/login.html', **extra):
        return self.client.post(path, {'username': username, 'password': password}, **extra)

    def fail(self, times, **kwargs):
        for _ in range(times):
            resp = self.login('wrong', **kwargs)
        return resp

    def assert_locked(self, resp):
        self.assertContains(resp, '請 15 分鐘後再試', status_code=429)
        self.assertNotIn('_auth_user_id', self.client.session)

    def test_ninth_failure_is_allowed_and_success_resets_count(self):
        for _ in range(2):
            self.assertEqual(self.fail(9).status_code, 200)
            self.assertEqual(self.login(self.PASSWORD).status_code, 302)
            self.client.logout()

    def test_tenth_failure_locks_even_with_correct_password(self):
        self.assert_locked(self.fail(10))
        self.assert_locked(self.login(self.PASSWORD))

    def test_changing_ip_browser_or_login_page_does_not_help(self):
        self.fail(4, REMOTE_ADDR='10.0.0.1')
        self.fail(3, HTTP_USER_AGENT='other', HTTP_X_FORWARDED_FOR='1.2.3.4')
        self.fail(3, path='/admin/login/')
        self.assert_locked(self.login(self.PASSWORD))
        self.assert_locked(self.login(self.PASSWORD, path='/admin/login/'))

    def test_unknown_username_locks_the_same_way(self):
        self.assert_locked(self.fail(10, username='nobody'))

    def test_other_accounts_and_existing_sessions_are_not_affected(self):
        signed_in = ProxiedHttpsClient()
        signed_in.force_login(self.user)
        self.fail(10)
        self.assertEqual(signed_in.get('/').status_code, 200)
        self.assertEqual(self.login(self.PASSWORD, username='boss').status_code, 302)

    def age_attempts(self, minutes):
        for attempt in AccessAttempt.objects.all():
            attempt.attempt_time -= timedelta(minutes=minutes)
            attempt.save()

    def test_unlocks_after_15_minutes_even_if_guessing_continues(self):
        self.fail(10)
        self.age_attempts(14)
        self.assert_locked(self.fail(3))
        self.age_attempts(2)
        self.assertEqual(self.login(self.PASSWORD).status_code, 302)

    def test_admin_can_unlock(self):
        self.fail(5)
        self.fail(5, HTTP_USER_AGENT='other')
        self.fail(10, username='nobody')
        admin = ProxiedHttpsClient()
        admin.force_login(self.admin)
        url = reverse('admin:axes_accessattempt_changelist')
        self.assertContains(admin.get(url), '解除鎖定')
        # 同一帳號有兩筆紀錄，只勾一筆也要整個帳號解鎖
        admin.post(url, {'action': 'unlock', '_selected_action': [
            AccessAttempt.objects.filter(username='eric').first().pk]})
        self.assertFalse(AccessAttempt.objects.filter(username='eric').exists())
        self.assertEqual(self.login(self.PASSWORD).status_code, 302)
        self.client.logout()
        self.assert_locked(self.login('wrong', username='nobody'))

    def test_only_staff_with_delete_permission_can_unlock(self):
        self.fail(10)
        attempt = AccessAttempt.objects.get()
        url = reverse('admin:axes_accessattempt_changelist')
        staff = get_user_model().objects.create_user('staff', is_staff=True)
        client = ProxiedHttpsClient()
        for codename, unlocked in [('view_accessattempt', False), ('delete_accessattempt', True)]:
            staff.user_permissions.add(Permission.objects.get(codename=codename))
            client.force_login(staff)
            with self.subTest(codename=codename):
                client.post(url, {'action': 'unlock', '_selected_action': [attempt.pk]})
                self.assertEqual(AccessAttempt.objects.exists(), not unlocked)

    def test_attempts_cannot_be_edited_by_hand(self):
        self.fail(1)
        admin = ProxiedHttpsClient()
        admin.force_login(self.admin)
        pk = AccessAttempt.objects.get().pk
        for name, args in [('add', []), ('change', [pk]), ('delete', [pk])]:
            with self.subTest(name=name):
                resp = admin.post(reverse(f'admin:axes_accessattempt_{name}', args=args), {'post': 'yes'})
                self.assertEqual(resp.status_code, 403)

    def test_password_is_not_stored(self):
        self.login('my-secret-guess')
        attempt = AccessAttempt.objects.get()
        self.assertNotIn('my-secret-guess', str(vars(attempt)))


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
        resp = self.client.get('/login.html', HTTP_X_FORWARDED_PROTO='https')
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
        env = {k: v for k, v in os.environ.items() if k not in SETTINGS_ENV}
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
        env = {k: v for k, v in os.environ.items() if k not in SETTINGS_ENV}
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


class DatabaseSettingsTests(TestCase):
    """DATABASE_URL 決定用哪個資料庫。用子行程載入 settings，只看設定、不連線。"""

    PROBE = (
        'import json; from comicapp import settings; '
        'print(json.dumps(settings.DATABASES["default"], default=str))'
    )
    URL = 'postgresql://eric:p%40ss@db.example.com/comic?sslmode=require&channel_binding=require'

    def run_probe(self, **env_overrides):
        env = {k: v for k, v in os.environ.items() if k not in SETTINGS_ENV}
        env.update(env_overrides, DEBUG='True', PYTHONDONTWRITEBYTECODE='1')
        return subprocess.run([sys.executable, '-c', self.PROBE], cwd=BASE_DIR,
                              env=env, capture_output=True, text=True)

    def test_defaults_to_sqlite(self):
        for env in ({}, {'DATABASE_URL': ''}, {'DATABASE_URL': ' \n'}):
            with self.subTest(env=env):
                r = self.run_probe(**env)
                self.assertEqual(r.returncode, 0, r.stderr)
                db = json.loads(r.stdout)
                self.assertEqual(db['ENGINE'], 'django.db.backends.sqlite3')
                self.assertEqual(db['NAME'], str(BASE_DIR / 'db.sqlite3'))

    def test_database_url_selects_postgres(self):
        r = self.run_probe(DATABASE_URL=self.URL)
        self.assertEqual(r.returncode, 0, r.stderr)
        db = json.loads(r.stdout)
        self.assertEqual(
            [db[k] for k in ('ENGINE', 'NAME', 'USER', 'PASSWORD', 'HOST')],
            ['django.db.backends.postgresql', 'comic', 'eric', 'p@ss', 'db.example.com'])
        self.assertEqual(db['OPTIONS'], {
            'sslmode': 'require', 'channel_binding': 'require', 'connect_timeout': 10})
        self.assertEqual(db['CONN_MAX_AGE'], 60)
        self.assertTrue(db['CONN_HEALTH_CHECKS'])
        self.assertTrue(db['DISABLE_SERVER_SIDE_CURSORS'])

    def test_options_in_url_are_not_overridden(self):
        r = self.run_probe(DATABASE_URL='postgresql://eric:x@db.example.com/comic?sslmode=verify-full&connect_timeout=30')
        options = json.loads(r.stdout)['OPTIONS']
        self.assertEqual(options['sslmode'], 'verify-full')
        self.assertEqual(int(options['connect_timeout']), 30)

    def test_url_is_not_exposed_as_a_setting(self):
        """大寫的模組變數會成為 Django 設定，除錯頁與 diffsettings 會把它原樣印出來。"""
        env = {k: v for k, v in os.environ.items() if k not in SETTINGS_ENV}
        env.update(DEBUG='True', DATABASE_URL=self.URL, PYTHONDONTWRITEBYTECODE='1')
        r = subprocess.run(
            [sys.executable, '-c', 'from comicapp import settings; '
             'print({k: v for k, v in vars(settings).items() if k.isupper() and k != "DATABASES"})'],
            cwd=BASE_DIR, env=env, capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertNotIn('db.example.com', r.stdout)

    def test_extra_pasted_text_is_rejected_without_leaking_password(self):
        """多貼的內容會併進參數或資料庫名稱，連線出錯時連同密碼印進 log（GitHub 的紀錄是公開的）。"""
        password = 'npg_s3cretpw9ZxQ'
        base = f'postgresql://eric:{password}@db.example.com/comic'
        full = base + '?sslmode=require&channel_binding=require'
        cases = [url + sep + extra
                 for url in (base, base + '?sslmode=require', full)
                 for sep in ('', '\n', '&')
                 for extra in (password, f'postgresql://eric:{password}', full)]
        cases += [f'{base}?{password}=1', f'{base}?sslmode=require&options={password}',
                  f'{base}?connect_timeout={password}', f'{full}#{password}']
        for url in cases:
            with self.subTest(url=url):
                r = self.run_probe(DATABASE_URL=url)
                self.assertNotEqual(r.returncode, 0)
                self.assertIn('DATABASE_URL 格式不正確', r.stderr)
                self.assertNotIn('s3cretpw', r.stdout + r.stderr)

    def test_simple_local_url_is_accepted(self):
        """本機常見的帳號、密碼、資料庫同名，不可誤擋。"""
        r = self.run_probe(DATABASE_URL='postgresql://postgres:postgres@localhost:5432/postgres')
        self.assertEqual(r.returncode, 0, r.stderr)

    def test_malformed_url_refuses_to_start_without_leaking_password(self):
        """填錯時要直接失敗，不可默默退回 SQLite；錯誤訊息也不可印出密碼。"""
        for url in (
            'postgress://eric:hunter2@db.example.com/comic',
            'eric:hunter2@db.example.com/comic',
            'postgresql://eric:hunter2@db.example.com:abc/comic',
            # 以下幾種函式庫會當成合法，把帳密當成資料庫名稱，之後 migrate 出錯時就印出來
            'postgresql:/eric:hunter2@db.example.com/comic',
            'postgresql:eric:hunter2@db.example.com/comic',
            'postgresql:///eric:hunter2@db.example.com/comic',
            'postgresql://postgresql://eric:hunter2@db.example.com/comic',
            'postgresql://eric:123/hunter2@db.example.com/comic',
            'postgresql://eric:hunter2@db.example.com/',
            'sqlite://',
        ):
            with self.subTest(url=url):
                r = self.run_probe(DATABASE_URL=url)
                self.assertNotEqual(r.returncode, 0)
                self.assertIn('DATABASE_URL 格式不正確', r.stderr)
                self.assertNotIn('hunter2', r.stderr + r.stdout)
