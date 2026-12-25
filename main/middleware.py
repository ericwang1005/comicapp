from django.utils import timezone


class RenewLoginMiddleware:
    """已登入的人每天第一次造訪時，重新計算登入期限。

    不用 SESSION_SAVE_EVERY_REQUEST：它每次請求都寫資料庫，
    而且訪客帶假的 cookie 來也會留下空的 session。"""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        today = timezone.localdate().isoformat()
        if request.user.is_authenticated and request.session.get('renewed_on') != today:
            request.session['renewed_on'] = today
        return self.get_response(request)
