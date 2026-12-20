import re
from decimal import Decimal

from django import forms
from django.contrib.auth.forms import AuthenticationForm, UserCreationForm,SetPasswordForm, PasswordChangeForm
from django.contrib.auth.models import User

from .models import Ingrident,MenuItem,Recipe,Order

MAX_VALUE = 1_000_000
MAX_PRICE = Decimal('100000.00')
MAX_RECIPE_QUANTITY = 100_000
MAX_ORDER_QUANTITY = 50
MAX_TABLE_NUMBER = 500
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

    def clean_unit(self):
        unit = self.cleaned_data['unit']
        if (self.instance.pk and unit != self.instance.unit
                and self.instance.recipe_lines.exists()):
            raise forms.ValidationError(
                'The unit cannot be changed because this ingredient is used in a menu recipe.'
            )
        return unit
    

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

class RecipeQuantityForm(BootstrapFormMixin, forms.ModelForm):
    class Meta:
        model = Recipe
        fields = ['quantity_required']
        labels = {'quantity_required': 'Quantity per serving'}
        help_texts = {'quantity_required': "Whole number, in the ingredient's unit (g, ml or pcs)."}
        widgets = {'quantity_required': forms.NumberInput(attrs={'min': 1})}

    def clean_quantity_required(self):
        quantity = self.cleaned_data['quantity_required']
        if quantity < 1:
            raise forms.ValidationError('Quantity must be at least 1.')
        if quantity > MAX_RECIPE_QUANTITY:
            raise forms.ValidationError(f'Quantity cannot be more than {MAX_RECIPE_QUANTITY}.')
        return quantity


class RecipeLineForm(RecipeQuantityForm):
    class Meta(RecipeQuantityForm.Meta):
        fields = ['ingredient', 'quantity_required']
        labels = {'ingredient': 'Ingredient', 'quantity_required': 'Quantity per serving'}
        widgets = {
            'ingredient': forms.Select(attrs={'class': 'form-select'}),
            'quantity_required': forms.NumberInput(attrs={'min': 1}),
        }

    def __init__(self, menu_item, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.menu_item = menu_item

        field = self.fields['ingredient']
        field.queryset = Ingrident.objects.exclude(
            recipe_lines__menu_item=menu_item
        ).order_by('name')
        field.label_from_instance = lambda obj: f'{obj.name} ({obj.unit})'
        field.empty_label = 'Select an ingredient'
        field.error_messages['invalid_choice'] = (
            'Choose an ingredient from the list (it may already be in this recipe).'
        )

class OrderForm(BootstrapFormMixin, forms.ModelForm):
    class Meta:
        model = Order
        fields = ['order_type', 'table_number', 'customer_name']
        labels = {
            'order_type': 'Order type',
            'table_number': 'Table number',
            'customer_name': 'Customer name (optional)',
        }
        widgets = {
            'order_type': forms.Select(attrs={'class': 'form-select'}),
            'table_number': forms.NumberInput(attrs={'min': 1}),
            'customer_name': forms.TextInput(attrs={'placeholder': 'e.g. Asha'}),
        }

    def clean_customer_name(self):
        name = ' '.join(self.cleaned_data.get('customer_name', '').split())
        if name and not NAME_PATTERN.fullmatch(name):
            raise forms.ValidationError(
                "Name can contain letters, numbers, spaces and - ' ( ) . & only."
            )
        return name

    def clean(self):
        cleaned = super().clean()
        order_type = cleaned.get('order_type')
        table = cleaned.get('table_number')

        if order_type == Order.DINE_IN:
            if table is None:
                self.add_error('table_number', 'Table number is required for dine-in orders.')
            elif table > MAX_TABLE_NUMBER:
                self.add_error('table_number', f'Table number cannot be more than {MAX_TABLE_NUMBER}.')
        elif order_type == Order.TAKEAWAY:
            cleaned['table_number'] = None          # takeaway never has a table
        return cleaned


class OrderItemForm(BootstrapFormMixin, forms.Form):
    menu_item = forms.ModelChoiceField(
        queryset=MenuItem.objects.none(),
        label='Menu item',
        empty_label='Select an item',
        widget=forms.Select(attrs={'class': 'form-select'}),
    )
    quantity = forms.IntegerField(
        label='Servings',
        min_value=1,
        max_value=MAX_ORDER_QUANTITY,
        initial=1,
        widget=forms.NumberInput(attrs={'min': 1, 'max': MAX_ORDER_QUANTITY}),
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        field = self.fields['menu_item']
        # only active items that have a recipe can be ordered
        field.queryset = (MenuItem.objects
                          .filter(is_active=True, recipe_lines__isnull=False)
                          .distinct()
                          .prefetch_related('recipe_lines__ingredient')
                          .order_by('name'))
        field.label_from_instance = self.make_label
        field.error_messages['invalid_choice'] = (
            'Choose an item from the list. Inactive items and items without a recipe cannot be ordered.'
        )

    @staticmethod
    def make_label(item):
        servings, _ = item.availability()
        label = f'{item.name} - ₹{item.price}'
        if servings == 0:
            label += ' (out of stock)'
        return label


class OrderItemQuantityForm(forms.Form):
    quantity = forms.IntegerField(min_value=1, max_value=MAX_ORDER_QUANTITY)

class ReplenishForm(forms.Form):
    quantity = forms.IntegerField(
        min_value=1, max_value=1_000_000, label='Quantity to add',
        widget=forms.NumberInput(attrs={'class': 'form-control'}),
    )
    note = forms.CharField(
        max_length=200, required=False,
        widget=forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'e.g. Supplier delivery'}),
    )