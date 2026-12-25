from xml.etree import ElementTree

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from reader.views import DEMO_CHAPTERS


class ReaderTests(TestCase):
    def setUp(self):
        self.client.force_login(get_user_model().objects.create_user('reader'))

    def get(self, name, *args):
        # 正式環境設定會把 http 轉址到 https，測試帶上 Render 的轉發標頭
        return self.client.get(reverse(f'reader:{name}', args=args), HTTP_X_FORWARDED_PROTO='https')

    def test_chapter_list_links_every_chapter(self):
        resp = self.get('chapters')
        for number in DEMO_CHAPTERS:
            self.assertContains(resp, f'href="{reverse("reader:chapter", args=[number])}"')

    def test_chapter_lists_all_pages_with_reserved_size(self):
        for number, data in DEMO_CHAPTERS.items():
            with self.subTest(number=number):
                resp = self.get('chapter', number)
                self.assertContains(resp, 'width="720" height="1080"', count=data['page_count'])
                for page in range(1, data['page_count'] + 1):
                    self.assertContains(resp, reverse('reader:demo_page', args=[number, page]))

    def test_first_and_last_chapter_have_no_dead_links(self):
        first, last = min(DEMO_CHAPTERS), max(DEMO_CHAPTERS)
        self.assertContains(self.get('chapter', first), '<span class="reader-off">上一話</span>')
        self.assertContains(self.get('chapter', first),
                            f'<a class="reader-next" href="{reverse("reader:chapter", args=[first + 1])}">看下一話</a>')
        self.assertContains(self.get('chapter', last), '<span class="reader-off">下一話</span>')
        self.assertContains(self.get('chapter', last), '已經是最新一話')

    def test_controls_come_before_pages_and_script_is_loaded(self):
        html = self.get('chapter', 1).content.decode()
        self.assertLess(html.index('id="toggle-mode"'), html.index('id="pages"'))
        self.assertIn('reader/reader.js', html)

    def test_every_demo_page_is_valid_svg(self):
        for number, data in DEMO_CHAPTERS.items():
            for page in range(1, data['page_count'] + 1):
                resp = self.get('demo_page', number, page)
                self.assertEqual(resp['Content-Type'], 'image/svg+xml')
                ElementTree.fromstring(resp.content)

    def test_unknown_chapter_or_page_is_404(self):
        for name, args in [('chapter', [0]), ('chapter', [99]), ('demo_page', [99, 1]),
                           ('demo_page', [1, 0]),
                           ('demo_page', [1, DEMO_CHAPTERS[1]['page_count'] + 1])]:
            with self.subTest(name=name, args=args):
                self.assertEqual(self.get(name, *args).status_code, 404)
