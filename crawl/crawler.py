import hashlib
import logging
import re
import time
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import urljoin, urlsplit

import requests
from bs4 import BeautifulSoup
from django.core.cache import cache
from opencc import OpenCC

logger = logging.getLogger(__name__)

BASE_URL = 'https://www.manhuaren.com'
HEADERS = {
    'User-Agent': 'Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/116.0.0.0 Safari/537.36'}
TIMEOUT = (5, 10)  # 連線、讀取的秒數上限，避免卡住整個 worker
SEARCH_CACHE_SECONDS = 10 * 60
LIST_PAGES = 5  # 一頁 21 部
# 沒帶語言或簡體中文優先時，來源網站會藏起部分作品的章節，搜尋時連作品都會藏起來
CHINESE_HEADERS = {**HEADERS, 'Accept-Language': 'zh-TW,zh;q=0.9'}
CHECK_WORKERS = 4
CHECK_SECONDS = 180  # build.sh 只給整個指令 300 秒；平常 105 部約 30 秒
FAVORITE_SECONDS = 40
to_simplified = OpenCC('t2s').convert


def fetch_items(url, list_class, params=None, headers=HEADERS):
    """取得頁面中 <ul class=list_class> 底下的所有 <li>；連不上或版面改了就丟例外。"""
    resp = requests.get(url, params=params, headers=headers, timeout=TIMEOUT)
    resp.raise_for_status()
    resp.encoding = 'utf-8'
    ul = BeautifulSoup(resp.text, 'lxml').find('ul', class_=list_class)
    if ul is None:
        raise ValueError(f'找不到清單 {list_class}，來源網站可能改版了')
    return ul.find_all('li')


def parse_items(items, parse):
    """逐筆解析，壞的那筆略過；全部都失敗代表版面改了，丟例外而不是當成沒有資料。"""
    datas = []
    for item in items:
        try:
            datas.append(parse(item))
        except (AttributeError, KeyError, TypeError, ValueError) as e:
            logger.warning('略過一筆無法解析的漫畫：%r', e)
    if items and not datas:
        raise ValueError('每一筆漫畫都解析失敗，來源網站可能改版了')
    return datas


def comic_page_url(item):
    """漫畫頁的完整網址。去掉 ?from= 之類的參數，同一部漫畫才會只有一個網址。"""
    return urljoin(BASE_URL, urlsplit(item.find('a')['href']).path)


def parse_search_item(item):
    return [
        item.find('a')['title'],
        comic_page_url(item),
        item.find('p', class_='book-list-info-desc').text.strip(),
        item.find('img')['src'],
    ]


def parse_list_item(item):
    return [
        item.find('p').text.strip(),
        item.find('p', class_='manga-list-2-tip').text.strip(),
        comic_page_url(item),
        item.find('img')['src'],
    ]


def search_comic(keys):
    """回傳搜尋結果清單（沒有結果時是空清單）；爬蟲失敗時回傳 None。
    成功的結果會快取，失敗不快取，下次搜尋就能重試。"""
    # 來源網站的片名是簡體，用繁體（例如「拳願」）常常找不到
    keys = to_simplified(keys)
    # 關鍵字可能很長或含空白，雜湊後才適合當快取鍵
    cache_key = 'search:' + hashlib.sha256(keys.encode()).hexdigest()
    datas = cache.get(cache_key)
    if datas is not None:
        return datas
    try:
        items = fetch_items(f'{BASE_URL}/search', 'book-list', {'title': keys, 'language': 1}, CHINESE_HEADERS)
        datas = parse_items(items, parse_search_item)
    except (requests.RequestException, ValueError) as e:
        logger.warning('搜尋失敗：%s', e)
        return None
    cache.set(cache_key, datas, SEARCH_CACHE_SECONDS)
    return datas


def quick_pick_comic(pages=LIST_PAGES):
    """抓漫畫清單前幾頁。任何一頁失敗就丟例外，由 fetch_comics 指令回報失敗。"""
    datas = {}
    for page in range(1, pages + 1):
        if page > 1:
            time.sleep(1)  # 不要連續打來源網站
        items = fetch_items(f'{BASE_URL}/manhua-list-p{page}/', 'manga-list-2')
        for data in parse_items(items, parse_list_item):
            datas.setdefault(data[2], data)  # 換頁途中排序變動，同一部可能出現兩次
    return list(datas.values())


def fetch_page(url):
    time.sleep(0.3)  # 不要連續打來源網站
    resp = requests.get(url, headers=CHINESE_HEADERS, timeout=TIMEOUT)
    resp.raise_for_status()
    resp.encoding = 'utf-8'
    return resp.text


def find_latest(url):
    """作品頁上最新話的 <a>；沒有章節是 None，看不出來就丟例外。"""
    soup = BeautifulSoup(fetch_page(url), 'lxml')
    if soup.find(class_='detail-main-info-title') is None:
        raise ValueError('不是作品頁')  # 驗證頁或改版，不能當成沒有章節
    latest = soup.find('a', class_='detail-list-title-2')
    if latest is None and soup.find('a', class_='chapteritem'):
        raise ValueError('有章節但找不到最新話')
    return latest


def comic_status(url):
    """'ok'、'paid'（最新話要付費）、'empty'（沒有章節）；看不出來就回傳 None。"""
    try:
        latest = find_latest(url)
        if latest is None:
            return 'empty'
        # 清單上的鎖頭不是每部都有，要打開最新話才知道
        chapter = fetch_page(urljoin(BASE_URL, latest['href']))
        if 'newImgs' in chapter:  # 閱讀頁的圖片清單
            return 'ok'
        if '需付费' in chapter:
            return 'paid'
        raise ValueError('看不出最新話能不能看')
    except (requests.RequestException, KeyError, ValueError) as e:
        logger.warning('無法確認 %s：%s', url, e)
        return None


def latest_chapter(url):
    """最新話的（編號, 名稱）；沒有章節或看不出來就回傳 None。編號越大越晚上架。"""
    try:
        latest = find_latest(url)
        if latest is None:
            return None
        number = re.match(r'/m(\d+)/', urlsplit(latest['href']).path)
        name = latest.text.strip()
        if not number or not name:
            raise ValueError('看不懂最新話的網址或名稱')
        return int(number[1]), name
    except (requests.RequestException, KeyError, ValueError) as e:
        logger.warning('無法確認最新話 %s：%s', url, e)
        return None


def check_all(check, urls, seconds):
    """{網址: 結果}，不含無法確認的。來源網站太慢時，時間到就不再檢查剩下的。"""
    deadline = time.monotonic() + seconds

    def check_in_time(url):
        return check(url) if time.monotonic() < deadline else None

    with ThreadPoolExecutor(CHECK_WORKERS) as pool:
        results = dict(zip(urls, pool.map(check_in_time, urls)))
    return {url: result for url, result in results.items() if result}


def comic_statuses(urls):
    return check_all(comic_status, urls, CHECK_SECONDS)


def latest_chapters(urls):
    return check_all(latest_chapter, urls, FAVORITE_SECONDS)
