from django.db import models
from decimal import Decimal
from django.core.validators import MinValueValidator
from django.conf import settings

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
    
    def availability(self):
        """Return (servings, limiting) where limiting is a sorted list of the
        ingredient names that run out first. No recipe means (0, [])."""
        lines = [line for line in self.recipe_lines.all() if line.quantity_required > 0]
        if not lines:
            return 0, []
        servings = min(line.servings_possible() for line in lines)
        limiting = sorted(line.ingredient.name for line in lines
                          if line.servings_possible() == servings)
        return servings, limiting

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
    
    def servings_possible(self):
        """How many servings the current stock of this ingredient could cover."""
        if self.quantity_required <= 0:
            return 0
        return self.ingredient.quantity // self.quantity_required

class Order(models.Model):
    PENDING = 'pending'
    CONFIRMED = 'confirmed'
    COMPLETED = 'completed'
    CANCELLED = 'cancelled'
    STATUS_CHOICES = [
        (PENDING, 'Pending'),
        (CONFIRMED, 'Confirmed'),
        (COMPLETED, 'Completed'),
        (CANCELLED, 'Cancelled'),
    ]

    DINE_IN = 'dine_in'
    TAKEAWAY = 'takeaway'
    TYPE_CHOICES = [
        (DINE_IN, 'Dine-in'),
        (TAKEAWAY, 'Takeaway'),
    ]

    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name='orders'
    )
    order_type = models.CharField(max_length=10, choices=TYPE_CHOICES, default=DINE_IN)
    table_number = models.PositiveIntegerField(
        null=True, blank=True, validators=[MinValueValidator(1)]
    )
    customer_name = models.CharField(max_length=100, blank=True)
    status = models.CharField(max_length=10, choices=STATUS_CHOICES, default=PENDING, db_index=True)
    total_amount = models.DecimalField(max_digits=10, decimal_places=2, default=Decimal('0.00'))

    created_at = models.DateTimeField(auto_now_add=True)
    confirmed_at = models.DateTimeField(null=True, blank=True)
    completed_at = models.DateTimeField(null=True, blank=True)
    cancelled_at = models.DateTimeField(null=True, blank=True)
    confirmed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT,
        null=True, blank=True, related_name='orders_confirmed',
    )
    cancelled_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT,
        null=True, blank=True, related_name='orders_cancelled',
    )

    class Meta:
        ordering = ['-created_at', '-id']
        constraints = [
            models.CheckConstraint(
                condition=(
                    models.Q(order_type='dine_in', table_number__isnull=False)
                    | models.Q(order_type='takeaway', table_number__isnull=True)
                ),
                name='table_number_matches_order_type',
            ),
        ]

    def __str__(self):
        return f'Order #{self.pk}'

    @property
    def is_pending(self):
        return self.status == self.PENDING

    @property
    def is_confirmed(self):
        return self.status == self.CONFIRMED

    @property
    def is_completed(self):
        return self.status == self.COMPLETED

    @property
    def is_cancelled(self):
        return self.status == self.CANCELLED

    def recalculate_total(self):
        """The total is always calculated on the server from the order lines."""
        total = sum((item.quantity * item.unit_price for item in self.items.all()),
                    Decimal('0.00'))
        self.total_amount = total
        self.save(update_fields=['total_amount'])
        return total


class OrderItem(models.Model):
    order = models.ForeignKey(Order, on_delete=models.CASCADE, related_name='items')
    menu_item = models.ForeignKey(MenuItem, on_delete=models.PROTECT, related_name='order_items')
    quantity = models.PositiveIntegerField(validators=[MinValueValidator(1)])
    # price copied from the menu when the line is added, so later price changes
    # never alter an existing order
    unit_price = models.DecimalField(max_digits=8, decimal_places=2)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=['order', 'menu_item'],
                                    name='unique_menu_item_per_order'),
        ]

    def __str__(self):
        return f'{self.quantity} x {self.menu_item.name}'

    @property
    def line_total(self):
        return self.quantity * self.unit_price


class OrderConsumption(models.Model):
    """What a confirmed order took from stock. Used to restore it exactly on cancel."""
    order = models.ForeignKey(Order, on_delete=models.CASCADE, related_name='consumptions')
    ingredient = models.ForeignKey(Ingrident, on_delete=models.PROTECT, related_name='order_consumptions')
    quantity_consumed = models.PositiveIntegerField()

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=['order', 'ingredient'],
                                    name='unique_ingredient_per_order'),
        ]

    def __str__(self):
        return f'{self.order}: {self.quantity_consumed} {self.ingredient.unit} {self.ingredient.name}'

# Stock Movement History
class StockMovement(models.Model):
    """One row for every change to an ingredient's stock."""
    OPENING = 'opening'
    REPLENISH = 'replenish'
    CONFIRM = 'confirm'
    CANCEL = 'cancel'
    ADJUST = 'adjust'
    REASON_CHOICES = [
        (OPENING, 'Opening stock'),
        (REPLENISH, 'Replenishment'),
        (CONFIRM, 'Order confirmed'),
        (CANCEL, 'Order cancelled'),
        (ADJUST, 'Admin adjustment'),
    ]

    ingredient = models.ForeignKey(Ingrident, on_delete=models.PROTECT, related_name='movements')
    change = models.IntegerField()                       # + added, - removed
    balance_after = models.PositiveIntegerField()
    reason = models.CharField(max_length=10, choices=REASON_CHOICES)
    order = models.ForeignKey(Order, on_delete=models.SET_NULL, null=True, blank=True,
                              related_name='stock_movements')
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL,
                                   null=True, blank=True, related_name='stock_movements')
    note = models.CharField(max_length=200, blank=True)
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        ordering = ['-created_at', '-id']

    def __str__(self):
        return f'{self.ingredient.name}: {self.change:+d} ({self.get_reason_display()})'