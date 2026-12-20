from django.db import transaction
from django.db.models import F
from django.utils import timezone

from .forms import MAX_ORDER_QUANTITY
from .models import Ingrident, Order, OrderConsumption


class OrderError(Exception):
    """A business-rule problem. Carries messages that are safe to show to the user."""

    def __init__(self, *lines):
        super().__init__(' '.join(lines))
        self.lines = list(lines)


class StockShortage(Exception):
    """Raised inside the transaction to undo everything when stock runs out."""


def calculate_ingredient_needs(order):
    """Work out how much of each ingredient the whole order needs.
    Returns (needs, problems). needs maps ingredient id -> total quantity.
    Example: 2 Paneer Rice + 3 Paneer Sandwich needs Paneer 2*100 + 3*80 = 440 g."""
    needs = {}
    problems = []

    items = list(order.items.select_related('menu_item').prefetch_related('menu_item__recipe_lines'))
    if not items:
        problems.append('Add at least one item before confirming the order.')

    for item in items:
        name = item.menu_item.name
        if item.quantity < 1 or item.quantity > MAX_ORDER_QUANTITY:
            problems.append(f'{name}: the quantity is not valid.')
            continue
        if not item.menu_item.is_active:
            problems.append(f'{name} is no longer active. Remove it from the order.')
            continue
        recipe_lines = list(item.menu_item.recipe_lines.all())
        if not recipe_lines:
            problems.append(f'{name} has no recipe, so it cannot be prepared.')
            continue
        for line in recipe_lines:
            needs[line.ingredient_id] = needs.get(line.ingredient_id, 0) + item.quantity * line.quantity_required

    return needs, problems


def describe_shortages(order):
    """Build friendly messages telling the user which ingredients are short."""
    needs, _ = calculate_ingredient_needs(order)
    stock = {ingredient.id: ingredient for ingredient in Ingrident.objects.filter(pk__in=needs)}

    lines = []
    for ingredient_id, needed in needs.items():
        ingredient = stock[ingredient_id]
        if ingredient.quantity < needed:
            lines.append(
                f'Not enough {ingredient.name}: {needed} {ingredient.unit} needed, '
                f'{ingredient.quantity} {ingredient.unit} in stock.'
            )
    return sorted(lines) or ['Not enough stock to confirm this order.']


def confirm_order(order_id, user):
    """pending -> confirmed. Deducts stock for every ordered serving.
    Everything happens, or nothing does."""
    try:
        with transaction.atomic():
            # 1. Claim the order. Only one request can ever move it out of 'pending'.
            claimed = Order.objects.filter(pk=order_id, status=Order.PENDING).update(
                status=Order.CONFIRMED,
                confirmed_at=timezone.now(),
                confirmed_by_id=user.pk,
            )
            if not claimed:
                raise OrderError('Only a pending order can be confirmed. This order has already been handled.')

            order = Order.objects.get(pk=order_id)
            needs, problems = calculate_ingredient_needs(order)
            if problems:
                raise OrderError(*problems)

            # 2. Take the stock. Each update only succeeds if enough is left.
            for ingredient_id, needed in needs.items():
                taken = Ingrident.objects.filter(
                    pk=ingredient_id, quantity__gte=needed,
                ).update(quantity=F('quantity') - needed)
                if not taken:
                    raise StockShortage()

            # 3. Keep a receipt of what this order consumed (used if it is cancelled).
            OrderConsumption.objects.bulk_create([
                OrderConsumption(order=order, ingredient_id=ingredient_id, quantity_consumed=needed)
                for ingredient_id, needed in needs.items()
            ])
    except StockShortage:
        # the transaction has been rolled back: no stock changed, the order is still pending
        raise OrderError(*describe_shortages(Order.objects.get(pk=order_id))) from None


def complete_order(order_id):
    """confirmed -> completed. Stock is not touched."""
    updated = Order.objects.filter(pk=order_id, status=Order.CONFIRMED).update(
        status=Order.COMPLETED,
        completed_at=timezone.now(),
    )
    if not updated:
        raise OrderError('Only a confirmed order can be completed.')


def cancel_order(order_id, user):
    """pending -> cancelled (stock untouched), or confirmed -> cancelled (stock returned).
    Returns True if stock was returned. Completed and cancelled orders cannot be cancelled."""
    now = timezone.now()
    with transaction.atomic():
        # Claim the cancellation. It can succeed only once, so stock is restored only once.
        was_confirmed = Order.objects.filter(pk=order_id, status=Order.CONFIRMED).update(
            status=Order.CANCELLED, cancelled_at=now, cancelled_by_id=user.pk,
        )
        if was_confirmed:
            for used in OrderConsumption.objects.filter(order_id=order_id):
                Ingrident.objects.filter(pk=used.ingredient_id).update(
                    quantity=F('quantity') + used.quantity_consumed
                )
            return True

        was_pending = Order.objects.filter(pk=order_id, status=Order.PENDING).update(
            status=Order.CANCELLED, cancelled_at=now, cancelled_by_id=user.pk,
        )
        if was_pending:
            return False

    raise OrderError('Only pending or confirmed orders can be cancelled.')