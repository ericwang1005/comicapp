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
        cards.append({
            'slug': slug, 'title': series['title'], 'info': series['source'],
            'comic_url': series_url(slug), 'link': reverse('video:series', args=[slug]),
            'parts': [{'id': r[3], 'label': episode_label(*r[:3], show_season=len(seasons) > 1)} for r in rows],
            'img_url': f'https://i.ytimg.com/vi/{rows[0][3]}/hqdefault.jpg',
            # 多季的寫法要短，手機上的角標才放得下
            'new_update': f'第 {season} 季 {last} 集' if len(seasons) > 1 else f'更新至第 {last} 集',
        })
    return cards


def video_list(request):
    favorites = favorite_progress(request.user)
    cards = series_cards()
    for card in cards:
        card['progress'] = favorites.get(card['comic_url'])
    return render(request, 'video/list.html', {'videos': cards})


def series(request, slug):
    card = next((c for c in series_cards() if c['slug'] == slug), None)
    if card is None:
        raise Http404('沒有這部影片')
    wanted = request.GET.get('v', card['parts'][0]['id'])
    current = next((p for p in card['parts'] if p['id'] == wanted), None)
    if current is None:
        raise Http404('沒有這一集')
    return render(request, 'video/series.html', {'series': card, 'current': current})
