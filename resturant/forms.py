from django import forms
from django.contrib.auth.forms import AuthenticationForm,UserCreationForm, SetPasswordForm,PasswordChangeForm
from django.contrib.auth.models import User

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

# For consistent UI styling  of form
class BootstrapFormMixin:
    """Adds the Bootstrap 'form-control' class to every field."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for field in self.fields.values():
            field.widget.attrs.setdefault('class', 'form-control')

# Authentication functionality for Staff Form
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

# For admin (admin creates an account with a temporary password)
class StaffPasswordResetForm(BootstrapFormMixin, SetPasswordForm):
    """Admin sets a new password for a staff member."""

# For staff (staff member signs in and uses Change password to set their own password)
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