from django.urls import path

from reader import views

app_name = 'reader'
urlpatterns = [
    path('', views.chapter_list, name='chapters'),
    path('demo/<int:number>/', views.chapter, name='chapter'),
    path('demo/<int:number>/<int:page>.svg', views.demo_page, name='demo_page'),
]
