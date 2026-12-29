from io import StringIO
from unittest.mock import patch
from urllib.parse import quote

import requests
from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.test import TestCase

import crawl.crawler as crawling
from main.models import Comic, Favorite
from main.tests import LoggedInTestCase, ProxiedHttpsClient, detail_page, fake_response, parse_tags

BASE = 'https://www.manhuaren.com/manhua-'


@patch('crawl.crawler.time.sleep')
@patch('crawl.crawler.requests.get')
class LatestChapterTests(TestCase):
    def test_reads_number_and_name(self, mock_get, mock_sleep):
        mock_get.return_value = fake_response(detail_page(latest='/m1874082/'))
        self.assertEqual(crawling.latest_chapter(BASE + 'a/'), (1874082, '第9話'))
        self.assertEqual(mock_get.call_count, 1)  # 只看作品頁，不用打開最新話

    def test_unknown_is_none(self, mock_get, mock_sleep):
        for page in ('<p>請完成驗證</p>', detail_page(latest='', items=''), detail_page(latest='/other/'),
                     detail_page().replace('第9話', ' ')):
            with self.subTest(page=page):
                mock_get.side_effect = [fake_response(page)]
                self.assertIsNone(crawling.latest_chapter(BASE + 'a/'))
        mock_get.side_effect = requests.ConnectionError('連不上')
        self.assertIsNone(crawling.latest_chapter(BASE + 'a/'))

    def test_many_leaves_out_unknown_and_stops_when_time_is_up(self, mock_get, mock_sleep):
        with patch('crawl.crawler.latest_chapter', side_effect={'a': (1, 'x'), 'b': None}.get) as check:
            self.assertEqual(crawling.latest_chapters(['a', 'b']), {'a': (1, 'x')})
            check.reset_mock()
            with patch('crawl.crawler.FAVORITE_SECONDS', 0):
                self.assertEqual(crawling.latest_chapters(['a']), {})
            check.assert_not_called()


class UpdateFavoritesTests(TestCase):
    """fetch_comics 每天檢查收藏的漫畫有沒有新話。"""

    def setUp(self):
        self.user = get_user_model().objects.create_user('reader')
        self.add('a')

    def add(self, name, user=None):
        return Favorite.objects.create(user=user or self.user, url=f'{BASE}{name}/', title=name)

    def check(self, **chapters):
        out, err = StringIO(), StringIO()
        with patch('crawl.crawler.quick_pick_comic', return_value=[['b', '第1話', BASE + 'b/', '']]), \
                patch('crawl.crawler.comic_statuses', return_value={}), \
                patch('crawl.crawler.latest_chapters',
                      return_value={f'{BASE}{n}/': c for n, c in chapters.items()}) as check:
            call_command('fetch_comics', stdout=out, stderr=err)
        self.checked_urls = check.call_args.args[0]
        return out.getvalue(), err.getvalue()

    def state(self, title='a'):
        f = Favorite.objects.get(title=title)
        return f.latest, f.latest_id, f.has_update

    def test_first_check_only_records(self):
        self.check(a=(10, '第10話'))
        self.assertEqual(self.state(), ('第10話', 10, False))

    def test_new_chapter_is_marked_until_opened(self):
        self.check(a=(10, '第10話'))
        out, _ = self.check(a=(11, '第11話'))
        self.assertEqual(self.state(), ('第11話', 11, True))
        self.assertIn('檢查收藏：1 部、有更新 1 部、這次無法確認 0 部', out)
        self.check(a=(11, '第11話'))
        self.assertTrue(self.state()[2])  # 還沒看，隔天不可以消失

    def test_opened_favorite_is_not_marked_again_for_the_same_chapter(self):
        self.check(a=(10, '第10話'))
        self.check(a=(11, '第11話'))
        Favorite.objects.update(has_update=False)
        self.check(a=(11, '第11話'))
        self.assertFalse(self.state()[2])

    def test_missing_newest_chapter_is_not_an_update(self):
        """不同地區的主機看到的章節可能不同：變舊再變回來都不算更新。"""
        self.check(a=(10, '第10話'))
        self.check(a=(9, '第9話'))
        self.assertEqual(self.state(), ('第10話', 10, False))
        self.check(a=(10, '第10話'))
        self.assertFalse(self.state()[2])

    def test_reupload_of_same_chapter_is_not_an_update(self):
        self.check(a=(10, '第10話'))
        self.check(a=(12, '第10話'))
        self.assertEqual(self.state(), ('第10話', 12, False))

    def test_renamed_chapter_is_not_an_update(self):
        self.check(a=(10, '第10話'))
        self.check(a=(10, '第10話 修正版'))
        self.assertFalse(self.state()[2])

    def test_unknown_keeps_old_state_and_warns_when_nothing_works(self):
        self.check(a=(10, '第10話'))
        self.check(a=(11, '第11話'))
        out, err = self.check()
        self.assertEqual(self.state(), ('第11話', 11, True))
        self.assertIn('這次無法確認 1 部', out)
        self.assertIn('WARNING', err)

    def test_only_source_site_is_checked_and_shared_favorites_once(self):
        other = get_user_model().objects.create_user('other')
        self.add('a', other)
        Favorite.objects.create(user=self.user, url='https://www.youtube.com/channel/x#y', title='影片')
        Favorite.objects.create(user=self.user, url='https://www.manhuaren.com.evil.example/manhua-a/', title='別站')
        self.check(a=(10, '第10話'))
        self.assertEqual(self.checked_urls, [BASE + 'a/'])
        self.assertEqual(Favorite.objects.filter(latest_id=10).count(), 2)

    def test_removed_during_check_is_not_revived(self):
        def remove(urls):
            Favorite.objects.all().delete()
            return {BASE + 'a/': (10, '第10話')}
        with patch('crawl.crawler.quick_pick_comic', return_value=[['b', '第1話', BASE + 'b/', '']]), \
                patch('crawl.crawler.comic_statuses', return_value={}), \
                patch('crawl.crawler.latest_chapters', side_effect=remove):
            call_command('fetch_comics', stdout=StringIO())
        self.assertFalse(Favorite.objects.exists())

    def test_long_name_is_cut(self):
        self.check(a=(10, '長' * 300))
        self.assertEqual(self.state()[0], '長' * 255)


