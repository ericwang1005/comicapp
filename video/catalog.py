"""影片目錄：只收官方頻道、不用登入就能看完整版的影片。

parts 是（季, 第幾集, 到第幾集, YouTube 影片編號），2026-12-25 逐支確認過可以免費播放。
之後的新集數由 `python manage.py fetch_videos` 補進資料庫。"""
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
