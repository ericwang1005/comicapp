from django.db import models


class Video(models.Model):
    """fetch_videos 找到的新集數；內建的集數在 catalog.py。"""
    series = models.CharField(max_length=50)
    season = models.PositiveSmallIntegerField()
    first = models.PositiveIntegerField()
    last = models.PositiveIntegerField()
    youtube_id = models.CharField(max_length=20, unique=True)
    hidden = models.BooleanField('隱藏', default=False)

    class Meta:
        ordering = ['series', 'season', 'first', 'last']

    def __str__(self):
        return f'{self.series} S{self.season} {self.first}-{self.last}'
