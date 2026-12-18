from django import forms
from .models import Ingrident

class IngridentForm(forms.ModelForm):
    class Meta:
        model = Ingrident
        fields ='__all__'

        