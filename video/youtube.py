"""讀 YouTube 的公開網頁。

不用 feeds/videos.xml：robots.txt 不允許，而且常回 503。
網頁結構不是正式介面，隨時可能改版，所以只要有一點不符就丟 YouTubeError，不猜。"""
import json
import re
import time

import requests

ATTEMPTS = 3
HEADERS = {'User-Agent': 'Mozilla/5.0', 'Accept-Language': 'zh-TW'}


class YouTubeError(Exception):
    pass


def fetch_page_data(url, name, **params):
    """取出網頁裡 `name = {...}` 的 JSON。"""
    for attempt in range(1, ATTEMPTS + 1):
        try:
            resp = requests.get(url, params={'hl': 'zh-TW', **params}, headers=HEADERS, timeout=(5, 15))
            resp.raise_for_status()
            start = re.search(re.escape(name) + r'\s*=\s*(?={)', resp.text)
            if not start:
                raise ValueError(f'網頁裡沒有 {name}')
            return json.JSONDecoder().raw_decode(resp.text[start.end():])[0]
        except (requests.RequestException, ValueError) as e:
            if attempt == ATTEMPTS:
                raise YouTubeError(str(e)) from e
            time.sleep(5 * attempt)


def find_all(data, key):
    if isinstance(data, dict):
        if key in data:
            yield data[key]
        for value in data.values():
            yield from find_all(value, key)
    elif isinstance(data, list):
        for value in data:
            yield from find_all(value, key)


def latest_videos(channel):
    """頻道最新的約 30 支影片：[(影片編號, 標題, 是否會員限定)]。"""
    data = fetch_page_data(f'https://www.youtube.com/channel/{channel}/videos', 'ytInitialData')
    videos = []
    for item in find_all(data, 'lockupViewModel'):
        try:
            title = item['metadata']['lockupMetadataViewModel']['title']['content']
            youtube_id = item['contentId']
        except (KeyError, TypeError) as e:
            raise YouTubeError('影片清單的格式變了') from e
        if not (youtube_id and title and isinstance(youtube_id, str) and isinstance(title, str)):
            raise YouTubeError('影片清單的格式變了')
        videos.append((youtube_id, title, 'BADGE_MEMBERS_ONLY' in json.dumps(item)))
    if not videos:
        raise YouTubeError('影片清單是空的')
    return videos


def is_free(youtube_id):
    """不登入能不能播。要付費或還沒首播是 False；看不出來就丟例外。"""
    data = fetch_page_data('https://www.youtube.com/watch', 'ytInitialPlayerResponse', v=youtube_id)
    status = (data.get('playabilityStatus') or {}).get('status')
    if status not in ('OK', 'UNPLAYABLE', 'LIVE_STREAM_OFFLINE'):
        raise YouTubeError(f'{youtube_id} 的播放狀態是 {status}，無法判斷要不要付費')
    return status == 'OK'
