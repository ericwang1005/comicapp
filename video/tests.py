import json
from functools import partial
from io import StringIO
from unittest.mock import Mock, patch

import requests
from django.contrib.auth import get_user_model
from django.core.management import CommandError, call_command
from django.test import TestCase
from django.urls import reverse

from main.tests import LoggedInTestCase, parse_tags
from video.catalog import CHANNELS, SERIES, parse_title, series_url
from video.models import Video


def page(name, data):
    return f'<html><script>var {name} = {json.dumps(data)};</script></html>'


def channel_page(*videos):
    """頻道「影片」頁的結構；videos 是（編號, 標題）或（編號, 標題, True 代表會員限定）。"""
    return page('ytInitialData', {'contents': [{'richItemRenderer': {'content': {'lockupViewModel': {
        'contentId': v[0], 'contentType': 'LOCKUP_CONTENT_TYPE_VIDEO',
        'metadata': {'lockupMetadataViewModel': {
            'title': {'content': v[1]},
            'metadata': [{'badgeViewModel': {'badgeStyle': 'BADGE_MEMBERS_ONLY'}}] if len(v) > 2 else []}},
    }}}} for v in videos]})


def watch_page(status):
    return page('ytInitialPlayerResponse', {'playabilityStatus': {'status': status}})


class PageTests(LoggedInTestCase):
    def test_list_shows_every_series(self):
        resp = self.client.get('/video/')
        for series in SERIES.values():
            self.assertContains(resp, series['title'])
        self.assertContains(resp, 'href="/video/xian-ni/"')

    def test_switch_between_comics_and_videos(self):
        for path, current in (('/', '/'), ('/video/', '/video/')):
            with self.subTest(path=path):
                tabs = [a for t, a in parse_tags(self.client.get(path)) if t == 'a' and 'data-tab' in a]
                self.assertEqual([a['href'] for a in tabs], ['/', '/video/'])
                self.assertEqual([a['href'] for a in tabs if 'aria-current' in a], [current])

    def test_player_uses_chosen_part(self):
        parts = SERIES['xian-ni']['parts']
        for query, expected in [('', parts[0]), (f'?v={parts[1][3]}', parts[1])]:
            with self.subTest(query=query):
                resp = self.client.get('/video/xian-ni/' + query)
                frame = next(a for t, a in parse_tags(resp) if t == 'iframe')
                self.assertEqual(frame['src'], f'https://www.youtube-nocookie.com/embed/{expected[3]}')
                # 沒有 Referer 的話 YouTube 會拒絕播放
                self.assertEqual(frame['referrerpolicy'], 'strict-origin-when-cross-origin')

    def test_unknown_series_or_video_is_404(self):
        for path in ('/video/nope/', '/video/xian-ni/?v=dQw4w9WgXcQ'):
            with self.subTest(path=path):
                self.assertEqual(self.client.get(path).status_code, 404)

    def test_new_episode_appears(self):
        Video.objects.create(series='xian-ni', season=1, first=171, last=171, youtube_id='newEpisode1')
        resp = self.client.get('/video/xian-ni/')
        self.assertContains(resp, '第 171 集')
        # 只有一季就不寫第幾季
        self.assertNotIn('季', ''.join(p['label'] for p in resp.context['series']['parts']) + resp.context['current']['label'])
        self.assertContains(self.client.get('/video/'), '更新至第 171 集')

    def test_hidden_duplicate_and_unknown_series_are_not_listed(self):
        part = SERIES['xian-ni']['parts'][0]
        Video.objects.create(series='xian-ni', season=1, first=999, last=999, youtube_id='hiddenVideo', hidden=True)
        Video.objects.create(series='xian-ni', season=1, first=1, last=70, youtube_id=part[3])
        Video.objects.create(series='removed', season=1, first=1, last=1, youtube_id='otherSeries')
        resp = self.client.get('/video/xian-ni/')
        self.assertNotContains(resp, '999')
        self.assertContains(resp, f'href="?v={part[3]}"', count=1)
        self.assertContains(resp, 'aria-current="true"', count=1)
        self.assertEqual(self.client.get('/video/xian-ni/?v=hiddenVideo').status_code, 404)

    def test_admin_can_hide_video(self):
        video = Video.objects.create(series='xian-ni', season=1, first=171, last=171, youtube_id='aaaaaaaaaaa')
        boss = get_user_model().objects.create_superuser('boss')
        self.client.force_login(boss)
        self.client.post(reverse('admin:video_video_changelist'), {
            'form-TOTAL_FORMS': 1, 'form-INITIAL_FORMS': 1, 'form-0-id': video.pk, 'form-0-hidden': 'on', '_save': 'x'})
        self.assertNotContains(self.client.get('/video/xian-ni/'), '171')

    def test_seasons_are_labelled_and_sorted(self):
        Video.objects.create(series='cang-yuan-tu', season=3, first=2, last=2, youtube_id='season3ep02')
        Video.objects.create(series='cang-yuan-tu', season=3, first=1, last=1, youtube_id='season3ep01')
        resp = self.client.get('/video/cang-yuan-tu/')
        Video.objects.create(series='cang-yuan-tu', season=1, first=27, last=27, youtube_id='season1ep27')
        resp = self.client.get('/video/cang-yuan-tu/')
        labels = [p['label'] for p in resp.context['series']['parts']]
        self.assertEqual(labels[:2], ['第 1 季 第 1–26 集', '第 1 季 第 27 集'])
        self.assertEqual(labels[-2:], ['第 3 季 第 1 集', '第 3 季 第 2 集'])
        self.assertContains(self.client.get('/video/'), '第 3 季 2 集')

    def test_favorite_survives_catalog_changes(self):
        """收藏以網址識別，內建集數換掉後不可以失效。"""
        before = series_url('xian-ni')
        with patch.dict(SERIES['xian-ni'], {'parts': [(1, 1, 5, 'replacement')]}):
            self.assertEqual(series_url('xian-ni'), before)

    def test_favorite_video_links_back_to_player(self):
        form = {}
        for tag, attrs in parse_tags(self.client.get('/video/')):
            if tag == 'input' and attrs.get('type') == 'hidden' and attrs['name'] not in form:
                form[attrs['name']] = attrs.get('value', '')
        self.assertEqual(self.client.post('/favorite/', form).status_code, 302)
        resp = self.client.get('/favorite.html')
        self.assertContains(resp, 'href="/video/xian-ni/"')
        self.assertContains(resp, '更新至第 170 集')
        self.assertContains(self.client.get('/video/'), 'name="op" value="remove"', count=1)


