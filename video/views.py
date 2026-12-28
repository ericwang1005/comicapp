from django.http import Http404
from django.shortcuts import render
from django.urls import reverse

from main.views import favorite_progress
from video.catalog import SERIES, series_url
from video.models import Video


def episode_label(season, first, last, show_season):
    episodes = f'第 {first} 集' if first == last else f'第 {first}–{last} 集'
    return f'第 {season} 季 {episodes}' if show_season else episodes


def series_cards():
    """每部作品一張卡片，欄位跟漫畫卡片相同；comic_url 是官方網址，link 是點下去的位置。"""
    parts = {slug: list(s['parts']) for slug, s in SERIES.items()}
    built_in = {part[3] for rows in parts.values() for part in rows}
    for v in Video.objects.filter(hidden=False):
        if v.series in parts and v.youtube_id not in built_in:
            parts[v.series].append((v.season, v.first, v.last, v.youtube_id))
    cards = []
    for slug, series in SERIES.items():
        rows = sorted(parts[slug])
        seasons = {row[0] for row in rows}
        season = max(seasons)
        last = max(row[2] for row in rows if row[0] == season)
        if 'like' in series:  # 推薦作品不會每日更新，不寫「更新至」
            new_update = f'共 {len(seasons)} 季' if len(seasons) > 1 else episode_label(season, rows[0][1], last, False)
        else:
            # 多季的寫法要短，手機上的角標才放得下
            new_update = f'第 {season} 季 {last} 集' if len(seasons) > 1 else f'更新至第 {last} 集'
        cards.append({
            'slug': slug, 'title': series['title'], 'source': series['source'],
            'info': series.get('why', series['source']), 'like': series.get('like'),
            'comic_url': series_url(slug), 'link': reverse('video:series', args=[slug]),
            'parts': [{'id': r[3], 'label': episode_label(*r[:3], show_season=len(seasons) > 1)} for r in rows],
            'img_url': f'https://i.ytimg.com/vi/{rows[0][3]}/hqdefault.jpg',
            'new_update': new_update,
        })
    return cards


def cards_with_progress(user):
    favorites = favorite_progress(user)
    cards = series_cards()
    for card in cards:
        card['progress'] = favorites.get(card['comic_url'])
    return cards


def video_list(request):
    cards = cards_with_progress(request.user)
    return render(request, 'video/list.html', {
        'videos': [c for c in cards if not c['like']], 'recommended': [c for c in cards if c['like']]})


def series(request, slug):
    cards = cards_with_progress(request.user)
    card = next((c for c in cards if c['slug'] == slug), None)
    if card is None:
        raise Http404('沒有這部影片')
    wanted = request.GET.get('v', card['parts'][0]['id'])
    current = next((p for p in card['parts'] if p['id'] == wanted), None)
    if current is None:
        raise Http404('沒有這一集')
    # 同一類的排前面，不夠再用其他推薦補滿
    group = card['like'] or slug
    similar = sorted((c for c in cards if c['like'] and c is not card), key=lambda c: c['like'] != group)[:3]
    return render(request, 'video/series.html', {'series': card, 'current': current, 'similar': similar})
