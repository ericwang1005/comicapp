from django.core.management.base import BaseCommand, CommandError

from video.catalog import CHANNELS, SERIES, parse_title
from video.models import Video
from video.youtube import YouTubeError, is_free, latest_videos


class Command(BaseCommand):
    help = '從官方 YouTube 頻道補上免費的新集數'

    def handle(self, *args, **options):
        added, failed = 0, []
        self.built_in = {part[3]: (slug, *part[:3]) for slug, series in SERIES.items() for part in series['parts']}
        # 隱藏的留著當紀錄，刪掉的話下次又會抓回來
        self.visible = Video.objects.filter(hidden=False)
        self.visible.filter(youtube_id__in=self.built_in).delete()
        for name, channel in CHANNELS.items():
            try:
                videos = latest_videos(channel)
            except YouTubeError as e:
                self.stderr.write(f'{name} 讀取失敗：{e}')
                failed.append(name)
                continue
            for video in videos:
                try:
                    added += self.update_video(*video)
                except YouTubeError as e:
                    # 一支看不出狀態，不要卡住同頻道的其他影片
                    self.stderr.write(f'{name} 略過一支：{e}')
                    failed.append(video[1])
        self.stdout.write(f'新增 {added} 支影片')
        if failed:
            raise CommandError('部分影片沒有更新：' + '、'.join(failed))

    def update_video(self, youtube_id, title, members_only):
        """回傳是否新增了這支影片。"""
        if youtube_id in self.built_in:
            return False
        parsed = parse_title(title)
        if members_only or parsed is None:
            self.visible.filter(youtube_id=youtube_id).delete()
            return False
        series, season, first, last = parsed
        episode = {'series': series, 'season': season, 'first': first, 'last': last}
        if Video.objects.filter(youtube_id=youtube_id).update(**episode):
            return False
        # 同一集常有兩個版本，也會同時有單集與合集；集數都已經看得到就不再收
        available = [part[2:] for part in self.built_in.values() if part[:2] == (series, season)]
        available += self.visible.filter(series=series, season=season).values_list('first', 'last')
        if all(any(a <= ep <= b for a, b in available) for ep in range(first, last + 1)):
            return False
        if not is_free(youtube_id):
            return False
        Video.objects.create(youtube_id=youtube_id, **episode)
        return True
