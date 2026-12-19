from django.db import models
from decimal import Decimal
from django.core.validators import MinValueValidator

# Create your models here.
class Ingrident(models.Model):
    UNIT_CHOICES = [
        ('g', 'Gram'),
        ('ml', 'Milliliter'),
        ('pcs', 'Pieces')
    ]
    name=models.CharField(max_length=100,unique=True)
    unit=models.CharField(max_length=3, choices=UNIT_CHOICES)
    quantity=models.PositiveIntegerField(default=0)
    low_stock_threshold=models.PositiveIntegerField(default=10)

    def __str__(self):
        return self.name

class MenuItem(models.Model):
    CATEGORY_CHOICES = [
        ('starter', 'Starters'),
        ('main', 'Main Course'),
        ('snack', 'Snacks & Sandwiches'),
        ('beverage', 'Beverages'),
        ('dessert', 'Desserts'),
        ('other', 'Other'),
    ]

    name = models.CharField(max_length=100, unique=True)
    category = models.CharField(max_length=20, choices=CATEGORY_CHOICES)
    price = models.DecimalField(
        max_digits=8,
        decimal_places=2,
        validators=[MinValueValidator(Decimal('0.01'))],
    )
    is_active = models.BooleanField(default=True)

    def __str__(self):
        return self.name

class Recipe(models.Model):
    menu_item = models.ForeignKey(MenuItem, on_delete=models.CASCADE, related_name='recipe_lines')
    ingredient = models.ForeignKey(Ingrident, on_delete=models.PROTECT, related_name='recipe_lines')
    quantity_required = models.PositiveIntegerField(validators=[MinValueValidator(1)])

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=['menu_item', 'ingredient'],
                name='unique_ingredient_per_menu_item',
            ),
        ]

    def __str__(self):
        return f'{self.menu_item.name}: {self.quantity_required} {self.ingredient.unit} {self.ingredient.name}'