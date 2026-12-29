from axes.models import AccessAttempt
from axes.utils import reset
from django.contrib import admin

from main.models import Comic


@admin.register(Comic)
class ComicAdmin(admin.ModelAdmin):
    list_display = ('title', 'new_update', 'status', 'fetched_at')
    list_filter = ('status',)
    search_fields = ('title',)


@admin.register(AccessAttempt)
class AccessAttemptAdmin(admin.ModelAdmin):
    """登入失敗紀錄。同一帳號從不同裝置登入會有多筆，次數合計達上限就會鎖定。"""
    list_display = ('username', 'failures_since_start', 'attempt_time', 'user_agent')
    list_display_links = None
    search_fields = ('username',)
    actions = ['unlock']

    @admin.action(permissions=['unlock'], description='解除鎖定（清除所選帳號的全部失敗紀錄）')
    def unlock(self, request, queryset):
        usernames = set(queryset.values_list('username', flat=True))
        for username in usernames:
            reset(username=username)
        self.message_user(request, f'已解除鎖定：{"、".join(sorted(usernames))}')

    def has_unlock_permission(self, request):
        # 解鎖等於刪除紀錄，只有檢視權限的人不能做
        return request.user.has_perm('axes.delete_accessattempt')

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    # 刪除單筆不一定能解鎖，一律用上面的動作
    def has_delete_permission(self, request, obj=None):
        return False
