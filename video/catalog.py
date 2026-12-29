"""影片目錄：只收官方頻道、不用登入就能看完整版的影片。

parts 是（季, 第幾集, 到第幾集, YouTube 影片編號），2026-12-25 逐支確認過可以免費播放。
之後的新集數由 `python manage.py fetch_videos` 補進資料庫。

有 like 的是推薦作品：like 是對應哪一部主要在看的作品，why 是推薦理由。
推薦作品的 titles 是空的，所以不會每日更新，只有這裡列的集數（2026-12-28 逐支確認）。"""
import re
import unicodedata

CHANNELS = {
    '騰訊視頻動漫': 'UCdpiId0eJGnnIvfhpbJIM1w',
    '優酷繁中動漫': 'UCYGppeNR9_jV8RzTTufNT6w',
    'Bilibili 動畫': 'UCQFyMGc6h30NMCd6HCk0ZPA',
}

# 例：EP 161、EP01-EP40、EP1 - 55
EP_RANGE = r'EP\s*(?P<first>\d{1,3})(\s*-\s*(EP)?(?P<last>\d{1,3}))?'

SERIES = {
    'xian-ni': {
        'title': '仙逆',
        'source': '騰訊視頻動漫',
        'titles': [r'^((ENG|MULTI) SUB)?《仙逆》\s*(Renegade Immortal)?\s*' + EP_RANGE + r'\s*(合集\s*(Full Version)?\s*)?(\||$)'],
        'parts': [
            # 1–100 集的合集禁止嵌入，所以用較短的分段
            (1, 1, 70, 'Kff0VzBXj7s'),
            (1, 71, 80, 'oxqV8s5IoNc'),
            (1, 81, 90, 'zV6Zo1Xt1DQ'),
            (1, 91, 100, '9QE_QvkM7wk'),
            (1, 101, 125, '-HGdBMhmAWU'),
            (1, 121, 130, 'fMBUMVwcg2M'),
            (1, 131, 140, '4lKu-3uo7cg'),
            (1, 141, 150, '7uB5o6w9Q2s'),
            (1, 151, 160, 'cPFbKDiWYhM'),
            (1, 161, 170, 'cjiK_tnnrpU'),
        ],
    },
    'cang-yuan-tu': {
        'title': '滄元圖',
        'source': '優酷繁中動漫',
        'titles': [r'^(MULTISUB|全集無刪減)?【[滄沧]元[圖图](?P<season>\d?) The Demon Hunter(?P=season)】'
                   + EP_RANGE + r'\s*(合集)?(FULL)?\s*(\||$)'],
        'parts': [
            (1, 1, 26, 'wC8HOTuBQiU'),
            (2, 1, 29, 'EvEuhgAXCFk'),
            (2, 30, 36, 'dAo2Q43MPk8'),
            (2, 31, 51, 'CGFcXfpYNHM'),
        ],
    },
    'mu-shen-ji': {
        'title': '牧神記',
        'source': 'Bilibili 動畫',
        'titles': [r'^《牧神[記记]》第(?P<first>\d{1,3})[話话]:', r'^【ENGSUB】[^《]*《牧神[記记]》\s*' + EP_RANGE + r'[^\d|【]{0,6}合集【'],
        'parts': [
            (1, 1, 100, 'kjvoe_a-elU'),
            (1, 100, 107, '0HSJ0PfCIQk'),
            (1, 108, 108, 'm1Ud9tV_Hhg'),
            (1, 109, 109, 'vzwPfXVVsK8'),
            (1, 110, 110, 'DYR7K5LNqBk'),
            (1, 111, 111, '2MJyIC1cJWY'),
            (1, 112, 112, '2WxT5V_qes4'),
            (1, 113, 113, 'xSHHrCcPSOQ'),
        ],
    },
    'yi-nian-yong-heng': {
        'title': '一念永恆', 'source': '騰訊視頻動漫', 'titles': [],
        'like': 'xian-ni', 'why': '跟《仙逆》同作者',
        # 官方集數跨季連續編號，所以不分季
        'parts': [
            (1, 1, 10, 'Hfa0l1438qA'),
            (1, 11, 20, 'gqonnTlpKkY'),
            (1, 21, 30, 'm_IBfPKWqpQ'),
            (1, 31, 40, 'nBq9-ZYh5PQ'),
            (1, 41, 50, 'nnOTVBzdSxk'),
            (1, 51, 60, 'QGixn0GTfT8'),
            (1, 61, 70, '7OatcxNvEhk'),
            (1, 71, 80, 'xceduMx8mqQ'),
            (1, 81, 90, 'WlH8s7Cq9BE'),
            (1, 91, 106, 'vtSueu_uX8U'),
            (1, 107, 120, 'XSKe5YnnT_A'),
            (1, 121, 130, 'O3IJCgk9FuA'),
            (1, 131, 140, '08JzpyfKRj8'),
            (1, 141, 148, 'yBR68WrKSy8'),
            (1, 149, 155, 'Pw-x_F2HnLk'),
            (1, 151, 160, 'RMjTqzXLlPE'),
            (1, 161, 165, 'k3ZSGiMkfaE'),
        ],
    },
    'fan-ren': {
        'title': '凡人修仙傳', 'source': 'Bilibili 動畫', 'titles': [],
        'like': 'xian-ni', 'why': '跟《仙逆》一樣從凡人一步步修仙',
        'parts': [
            (1, 1, 46, 'zZbEfIbCe7U'),
            (1, 47, 60, 'sgP2CZgyIko'),
            (1, 61, 72, 'vz37lgSomqI'),
            (1, 73, 124, 'kJQosKCGiGA'),
            (1, 125, 152, '-MjGsQC3mlk'),
            (1, 153, 176, 'DUa62v04CQI'),
            (1, 177, 187, 'diZa1vGtwYk'),
        ],
    },
    'zhu-xian': {
        'title': '誅仙', 'source': '騰訊視頻動漫', 'titles': [],
        'like': 'xian-ni', 'why': '跟《仙逆》一樣是仙俠，三季完整',
        # 官方集數跨季連續編號，所以不分季
        'parts': [
            (1, 1, 26, 'papFkdpSMSo'),
            (1, 27, 52, '7JFmpQomVFg'),
            (1, 53, 78, 'Oj9wB5UhDwU'),
        ],
    },
    'tun-shi-xing-kong': {
        'title': '吞噬星空', 'source': '騰訊視頻動漫', 'titles': [],
        'like': 'cang-yuan-tu', 'why': '跟《滄元圖》同作者',
        'parts': [
            (1, 1, 170, 'MrCmUHxifMw'),
            (1, 171, 180, 'LJfabkdZdvY'),
            (1, 181, 190, '-mHyoo4Q4-g'),
            (1, 191, 200, 'AAl5g-yzIVA'),
            (1, 201, 210, 'ba2gO2vldTs'),
        ],
    },
    'jian-lai': {
        'title': '劍來', 'source': '騰訊視頻動漫', 'titles': [],
        'like': 'mu-shen-ji', 'why': '跟《牧神記》一樣是少年離鄉闖蕩',
        'parts': [
            (1, 1, 26, '2hlxPnaaDyM'),
            (2, 1, 27, '_FJyI1UYrA8'),
        ],
    },
    'shi-xiong': {
        'title': '師兄啊師兄', 'source': '優酷繁中動漫', 'titles': [],
        'like': 'mu-shen-ji', 'why': '跟《牧神記》一樣帶點幽默',
        'parts': [(1, 1, 90, '1lSWvN57tqA')],
    },
}