class FavoriteUpdatePageTests(LoggedInTestCase):
    def setUp(self):
        super().setUp()
        self.user = get_user_model().objects.get(username='reader')
        self.updated = self.add('有新話的', has_update=True, latest='第11話', latest_id=11, progress='第 9 話')
        self.add('沒新話的', latest='第5話', latest_id=5)

    def add(self, title, **kwargs):
        return Favorite.objects.create(user=self.user, url=BASE + quote(title) + '/', title=title, **kwargs)

    def links(self):
        return [a['href'] for t, a in parse_tags(self.client.get('/favorite.html'))
                if t == 'a' and a.get('class') == 'comic-link']

    def test_updated_comes_first_and_is_marked(self):
        resp = self.client.get('/favorite.html')
        html = resp.content.decode()
        self.assertLess(html.index('有新話的'), html.index('沒新話的'))
        self.assertContains(resp, 'class="comic-new"', count=1)
        self.assertContains(resp, '第11話')
        self.assertContains(resp, '第5話')  # 不在首頁清單上也看得到最新話
        self.assertIn('no-store', resp['Cache-Control'])  # 按上一頁回來要看到新的狀態

    def test_opening_clears_mark_and_goes_to_comic(self):
        link = self.links()[0]
        self.assertRedirects(self.client.get(link), self.updated.url, fetch_redirect_response=False)
        self.updated.refresh_from_db()
        self.assertEqual((self.updated.has_update, self.updated.progress), (False, '第 9 話'))
        self.assertNotContains(self.client.get('/favorite.html'), 'comic-new')
        # 標示消失後回到原本的順序（新收藏的在前），並直接連到作品
        self.assertEqual(self.links(), [BASE + quote('沒新話的') + '/', self.updated.url])

    def test_cannot_open_someone_elses(self):
        other = ProxiedHttpsClient()
        other.force_login(get_user_model().objects.create_user('other'))
        self.assertEqual(other.get(f'/favorite/{self.updated.pk}/open/').status_code, 404)
        self.updated.refresh_from_db()
        self.assertTrue(self.updated.has_update)

    def test_adding_again_keeps_mark(self):
        self.client.post('/favorite/', {'op': 'add', 'url': self.updated.url, 'title': '新片名'})
        self.updated.refresh_from_db()
        self.assertEqual((self.updated.title, self.updated.has_update), ('新片名', True))

    def test_list_text_is_used_before_first_check(self):
        item = self.add('剛收藏的')
        Comic.objects.create(title='剛收藏的', comic_url=item.url, new_update='更新至第 88 話')
        self.assertContains(self.client.get('/favorite.html'), '更新至第 88 話')
