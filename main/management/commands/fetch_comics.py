from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

import crawl.crawler as crawling
from main.models import Comic

# 平常 105 部只有 1 部沒有章節；來源網站因語言藏起章節時約 17%
MAX_NEW_EMPTY_RATIO = 0.1


class Command(BaseCommand):
    help = '爬取首頁推薦漫畫並更新資料庫，供 index 頁讀取（取代每次請求即時爬蟲）'

    def handle(self, *args, **options):
        datas = crawling.quick_pick_comic()
        if not datas:
            raise CommandError('沒有爬到任何漫畫，資料庫未更新')

        created, updated = 0, 0
        with transaction.atomic():  # 寫到一半出錯就全部還原
            for data in datas:
                title, new_update, comic_url, img_url = data[0], data[1], data[2], data[-1]
                _, is_created = Comic.objects.update_or_create(
                    comic_url=comic_url,
                    defaults={
                        'title': title,
                        'new_update': new_update,
                        'img_url': img_url,
                    },
                )
                if is_created:
                    created += 1
                else:
                    updated += 1

        self.stdout.write(self.style.SUCCESS(
            f'完成：新增 {created} 部、更新 {updated} 部漫畫'))
        self.update_statuses()

    def update_statuses(self):
        """清單已經存好才檢查：檢查較慢，中途失敗也不影響更新。
        首頁會顯示資料庫裡的全部作品，所以不在這次清單上的也要檢查；清單上的排在前面。"""
        urls = list(Comic.objects.values_list('comic_url', flat=True))
        statuses = crawling.comic_statuses(urls)
        unknown = len(urls) - len(statuses)
        hidden = Comic.objects.filter(status=Comic.Status.EMPTY)
        known = set(hidden.values_list('comic_url', flat=True))
        new_empty = {url for url, s in statuses.items() if s == Comic.Status.EMPTY and url not in known}
        if len(new_empty) > max(MAX_NEW_EMPTY_RATIO * len(urls), 1):
            self.stderr.write(f'WARNING: 一次多了 {len(new_empty)} 部沒有章節，可能是來源網站擋住這台主機或改版，這次不隱藏')
            statuses = {url: s for url, s in statuses.items() if url not in new_empty}
        for status in Comic.Status:
            # 用 update 才不會改到 fetched_at，首頁順序不變
            Comic.objects.filter(comic_url__in=[u for u, s in statuses.items() if s == status]).update(status=status)
        paid = Comic.objects.filter(status=Comic.Status.PAID).count()
        self.stdout.write(f'檢查章節：隱藏 {hidden.count()} 部、最新話需付費 {paid} 部、這次無法確認 {unknown} 部')