class RecommendTests(LoggedInTestCase):
    RECOMMENDED = [slug for slug, s in SERIES.items() if 'like' in s]

    def test_catalog_entries_are_complete(self):
        self.assertTrue(self.RECOMMENDED)
        ids = [part[3] for s in SERIES.values() for part in s['parts']]
        self.assertEqual(len(ids), len(set(ids)))
        for slug in self.RECOMMENDED:
            with self.subTest(slug=slug):
                series = SERIES[slug]
                self.assertNotIn('like', SERIES[series['like']])  # 要對應到主要在看的作品
                self.assertTrue(series['why'])
                self.assertEqual(series['titles'], [])  # 不每日更新
                self.assertIn(series['source'], CHANNELS)
                # 每一季從第 1 集開始、中間不缺集
                for season in {part[0] for part in series['parts']}:
                    reached = 0
                    for _, first, last, _ in sorted(p for p in series['parts'] if p[0] == season):
                        self.assertLessEqual(first, reached + 1)
                        reached = max(reached, last)

    def test_list_separates_recommendations(self):
        resp = self.client.get('/video/')
        self.assertEqual([c['slug'] for c in resp.context['recommended']], self.RECOMMENDED)
        self.assertEqual([c['slug'] for c in resp.context['videos']], ['xian-ni', 'cang-yuan-tu', 'mu-shen-ji'])
        self.assertContains(resp, '共 3 部')
        self.assertContains(resp, '跟《仙逆》同作者')

    def test_recommendation_does_not_claim_to_be_updated(self):
        """推薦作品不會每日更新，不能寫「更新至」。"""
        cards = {c['slug']: c for c in self.client.get('/video/').context['recommended']}
        self.assertEqual(cards['yi-nian-yong-heng']['new_update'], '第 1–165 集')
        self.assertEqual(cards['jian-lai']['new_update'], '共 2 季')

    def test_player_page_suggests_similar_series(self):
        for slug, expected in (('xian-ni', ['yi-nian-yong-heng', 'fan-ren', 'zhu-xian']),
                               # 這一類在目錄裡不是排第一，拿掉排序就會錯
                               ('cang-yuan-tu', ['tun-shi-xing-kong', 'yi-nian-yong-heng', 'fan-ren']),
                               # 同一類的排前面，而且不會推薦自己
                               ('fan-ren', ['yi-nian-yong-heng', 'zhu-xian', 'tun-shi-xing-kong'])):
            with self.subTest(slug=slug):
                resp = self.client.get(f'/video/{slug}/')
                self.assertEqual([c['slug'] for c in resp.context['similar']], expected)
                self.assertContains(resp, f'href="/video/{expected[0]}/"')

    def test_player_page_credits_the_channel(self):
        self.assertContains(self.client.get('/video/fan-ren/'), '來源：Bilibili 動畫官方頻道')

    def test_recommendation_can_be_saved(self):
        self.client.post('/favorite/', {'op': 'add', 'url': series_url('fan-ren'), 'title': '凡人修仙傳',
                                        'img_url': 'https://i.ytimg.com/vi/x/hqdefault.jpg'})
        self.assertContains(self.client.get('/favorite.html'), 'href="/video/fan-ren/"')
        for path in ('/video/', '/video/xian-ni/'):
            with self.subTest(path=path):
                self.assertContains(self.client.get(path), 'name="op" value="remove"', count=1)


