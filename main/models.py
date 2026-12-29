from django.conf import settings
from django.db import models


class Comic(models.Model):
    """首頁推薦漫畫。由 `python manage.py fetch_comics` 爬取後寫入，
    index view 直接讀本表，避免每次請求都去爬來源網站。"""

    class Status(models.TextChoices):
        OK = 'ok', '可以看'
        PAID = 'paid', '最新話需付費'
        EMPTY = 'empty', '來源已沒有章節'

    title = models.CharField(max_length=255)
    new_update = models.CharField(max_length=255, blank=True)
    comic_url = models.URLField(max_length=500, unique=True)
    img_url = models.URLField(max_length=500, blank=True)
    status = models.CharField('能不能看', max_length=10, choices=Status, default=Status.OK)
    fetched_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['-fetched_at']

    def __str__(self):
        return self.title

    @property
    def note(self):
        """卡片上的提醒；可以看的不用提醒。"""
        return '' if self.status == self.Status.OK else self.get_status_display()


class Favorite(models.Model):
    """使用者的收藏。直接存片名與封面而不是關聯到 Comic：
    搜尋結果是即時爬的，不一定在 Comic 裡。"""
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='favorites')
    url = models.URLField(max_length=500)
    title = models.CharField(max_length=255)
    img_url = models.URLField(max_length=500, blank=True)
    progress = models.CharField('看到哪裡', max_length=50, blank=True)
    # 以下由 fetch_comics 每天更新，只有漫畫才有
    latest = models.CharField('最新話', max_length=255, blank=True)
    latest_id = models.PositiveBigIntegerField('最新話編號', null=True, blank=True)
    has_update = models.BooleanField('有更新', default=False)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-created_at', '-pk']
        constraints = [models.UniqueConstraint(fields=['user', 'url'], name='unique_favorite_per_user')]

    def __str__(self):
        return self.title