# 騰訊開放免費後標題仍寫「会员抢先看」，所以不能當成付費；真的要付費的由 is_free 擋下
EARLY_ACCESS = re.compile(r'^【会员抢先看】\s*(4K\s*\|\s*)?')

# 格式吻合還是可能是預告或會員影片，再擋一次
NOT_FREE_EPISODE = re.compile(
    r'[会會][员員]|member|vip|付[费費]|[抢搶]先|超前|[点點]映|[试試]看|[预預先][告覽览導导]|preview|trailer|teaser|(?<![a-z])pv(?![a-z])|'
    r'short|highlight|高光|精[彩华華]|片段|名[场場]面|花絮|彩蛋|特[輯辑別别]|番外|ova|clip|[动動][态態]漫|[剧劇][场場]版|混剪|解[说說]|剪[辑輯]', re.I)


def parse_title(title):
    """從官方影片標題判斷（作品, 季, 第幾集, 到第幾集）。

    只認各頻道實際在用的標題格式（SERIES 的 titles），其他一律回傳 None：
    寧可漏掉新集數，也不要把預告、番外或付費影片當成正片。"""
    title = unicodedata.normalize('NFKC', title)  # 全形轉半形：：｜ＰＶ 等
    title = EARLY_ACCESS.sub('', title)
    if NOT_FREE_EPISODE.search(title):
        return None
    for slug, series in SERIES.items():
        for pattern in series['titles']:
            match = re.search(pattern, title, re.I)
            if match:
                found = match.groupdict()
                first = int(found['first'])
                last = int(found.get('last') or first)
                return (slug, int(found.get('season') or 1), first, last) if first <= last else None
    return None


def series_url(slug):
    """作品的官方網址，也是收藏的識別，所以不能用會變動的影片編號。"""
    series = SERIES[slug]
    return f'https://www.youtube.com/channel/{CHANNELS[series["source"]]}#{slug}'
