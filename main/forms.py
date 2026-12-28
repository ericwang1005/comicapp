from django import forms

from main.models import Favorite


class FavoriteForm(forms.ModelForm):
    class Meta:
        model = Favorite
        fields = ['url', 'title', 'img_url']


class ProgressForm(forms.ModelForm):
    class Meta:
        model = Favorite
        fields = ['progress']
