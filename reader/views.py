from django.http import Http404
from django.shortcuts import render
from django.urls import reverse

# 示範內容：圖片由 demo_page.svg 產生，不含任何他人作品。
# 之後改接資料庫時，只要換掉 get_chapter 與 chapter 裡的 pages，模板與 JS 不用動。
DEMO_CHAPTERS = {
    1: {'title': '第 1 話', 'page_count': 8},
    2: {'title': '第 2 話', 'page_count': 6},
}
PAGE_WIDTH, PAGE_HEIGHT = 720, 1080


def get_chapter(number):
    try:
        return DEMO_CHAPTERS[number]
    except KeyError:
        raise Http404('沒有這一話')


def chapter_url(number):
    return reverse('reader:chapter', args=[number]) if number in DEMO_CHAPTERS else ''


def chapter_list(request):
    chapters = [{**c, 'url': chapter_url(n)} for n, c in DEMO_CHAPTERS.items()]
    return render(request, 'reader/chapters.html', {'chapters': chapters})


def chapter(request, number):
    data = get_chapter(number)
    return render(request, 'reader/chapter.html', {
        'title': data['title'],
        # 寬高要給：圖片還沒載入就先佔好位置，捲動位置才不會跳
        'pages': [{'url': reverse('reader:demo_page', args=[number, p]),
                   'width': PAGE_WIDTH, 'height': PAGE_HEIGHT}
                  for p in range(1, data['page_count'] + 1)],
        'prev_url': chapter_url(number - 1),
        'next_url': chapter_url(number + 1),
    })


def demo_page(request, number, page):
    data = get_chapter(number)
    if not 1 <= page <= data['page_count']:
        raise Http404('沒有這一頁')
    return render(request, 'reader/demo_page.svg', {
        'title': data['title'], 'page': page, 'page_count': data['page_count'],
        'layout': page % 3,
    }, content_type='image/svg+xml')