class ParseTitleTests(TestCase):
    def test_titles(self):
        for title, expected in [
            # 官方頻道實際的標題格式
            ('ENG SUB《仙逆》Renegade Immortal EP01-EP40 合集 Full Version | 腾讯视频 - 动漫', ('xian-ni', 1, 1, 40)),
            ('ENG SUB《仙逆》Renegade Immortal EP91-100合集 Full Version | 腾讯视频', ('xian-ni', 1, 91, 100)),
            ('ENG SUB《仙逆》Renegade Immortal EP 121  | 王林以悲入道', ('xian-ni', 1, 121, 121)),
            ('【会员抢先看】MULTI SUB《仙逆》Renegade Immortal EP 170 | 一声师弟', ('xian-ni', 1, 170, 170)),
            ('【滄元圖3 The Demon Hunter3】EP02 | 熱血古風漫 | 優酷動漫 YOUKU ANIMATION', ('cang-yuan-tu', 3, 2, 2)),
            ('MULTISUB【沧元图 The Demon Hunter】EP01-05合集FULL | 热血古风漫', ('cang-yuan-tu', 1, 1, 5)),
            ('《牧神记》第113话：父与子【玄幻 | 修仙】', ('mu-shen-ji', 1, 113, 113)),
            ('【ENGSUB】从大墟走向延康！《牧神記》EP1 - 55合集【玄幻', ('mu-shen-ji', 1, 1, 55)),
            ('【ENGSUB】《牧神記》EP87-99斬龍篇合集【玄幻', ('mu-shen-ji', 1, 87, 99)),
            ('《牧神记》第161話：四季輪迴【玄幻', ('mu-shen-ji', 1, 161, 161)),
        ] + [(title, None) for title in (
            '【会员专享】MULTI SUB《仙逆》Renegade Immortal EP 168 | 道境将成', '【会员抢先看】《仙逆》EP 168 预告', '《仙逆》EP 168 | VIP', '《仙逆》EP 168 | Members Only',
            '《仙逆》EP 168 | 付费版', '《仙逆》EP 168 | 超前点映', '《仙逆》EP 168 | 搶先看',
            '【滄元圖3 The Demon Hunter3】EP01 免費試看 | 優酷動漫', 'EP50 Preview 预告｜《仙逆》', '《仙逆》EP50 | 預告', '《仙逆》EP50 | 預覽',
            '《仙逆》EP50 | Trailer', '《仙逆》EP50 | preview', '《仙逆》EP50 | 高光', '《仙逆》EP50 | 精彩', '《仙逆》EP50 | PV',
            '《仙逆》EP50 | 名场面', '《仙逆》EP50 | 解说', '《仙逆》EP50 | 剪輯', '《仙逆》EP50 | Teaser', '《仙逆》EP50 #shorts',
            '《牧神記》第1話花絮：牛肚子', '《牧神記》第115話預告【加入會員專享最新集】', '《牧神記》EP1-10合集 | 劍神特輯',
            '【沧元图】番外篇 | EP27-29 | 热血', '【沧元图】动态漫 EP1-26合集', '《仙逆》剧场版 EP01 | 上',
            '《仙逆》第2季 第5集', '滄元圖第三季 EP01 | 優酷', '《仙逆》EP161 - 4K超清', '《仙逆》EP161-2024最新', '《仙逆》EP9-3合集',
            '《仙逆》EP01 合集 EP100', '《仙逆》EP1 合集（1-100集）', '【混剪】《牧神记》EP1-10合集【玄幻', '【ENGSUB】OVA《牧神记》EP1-10混剪合集【玄幻',
            '混剪【沧元图 The Demon Hunter】EP02 | 优酷', '【沧元图 The Demon Hunter】EP02 片花', '回顾《牧神记》第113话：父与子【玄幻',
            '【ENGSUB】动态漫《牧神记》EP1-10合集【玄幻', '《仙逆》EP50 会员 | 腾讯', '《仙逆》EP50 | 会员',
            '【合集】仙逆 第1集~第24集', '《仙逆》EP161&EP162', '《牧神记》第1话-第55话', '《仙逆》EP01—EP100 合集', '《仙逆》EP01至EP100合集',
            '【沧元图 The Demon Hunter 3】EP02 | 优酷', '【沧元图 The Demon Hunter】第二部 EP02 | 优酷', '【沧元图 The Demon Hunter】S2 EP02 | 优酷',
            '【沧元图2024】EP02 | 优酷', '《仙逆》OVA EP01 | 腾讯', '《仙逆外传》EP01 | 腾讯', '混剪《仙逆》EP01-10合集', '《仙逆》EP50 | 定档PV',
            '《仙逆》EP50 | 角色ＰＶ', '《仙逆》EP50 | ＶＩＰ', '《仙逆》EP50 | 点映版', '《牧神记》第113话 父与子',
            '【沧元图 The Demon Hunter】番外篇  | EP27-29 | 热血古风漫', '《仙逆》第1到55话合集', '《灵境行者》EP19 | 腾讯', '仙逆 精彩片段',
        )]:
            with self.subTest(title=title):
                self.assertEqual(parse_title(title), expected)


