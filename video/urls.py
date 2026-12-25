from django.urls import path

from video import views

app_name = 'video'
urlpatterns = [
    path('', views.video_list, name='list'),
    path('<slug:slug>/', views.series, name='series'),
]
