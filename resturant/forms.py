from django import forms
from django.contrib.auth.forms import AuthenticationForm

from .models import Ingrident

MAX_VALUE = 1_000_000


class LoginForm(AuthenticationForm):
    """Django's login form, only styled with Bootstrap classes."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['username'].widget.attrs.update(
            {'class': 'form-control', 'placeholder': 'Username'}
        )
        self.fields['password'].widget.attrs.update(
            {'class': 'form-control', 'placeholder': 'Password'}
        )

class IngridentForm(forms.ModelForm):
    class Meta:
        model = Ingrident
        fields = ['name', 'unit', 'quantity', 'low_stock_threshold']
        labels = {
            'name': 'Ingredient name',
            'unit': 'Unit',
            'quantity': 'Current quantity',
            'low_stock_threshold': 'Low stock threshold',
        }
        widgets = {
            'name': forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'e.g. Rice'}),
            'unit': forms.Select(attrs={'class': 'form-select'}),
            'quantity': forms.NumberInput(attrs={'class': 'form-control', 'min': 0}),
            'low_stock_threshold': forms.NumberInput(attrs={'class': 'form-control', 'min': 0}),
        }

    def clean_name(self):
        name = self.cleaned_data['name'].strip()
        duplicates = Ingrident.objects.filter(name__iexact=name)
        if self.instance.pk:                      # editing: ignore itself
            duplicates = duplicates.exclude(pk=self.instance.pk)
        if duplicates.exists():
            raise forms.ValidationError('An ingredient with this name already exists.')
        return name

    def clean_quantity(self):
        quantity = self.cleaned_data['quantity']
        if quantity > MAX_VALUE:
            raise forms.ValidationError(f'Quantity cannot be more than {MAX_VALUE}.')
        return quantity

    def clean_low_stock_threshold(self):
        threshold = self.cleaned_data['low_stock_threshold']
        if threshold > MAX_VALUE:
            raise forms.ValidationError(f'Threshold cannot be more than {MAX_VALUE}.')
        return threshold