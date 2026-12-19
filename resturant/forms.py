import re
from decimal import Decimal

from django import forms
from django.contrib.auth.forms import AuthenticationForm, UserCreationForm,SetPasswordForm, PasswordChangeForm
from django.contrib.auth.models import User

from .models import Ingrident,MenuItem

MAX_VALUE = 1_000_000
MAX_PRICE = Decimal('100000.00')
NAME_PATTERN = re.compile(r"[\w \-'().&]+")


class BootstrapFormMixin:
    """Adds the Bootstrap 'form-control' class to every field, and a red
    border to fields that have errors."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for field in self.fields.values():
            field.widget.attrs.setdefault('class', 'form-control')

    def is_valid(self):
        valid = super().is_valid()
        for name in self.errors:
            if name in self.fields:          # skip non-field errors
                css = self.fields[name].widget.attrs.get('class', '')
                self.fields[name].widget.attrs['class'] = f'{css} is-invalid'.strip()
        return valid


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


class IngridentForm(BootstrapFormMixin, forms.ModelForm):
    class Meta:
        model = Ingrident
        fields = ['name', 'unit', 'quantity', 'low_stock_threshold']
        labels = {
            'name': 'Ingredient name',
            'unit': 'Unit',
            'quantity': 'Current quantity',
            'low_stock_threshold': 'Low-stock limit',
        }
        help_texts = {
            'quantity': 'Amount currently in stock, in the unit selected above.',
            'low_stock_threshold': 'Shown as "Low stock" when the quantity is at or below this value.',
        }
        widgets = {
            'name': forms.TextInput(attrs={'placeholder': 'e.g. Rice'}),
            'unit': forms.Select(attrs={'class': 'form-select'}),
            'quantity': forms.NumberInput(attrs={'min': 0}),
            'low_stock_threshold': forms.NumberInput(attrs={'min': 0}),
        }

    def clean_name(self):
        # trim and collapse repeated spaces: "  Olive    Oil " -> "Olive Oil"
        name = ' '.join(self.cleaned_data['name'].split())

        if len(name) < 2:
            raise forms.ValidationError('Name must be at least 2 characters long.')
        if not NAME_PATTERN.fullmatch(name):
            raise forms.ValidationError(
                "Name can contain letters, numbers, spaces and - ' ( ) . & only."
            )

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
            raise forms.ValidationError(f'Low-stock limit cannot be more than {MAX_VALUE}.')
        return threshold


class StaffCreateForm(BootstrapFormMixin, UserCreationForm):
    class Meta(UserCreationForm.Meta):
        model = User
        fields = ('username', 'first_name', 'last_name', 'email')

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['first_name'].required = True
        self.fields['password2'].label = 'Confirm password'

    def save(self, commit=True):
        user = super().save(commit=False)
        # A staff account can never be created as admin from this form
        user.is_staff = False
        user.is_superuser = False
        user.is_active = True
        if commit:
            user.save()
        return user


class StaffEditForm(BootstrapFormMixin, forms.ModelForm):
    class Meta:
        model = User
        fields = ['first_name', 'last_name', 'email']

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['first_name'].required = True


class StaffPasswordResetForm(BootstrapFormMixin, SetPasswordForm):
    """Admin sets a new password for a staff member."""


class ChangePasswordForm(BootstrapFormMixin, PasswordChangeForm):
    """A logged-in user changes their own password."""

    def clean_new_password1(self):
        new_password = self.cleaned_data.get('new_password1')
        old_password = self.data.get('old_password')
        if new_password and old_password and new_password == old_password:
            raise forms.ValidationError(
                'Your new password must be different from your current password.'
            )
        return new_password

class MenuItemForm(BootstrapFormMixin, forms.ModelForm):
    class Meta:
        model = MenuItem
        fields = ['name', 'category', 'price', 'is_active']
        labels = {
            'name': 'Item name',
            'category': 'Category',
            'price': 'Selling price (₹)',
            'is_active': 'Active (visible to staff and can be ordered)',
        }
        widgets = {
            'name': forms.TextInput(attrs={'placeholder': 'e.g. Paneer Rice'}),
            'category': forms.Select(attrs={'class': 'form-select'}),
            'price': forms.NumberInput(attrs={'step': '0.01', 'min': '0.01'}),
            'is_active': forms.CheckboxInput(attrs={'class': 'form-check-input'}),
        }

    def clean_name(self):
        name = ' '.join(self.cleaned_data['name'].split())

        if len(name) < 2:
            raise forms.ValidationError('Name must be at least 2 characters long.')
        if not NAME_PATTERN.fullmatch(name):
            raise forms.ValidationError(
                "Name can contain letters, numbers, spaces and - ' ( ) . & only."
            )

        duplicates = MenuItem.objects.filter(name__iexact=name)
        if self.instance.pk:
            duplicates = duplicates.exclude(pk=self.instance.pk)
        if duplicates.exists():
            raise forms.ValidationError('A menu item with this name already exists.')
        return name

    def clean_price(self):
        price = self.cleaned_data['price']
        if price <= 0:
            raise forms.ValidationError('Price must be greater than zero.')
        if price > MAX_PRICE:
            raise forms.ValidationError(f'Price cannot be more than ₹{MAX_PRICE}.')
        return price