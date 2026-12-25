from django.db import migrations


def strip_query(apps, schema_editor):
    """舊爬蟲把來源網站的 ?from=... 一起存進網址；去掉後同一部漫畫才只會有一筆。"""
    Comic = apps.get_model('main', 'Comic')
    for comic in Comic.objects.filter(comic_url__contains='?from='):
        url = comic.comic_url.split('?')[0]
        if Comic.objects.filter(comic_url=url).exists():
            comic.delete()
        else:
            # 用 update 而不是 save，fetched_at 才不會變
            Comic.objects.filter(pk=comic.pk).update(comic_url=url)


class Migration(migrations.Migration):

    dependencies = [
        ('main', '0001_initial'),
    ]

    operations = [
        migrations.RunPython(strip_query, migrations.RunPython.noop),
    ]
