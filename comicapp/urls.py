"""comicapp URL Configuration

The `urlpatterns` list routes URLs to views. For more information please see:
    https://docs.djangoproject.com/en/3.2/topics/http/urls/
Examples:
Function views
    1. Add an import:  from my_app import views
    2. Add a URL to urlpatterns:  path('', views.home, name='home')
Class-based views
    1. Add an import:  from other_app.views import Home
    2. Add a URL to urlpatterns:  path('', Home.as_view(), name='home')
Including another URLconf
    1. Import the include() function: from django.urls import include, path
    2. Add a URL to urlpatterns:  path('blog/', include('blog.urls'))
"""
from django.contrib import admin
from django.urls import include, path
from main import views
urlpatterns = [
    path('admin/logout/', views.LogoutView.as_view()),  # 後台的登出也要一致，須排在 admin/ 之前
    path('admin/', admin.site.urls),
    path('', views.index),
    path('home.html', views.home),
    path('books.html', views.books),
    path('favorite.html', views.favorite, name='favorite'),
    path('favorite/', views.change_favorite, name='change_favorite'),
    path('favorite/<int:pk>/open/', views.open_favorite, name='open_favorite'),
    path('login.html', views.LoginView.as_view(), name='login'),
    path('logout/', views.LogoutView.as_view(), name='logout'),
    path('search.html', views.search, name='search'),
    path('reader/', include('reader.urls')),
    path('video/', include('video.urls')),
]