@patch('time.sleep')
@patch('video.youtube.requests.get')
class FetchVideosTests(TestCase):
    """網頁一律用假的，不連 YouTube。"""
    EP171, EP172 = 'aaaaaaaaaaa', 'bbbbbbbbbbb'

    def fetch(self, mock_get, videos, status='OK', fails=False, others=channel_page(('zzzzzzzzzzz', '別的作品 EP1'))):
        """騰訊頻道有 videos，其他頻道都是 others；status 是播放頁的狀態，可以是 {編號: 狀態}。"""
        def get(url, params, **kwargs):
            if 'v' in params:
                self.watched.append(params['v'])
                text = watch_page(status[params['v']] if isinstance(status, dict) else status)
            else:
                text = videos if CHANNELS['騰訊視頻動漫'] in url else others
            if isinstance(text, Exception):
                raise text
            return Mock(text=text, raise_for_status=Mock())
        self.watched = []
        mock_get.side_effect = get
        run = partial(call_command, 'fetch_videos', stdout=StringIO(), stderr=StringIO())
        if fails:
            with self.assertRaises(CommandError):
                run()
        else:
            run()
        return list(Video.objects.values_list('youtube_id', 'first'))

    def test_new_free_episode_is_saved_once(self, mock_get, mock_sleep):
        """騰訊的「会员抢先看」開放後標題不會改，能不能免費看以實際播放狀態為準。"""
        videos = channel_page((self.EP171, '【会员抢先看】4K | MULTI SUB《仙逆》Renegade Immortal EP 171 | 腾讯'),
                              ('ccccccccccc', '《灵境行者》EP19 | 腾讯'),
                              (SERIES['xian-ni']['parts'][0][3], '《仙逆》EP01-EP70 合集'))
        for _ in range(2):
            self.assertEqual(self.fetch(mock_get, videos), [(self.EP171, 171)])
        # 已經收錄的不用每次重查
        self.assertEqual(self.watched, [])

    def test_members_only_is_skipped_without_checking(self, mock_get, mock_sleep):
        videos = channel_page((self.EP171, '《仙逆》EP 171 | 腾讯', True))
        self.assertEqual(self.fetch(mock_get, videos), [])
        self.assertEqual(self.watched, [])

    def test_not_yet_playable_is_added_later(self, mock_get, mock_sleep):
        videos = channel_page((self.EP171, '《仙逆》EP 171 | 腾讯'), (self.EP172, '《仙逆》EP 172 | 腾讯'))
        # 沒有會員標記但要付費，或是還沒首播
        status = {self.EP171: 'UNPLAYABLE', self.EP172: 'LIVE_STREAM_OFFLINE'}
        self.assertEqual(self.fetch(mock_get, videos, status), [])
        status[self.EP171] = 'OK'
        self.assertEqual(self.fetch(mock_get, videos, status), [(self.EP171, 171)])

    def test_unknown_play_status_is_reported(self, mock_get, mock_sleep):
        """YouTube 有時會要求登入驗證，這時無法判斷，不可以收，也不可以當成成功。"""
        videos = channel_page((self.EP171, '《仙逆》EP 171 | 腾讯'))
        for status in ('LOGIN_REQUIRED', 'ERROR', None):
            with self.subTest(status=status):
                self.assertEqual(self.fetch(mock_get, videos, status, fails=True), [])

    def test_one_unreadable_video_does_not_block_the_rest(self, mock_get, mock_sleep):
        videos = channel_page((self.EP172, '《仙逆》EP 172 | 腾讯'), (self.EP171, '《仙逆》EP 171 | 腾讯'))
        status = {self.EP172: 'LOGIN_REQUIRED', self.EP171: 'OK'}
        self.assertEqual(self.fetch(mock_get, videos, status, fails=True), [(self.EP171, 171)])

    def test_same_episode_is_listed_once(self, mock_get, mock_sleep):
        """官方常把同一集上傳兩次（會員版與公開版）。"""
        videos = channel_page((self.EP171, '《仙逆》EP 171 | 腾讯'), (self.EP172, '《仙逆》EP 171 | 腾讯'),
                              ('ccccccccccc', '《仙逆》EP161-170 合集 | 腾讯'))
        self.assertEqual(self.fetch(mock_get, videos), [(self.EP171, 171)])
        # 隱藏的那支不算，才換得到另一個版本
        Video.objects.update(hidden=True)
        self.assertEqual(len(self.fetch(mock_get, videos)), 2)

    def test_episodes_already_available_are_not_added_again(self, mock_get, mock_sleep):
        """單集跟合集互相涵蓋時，選集不要出現重複的集數。"""
        # 內建已有 161–170 合集；跨兩段內建的 155–165 也都看得到
        videos = channel_page((self.EP171, '《仙逆》EP 165 | 腾讯'), (self.EP172, '《仙逆》EP155-165 合集 | 腾讯'))
        self.assertEqual(self.fetch(mock_get, videos), [])
        for ep in (171, 172):
            Video.objects.create(series='xian-ni', season=1, first=ep, last=ep, youtube_id=f'old{ep}')
        videos = channel_page((self.EP171, '《仙逆》EP171-172 合集 | 腾讯'))
        self.assertEqual(len(self.fetch(mock_get, videos)), 2)
        # 有還沒收錄的集數就要收
        videos = channel_page((self.EP171, '《仙逆》EP171-173 合集 | 腾讯'))
        self.assertIn((self.EP171, 171), self.fetch(mock_get, videos))

    def test_unreadable_channel_page_changes_nothing(self, mock_get, mock_sleep):
        Video.objects.create(series='xian-ni', season=1, first=171, last=171, youtube_id=self.EP171)
        good = channel_page((self.EP172, '《仙逆》EP 172 | 腾讯'))
        for text in (requests.ConnectionError('x'), '', '<html>503</html>', 'ytInitialData = {', channel_page(),
                     channel_page((self.EP172, {'x': 1})), channel_page(('', '《仙逆》EP 172')), channel_page((self.EP172, '')),
                     good.replace('lockupMetadataViewModel', 'renamed')):
            with self.subTest(text=str(text)[:40]):
                self.assertEqual(self.fetch(mock_get, text, fails=True), [(self.EP171, 171)])

    def test_one_failed_channel_does_not_stop_the_other(self, mock_get, mock_sleep):
        others = channel_page((self.EP172, '《牧神記》第114話：巫法拜魂【玄幻'))
        self.assertEqual(self.fetch(mock_get, '壞掉', fails=True, others=others), [(self.EP172, 114)])

    def test_temporary_failure_is_retried(self, mock_get, mock_sleep):
        good = Mock(text=channel_page(('zzzzzzzzzzz', 'x')), raise_for_status=Mock())
        mock_get.side_effect = [requests.ConnectionError('x'), good, good, good]
        call_command('fetch_videos', stdout=StringIO())
        self.assertEqual(mock_get.call_count, 4)

    def test_wrongly_listed_video_can_be_removed(self, mock_get, mock_sleep):
        """改成會員限定、標題改成預告，或已改為內建的，都要拿掉。"""
        built_in = SERIES['xian-ni']['parts'][0][3]
        for youtube_id in (self.EP171, self.EP172, built_in):
            Video.objects.create(series='xian-ni', season=1, first=171, last=171, youtube_id=youtube_id)
        videos = channel_page((self.EP171, '《仙逆》EP 171 | 腾讯', True), (self.EP172, '《仙逆》EP 172 預告'))
        self.assertEqual(self.fetch(mock_get, videos), [])

    def test_hidden_video_stays_hidden_whatever_happens(self, mock_get, mock_sleep):
        Video.objects.create(series='xian-ni', season=1, first=171, last=171, youtube_id=self.EP171, hidden=True)
        for video in ((self.EP171, '《仙逆》EP 171 | 腾讯', True), (self.EP171, '《仙逆》EP 171 預告'),
                      (self.EP171, '《仙逆》EP 171 | 腾讯')):
            self.fetch(mock_get, channel_page(video))
            self.assertTrue(Video.objects.get().hidden)

    def test_changed_title_updates_episode(self, mock_get, mock_sleep):
        Video.objects.create(series='xian-ni', season=1, first=1, last=1, youtube_id=self.EP171)
        self.assertEqual(self.fetch(mock_get, channel_page((self.EP171, '《仙逆》EP 171 | 腾讯'))), [(self.EP171, 171)])
