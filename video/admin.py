from django.contrib import admin

from video.models import Video


@admin.register(Video)
class VideoAdmin(admin.ModelAdmin):
    """誤收的影片請勾「隱藏」；直接刪除的話，下次更新可能又抓回來。"""
    list_display = ('__str__', 'youtube_id', 'hidden')
    list_editable = ('hidden',)
    list_filter = ('series', 'hidden')
