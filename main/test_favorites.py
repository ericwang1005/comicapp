from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.db import IntegrityError, transaction
from django.db.models import QuerySet

from main.forms import ProgressForm
from main.models import Comic, Favorite
from main.tests import LoggedInTestCase, ProxiedHttpsClient, parse_tags

URL = 'https://www.manhuaren.com/manhua-test/'
DATA = {'url': URL, 'title': '測試漫畫', 'img_url': 'https://example.com/1.jpg'}


class FavoriteTests(LoggedInTestCase):
    def setUp(self):
        super().setUp()
        self.user = get_user_model().objects.get(username='reader')

    def post(self, op, ajax=False, **data):
        headers = {'X-Requested-With': 'fetch'} if ajax else {}
        return self.client.post('/favorite/', {**DATA, 'op': op, **data}, headers=headers)

    def test_add_shows_on_favorite_page_and_remove_clears_it(self):
        self.assertContains(self.client.get('/favorite.html'), '還沒有收藏')
        self.assertRedirects(self.post('add'), '/favorite.html')
        resp = self.client.get('/favorite.html')
        self.assertContains(resp, '測試漫畫')
        self.assertContains(resp, f'href="{URL}"')
        self.post('remove')
        self.assertContains(self.client.get('/favorite.html'), '還沒有收藏')

    def test_repeated_add_and_remove_are_harmless(self):
        self.post('add')
        self.post('progress', progress='第 5 話')
        self.post('add')
        self.assertEqual(Favorite.objects.get().progress, '第 5 話')
        self.post('remove', confirm='1')
        self.assertEqual(self.post('remove').status_code, 302)
        self.assertFalse(Favorite.objects.exists())

    def test_removing_progress_needs_confirmation(self):
        """舊分頁或上一頁不知道已經填了進度，所以要由伺服器擋下來。"""
        self.post('add')
        self.post('progress', progress='<i>第 88 話')
        resp = self.post('remove', ajax=True)
        self.assertEqual((resp.status_code, resp.content.decode()), (409, '<i>第 88 話'))
        self.assertEqual(resp['Content-Type'], 'text/plain; charset=utf-8')
        # 沒有 JavaScript 時改用確認頁，按下去才真的刪除並回到原本的頁面
        resp = self.post('remove', next='/search.html?key=a')
        self.assertContains(resp, '&lt;i&gt;第 88 話', status_code=409)
        self.assertTrue(Favorite.objects.exists())
        self.assertEqual(self.submit(resp, 'remove').url, '/search.html?key=a')
        self.assertFalse(Favorite.objects.exists())

    def submit(self, resp, op, client=None, **data):
        """送出畫面上的收藏表單，欄位以畫面上的為準。"""
        forms = []
        for tag, attrs in parse_tags(resp):
            if tag == 'form':
                forms.append({'action': attrs.get('action')})
            elif tag == 'input' and forms and 'name' in attrs:
                forms[-1][attrs['name']] = attrs.get('value', '')
        form = next(f for f in forms if f.get('op') == op)
        return (client or self.client).post(form.pop('action'), {**form, **data})

    @patch('crawl.crawler.search_comic', return_value=[['搜尋 "漫畫"', URL, '', 'https://example.com/a.jpg?x=1&y=2']])
    def test_rendered_forms_work(self, mock_search):
        client = ProxiedHttpsClient(enforce_csrf_checks=True, HTTP_ORIGIN='https://comicapp-wccw.onrender.com')
        client.force_login(self.user)
        self.submit(client.get('/search.html', {'key': 'x'}), 'add', client)
        saved = Favorite.objects.get()
        self.assertEqual((saved.url, saved.title, saved.img_url),
                         (URL, '搜尋 "漫畫"', 'https://example.com/a.jpg?x=1&y=2'))
        self.assertContains(client.get('/favorite.html'), 'src="https://example.com/a.jpg?x=1&amp;y=2"')
        self.submit(client.get('/favorite.html'), 'progress', client, progress='3')
        self.assertEqual(Favorite.objects.get().progress, '3')
        resp = self.submit(client.get('/favorite.html'), 'remove', client)  # 有進度，先到確認頁
        self.assertTrue(Favorite.objects.exists())
        self.submit(resp, 'remove', client)
        self.assertFalse(Favorite.objects.exists())

    def test_progress_never_revives_a_removed_favorite(self):
        """儲存進度的途中被另一個分頁取消，不可以把收藏寫回來。"""
        self.post('add')
        real = ProgressForm.is_valid

        def remove_then_validate(form):
            Favorite.objects.all().delete()
            return real(form)
        with patch.object(ProgressForm, 'is_valid', remove_then_validate):
            self.assertEqual(self.post('progress', progress='5').status_code, 404)
        self.assertFalse(Favorite.objects.exists())

    def test_progress_saved_during_removal_is_kept(self):
        """取消的途中另一個分頁剛好存了進度，也要先確認。"""
        self.post('add')
        real = QuerySet.delete

        def save_then_delete(queryset):
            Favorite.objects.update(progress='7')
            return real(queryset)
        with patch.object(QuerySet, 'delete', save_then_delete):
            self.assertEqual(self.post('remove', ajax=True).status_code, 409)
        self.assertEqual(Favorite.objects.get().progress, '7')

    def test_adding_again_refreshes_title_and_cover(self):
        self.post('add')
        self.post('add', title='新片名', img_url='https://example.com/2.jpg')
        saved = Favorite.objects.get()
        self.assertEqual((saved.title, saved.img_url), ('新片名', 'https://example.com/2.jpg'))

    def test_newest_favorite_comes_first(self):
        self.post('add', title='先收藏')
        self.post('add', title='後收藏', url=URL + '2/')
        html = self.client.get('/favorite.html').content.decode()
        self.assertLess(html.index('後收藏'), html.index('先收藏'))

    def test_progress_is_saved_cleared_and_escaped(self):
        self.post('add')
        self.post('progress', progress=' <b>12</b> ')
        self.assertEqual(Favorite.objects.get().progress, '<b>12</b>')
        self.assertContains(self.client.get('/favorite.html'), 'value="&lt;b&gt;12&lt;/b&gt;"')
        self.post('progress', progress='')
        self.assertEqual(Favorite.objects.get().progress, '')

    def test_bad_input_is_rejected(self):
        self.post('add')
        for op, data in [
            ('add', {'url': 'javascript:alert(1)'}),
            ('add', {'url': ''}),
            ('add', {'url': URL + 'x' * 500}),
            ('add', {'url': URL + '3/', 'img_url': 'javascript:alert(1)'}),
            ('add', {'url': URL + '3/', 'title': ''}),
            ('add', {'url': URL + '3/', 'title': 'a\x00b'}),
            ('progress', {'progress': 'x' * 51}),
            ('progress', {'progress': 'a\x00b'}),
            ('remove', {'url': 'a\x00b'}),
            ('progress', {'url': 'a\x00b'}),
            ('unknown', {}),
            ('', {}),
        ]:
            with self.subTest(op=op, data=data):
                self.assertEqual(self.post(op, **data).status_code, 400)
        self.assertEqual(Favorite.objects.get().progress, '')

    def test_progress_of_missing_favorite_is_404(self):
        self.assertEqual(self.post('progress', progress='1').status_code, 404)
        self.assertFalse(Favorite.objects.exists())

    def test_users_cannot_see_or_change_each_others_favorites(self):
        self.post('add', title='別人的收藏')
        other = ProxiedHttpsClient()
        other.force_login(get_user_model().objects.create_user('other'))
        self.assertNotContains(other.get('/favorite.html'), '別人的收藏')
        Comic.objects.create(title='a', comic_url=URL)
        self.assertContains(other.get('/'), 'name="op" value="add"')
        other.post('/favorite/', {**DATA, 'op': 'remove'})
        self.assertEqual(
            other.post('/favorite/', {**DATA, 'op': 'progress', 'progress': '9'}).status_code, 404)
        self.assertEqual(Favorite.objects.get().progress, '')
        other.post('/favorite/', {**DATA, 'op': 'add'})
        self.assertEqual(Favorite.objects.count(), 2)

    def test_database_refuses_duplicates(self):
        Favorite.objects.create(user=self.user, url=URL, title='a')
        with self.assertRaises(IntegrityError), transaction.atomic():
            Favorite.objects.create(user=self.user, url=URL, title='b')

    def test_returns_to_page_within_this_site_only(self):
        self.assertEqual(self.post('add', next='/search.html?key=a%26b').url, '/search.html?key=a%26b')
        for odd in ('x', '#x', 'logout', '%', '海'):  # 不可被當成 view 名稱或造成 500
            with self.subTest(next=odd):
                self.assertNotIn(self.post('add', next=odd).url, ('/logout/', '/favorite.html'))
        for bad in ('https://evil.example/', 'http://testserver/', '//evil.example/', 'javascript:alert(1)'):
            with self.subTest(next=bad):
                self.assertEqual(self.post('add', next=bad).url, '/favorite.html')

    def test_ajax_gets_204(self):
        self.assertEqual(self.post('add', ajax=True).status_code, 204)
        self.assertEqual(self.post('remove', ajax=True).status_code, 204)

    def test_get_goes_to_favorite_page(self):
        """登入過期時按收藏，重新登入後會以 GET 回到這個網址，不可以是錯誤頁。"""
        self.assertRedirects(self.client.get('/favorite/'), '/favorite.html')
        self.assertFalse(Favorite.objects.exists())

    def test_csrf_token_is_required(self):
        client = ProxiedHttpsClient(enforce_csrf_checks=True)
        client.force_login(self.user)
        self.assertEqual(client.post('/favorite/', {**DATA, 'op': 'add'}).status_code, 403)
        self.assertFalse(Favorite.objects.exists())

    def test_index_button_reflects_state(self):
        Comic.objects.create(title='測試漫畫', comic_url=URL)
        self.assertContains(self.client.get('/'), 'name="op" value="add"')
        self.post('add', img_url='')
        resp = self.client.get('/')
        self.assertContains(resp, 'name="op" value="remove"')
        self.assertNotContains(resp, 'name="op" value="add"')

    @patch('crawl.crawler.search_comic',
           return_value=[['收藏過', URL, '', ''], ['沒收藏', URL + '2/', '', '']])
    def test_search_button_reflects_state_and_returns_to_search(self, mock_search):
        self.post('add')
        resp = self.client.get('/search.html', {'key': 'a&b'})
        self.assertContains(resp, 'name="op" value="remove"', count=1)
        self.assertContains(resp, 'name="op" value="add"', count=1)
        self.assertContains(resp, 'name="next" value="/search.html?key=a%26b"', count=2)

    def test_favorite_page_shows_latest_update_from_list(self):
        self.post('add')
        Comic.objects.create(title='測試漫畫', comic_url=URL, new_update='更新至第 88 話')
        self.assertContains(self.client.get('/favorite.html'), '更新至第 88 話')

    def test_query_count_does_not_grow(self):
        for i in range(5):
            Comic.objects.create(title=str(i), comic_url=f'{URL}{i}/')
            self.post('add', url=f'{URL}{i}/')
        self.client.get('/')
        # session、使用者、清單、收藏；收藏頁多查一次影片
        for path, count in (('/', 4), ('/favorite.html', 5)):
            with self.subTest(path=path), self.assertNumQueries(count):
                self.client.get(path)
