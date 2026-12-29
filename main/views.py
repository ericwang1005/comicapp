from urllib.parse import urljoin, urlsplit

from django.contrib.auth import views as auth_views
from django.http import Http404, HttpResponse, HttpResponseBadRequest, HttpResponseRedirect
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.cache import never_cache
import crawl.crawler as crawling
from main.forms import FavoriteForm, ProgressForm
from main.models import Comic
# Create your views here.


def favorite_progress(user):
    """{網址: 看到哪裡}。卡片的 progress 是 None 代表沒收藏，空字串是收藏了但沒填。"""
    return dict(user.favorites.values_list('url', 'progress'))


def index(request):
    comics = list(Comic.objects.exclude(status=Comic.Status.EMPTY))
    favorites = favorite_progress(request.user)
    for comic in comics:
        comic.progress = favorites.get(comic.comic_url)
    return render(request, 'index.html', {'comics': comics})


def home(request):
    return render(request, 'home.html')


def books(request):
    return render(request, 'books.html')


@never_cache  # 看完漫畫按上一頁回來，才不會還顯示「有更新」
def favorite(request):
    from video.views import series_cards  # 避免互相 import

    favorites = list(request.user.favorites.all())
    comics = {c.comic_url: c for c in Comic.objects.filter(comic_url__in=[f.url for f in favorites])}
    videos = {card['comic_url']: card for card in series_cards()}
    for item in favorites:
        video = videos.get(item.url)
        item.is_video = video is not None
        if item.has_update:
            item.link = reverse('open_favorite', args=[item.pk])
        else:
            item.link = video['link'] if video else item.url
        comic = comics.get(item.url)
        item.new_update = video['new_update'] if video else item.latest or (comic.new_update if comic else '')
        item.note = comic.note if comic else ''
    favorites.sort(key=lambda item: not item.has_update)  # 有更新的在前，其餘順序不變
    return render(request, 'favorite.html', {'favorites': favorites})


def open_favorite(request, pk):
    """點開有更新的收藏：取消標示，再前往作品。"""
    item = get_object_or_404(request.user.favorites, pk=pk)
    request.user.favorites.filter(pk=pk).update(has_update=False)
    return HttpResponseRedirect(item.url)


def change_favorite(request):
    """加入、取消收藏，或更新看到哪裡（op=add／remove／progress）。"""
    if request.method != 'POST':
        # 登入過期時按收藏，重新登入後會以 GET 回到這裡
        return redirect('favorite')
    op, url = request.POST.get('op'), request.POST.get('url', '')
    is_fetch = request.headers.get('X-Requested-With') == 'fetch'
    if '\x00' in url:
        # PostgreSQL 查詢遇到空字元會出錯
        return HttpResponseBadRequest('網址格式不正確')
    if op == 'add':
        form = FavoriteForm(request.POST)
        if not form.is_valid():
            return HttpResponseBadRequest('收藏失敗：漫畫資料不完整')
        data = form.cleaned_data
        request.user.favorites.update_or_create(url=data.pop('url'), defaults=data)
    elif op == 'remove':
        saved = request.user.favorites.filter(url=url)
        # 舊分頁不知道已經填了進度，所以由這裡要求確認，不能只靠網頁判斷
        confirmed = request.POST.get('confirm') == '1'
        (saved if confirmed else saved.filter(progress='')).delete()
        item = saved.first()
        if item and not confirmed:
            if is_fetch:
                return HttpResponse(item.progress, status=409, content_type='text/plain; charset=utf-8')
            return render(request, 'favorite_confirm.html', {
                'item': item, 'next': request.POST.get('next', '')}, status=409)
    elif op == 'progress':
        form = ProgressForm(request.POST)
        if not form.is_valid():
            return HttpResponseBadRequest('儲存失敗：最多 50 個字')
        # 用 update 而不是 save：同時被取消的收藏才不會又寫回來
        if not request.user.favorites.filter(url=url).update(progress=form.cleaned_data['progress']):
            raise Http404('這部已經不在收藏裡')
    else:
        return HttpResponseBadRequest('不支援的操作')
    if is_fetch:
        return HttpResponse(status=204)
    next_url = request.POST.get('next', '')
    if not url_has_allowed_host_and_scheme(next_url, request.get_host(), request.is_secure()):
        next_url = reverse('favorite')
    return HttpResponseRedirect(next_url)  # 不用 redirect()：它會把 'x' 這種值當成 view 名稱


def search(request):
    result = []
    message = ''
    key = request.GET.get('key', '').strip()
    if not key:
        # 沒有關鍵字就不要去爬來源網站
        message = '請輸入要搜尋的漫畫名稱'
    else:
        datas = crawling.search_comic(keys=key)
        if datas is None:
            # None 代表爬蟲失敗，空清單才是真的沒有結果
            message = '搜尋暫時無法使用，請稍後再試'
        elif not datas:
            message = f'找不到「{key}」相關的漫畫'
        else:
            favorites = favorite_progress(request.user)
            for data in datas:
                context = {}
                context['title'] = data[0]
                context['comic_url'] = data[1]
                context['info'] = data[2]
                context['img_url'] = data[-1]
                context['progress'] = favorites.get(data[1])
                result.append(context)
    return render(request, 'search.html', {'comic_result': result, 'message': message})


class LoginView(auth_views.LoginView):
    template_name = 'login.html'
    redirect_authenticated_user = True

    def get_redirect_url(self):
        # next 指回登入頁會無限轉址，當作沒有指定，改回首頁。
        # next 可能是「#」這類相對網址，要先換算成實際路徑再比較
        url = super().get_redirect_url()
        path = urlsplit(urljoin(self.request.path, url)).path
        return '' if path == self.request.path else url


class LogoutView(auth_views.LogoutView):
    """只有 POST 會登出。直接開網址（例如登入後的 next 指到這裡）就回首頁，不顯示錯誤頁。"""
    http_method_names = ['get', 'post', 'options']

    def get(self, request, *args, **kwargs):
        return redirect('/')
