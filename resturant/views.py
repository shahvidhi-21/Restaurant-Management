from django.shortcuts import render,redirect,get_object_or_404
from django.contrib.auth import login,logout,update_session_auth_hash
from django.contrib.auth.decorators import login_required
from django.views.decorators.http import require_POST
from django.http import HttpResponseForbidden,HttpResponse
from django.db import IntegrityError, transaction

from django.contrib import messages
from django.core.cache import cache
from django.utils.http import url_has_allowed_host_and_scheme
from .forms import (LoginForm, IngridentForm, StaffCreateForm, StaffEditForm,
                    StaffPasswordResetForm, ChangePasswordForm, MenuItemForm,
                    RecipeLineForm, RecipeQuantityForm, OrderForm, OrderItemForm,
                    OrderItemQuantityForm, MAX_ORDER_QUANTITY,ReplenishForm)

from django.contrib.auth.models import User
from django.core.paginator import Paginator
from django.db.models import Q,F, ProtectedError,Count,Sum
from .services import OrderError, confirm_order, complete_order, cancel_order,record_movement, replenish_stock
from datetime import date
from urllib.parse import urlencode
from decimal import Decimal
from django.utils import timezone
from .reports import (GROUPS, MAX_RANGE_DAYS, PERIODS, add_bar_percentages, csv_safe,
                      daily_sales, default_range, period_range, previous_period,
                      resolve_group, revenue_between, sales_series, status_breakdown,
                      top_items)
import csv
from datetime import date, timedelta
from .models import Ingrident,MenuItem,Recipe,Order,OrderItem,StockMovement
from .forms import IngridentForm
# Create your views here.
MAX_LOGIN_ATTEMPTS = 5
LOCK_SECONDS = 300  # 5 minutes
LOW_SERVINGS = 5   # at or below this, availability is shown in amber


def login_user(request):
    if request.user.is_authenticated:
        return redirect('home')
    
    # allows the app to redirect users to the page they originally wanted to visit after successful login
    next_url = request.POST.get('next') or request.GET.get('next', '')

    if request.method == 'POST':
        username = request.POST.get('username', '').strip().lower()
        # IP address helps distinguish login attempts coming from different clients
        ip = request.META.get('REMOTE_ADDR', '')
        key = f'login_fail:{ip}:{username}'
        attempts = cache.get(key, 0)

        if attempts >= MAX_LOGIN_ATTEMPTS:
            messages.error(request, 'Too many failed login attempts. Please try again in 5 minutes.')
            return render(request, 'login.html', {'form': LoginForm(), 'next': next_url})

        form = LoginForm(request, data=request.POST)
        if form.is_valid():
            cache.delete(key)
            # Retrieves the authenticated User object.
            login(request, form.get_user())

            # checks whether the destination URL is allowed.
            if next_url and url_has_allowed_host_and_scheme(
                next_url,
                allowed_hosts={request.get_host()},
                require_https=request.is_secure(),
            ):
                return redirect(next_url)
            return redirect('home')

        cache.set(key, attempts + 1, LOCK_SECONDS)
    else:
        form = LoginForm()

    return render(request, 'login.html', {'form': form, 'next': next_url})

@login_required
def home(request):
    low_stock = Ingrident.objects.filter(
        quantity__lte=F('low_stock_threshold')
    ).order_by('quantity', 'name')

    context = {
        'low_stock_count': low_stock.count(),
        'low_stock_items': list(low_stock[:5]),
    }

    if request.user.is_superuser:
        # one query: conditional counts and a conditional sum
        stats = Order.objects.aggregate(
            total=Count('id'),
            pending=Count('id', filter=Q(status=Order.PENDING)),
            confirmed=Count('id', filter=Q(status=Order.CONFIRMED)),
            completed=Count('id', filter=Q(status=Order.COMPLETED)),
            cancelled=Count('id', filter=Q(status=Order.CANCELLED)),
            revenue=Sum('total_amount', filter=Q(status=Order.COMPLETED)),
        )
        stats['revenue'] = stats['revenue'] or Decimal('0.00')

        # last-7-days sales preview for the dashboard report card
        week_start, week_end = default_range()
        week_daily = add_bar_percentages(daily_sales(week_start, week_end))
        best = top_items(week_start, week_end).first()

        context.update({
            'stats': stats,
            'week_report': {
                'start': week_start,
                'end': week_end,
                'daily': week_daily,
                'revenue': sum((d['revenue'] for d in week_daily), Decimal('0.00')),
                'orders': sum(d['orders'] for d in week_daily),
                'best_item': best['menu_item__name'] if best else None,
            },
            'recent_orders': list(Order.objects.select_related('created_by')[:5]),
        })
    else:
        mine = Order.objects.filter(created_by=request.user)
        today = timezone.localdate()
        context.update({
            'my_stats': mine.aggregate(
                pending=Count('id', filter=Q(status=Order.PENDING)),
                confirmed=Count('id', filter=Q(status=Order.CONFIRMED)),
                today=Count('id', filter=Q(created_at__date=today)),
            ),
            'recent_orders': list(mine.select_related('created_by')[:5]),
        })

    return render(request, 'home.html', context)

@require_POST
def logout_user(request):
    logout(request)
    return redirect('login')  # Redirect to the login page after logout

# User management views for superusers only 
@login_required
def user_list(request):
    if not request.user.is_superuser:
        return HttpResponseForbidden("Access Denied")

    users = User.objects.filter(is_superuser=False).order_by('username')

    q = request.GET.get('q', '').strip()
    status = request.GET.get('status', '')

    if q:
        users = users.filter(
            Q(username__icontains=q) | Q(first_name__icontains=q) |
            Q(last_name__icontains=q) | Q(email__icontains=q)
        )
    if status == 'active':
        users = users.filter(is_active=True)
    elif status == 'inactive':
        users = users.filter(is_active=False)

    paginator = Paginator(users, 10)
    page_obj = paginator.get_page(request.GET.get('page'))

    return render(request, 'user_list.html', {
        'page_obj': page_obj,
        'q': q,
        'status': status,
    })


@login_required
def user_add(request):
    if not request.user.is_superuser:
        return HttpResponseForbidden("Access Denied")

    if request.method == 'POST':
        form = StaffCreateForm(request.POST)
        if form.is_valid():
            new_user = form.save()
            messages.success(request, f'Staff account "{new_user.username}" created.')
            return redirect('user_list')
        messages.error(request, 'Please correct the errors below.')
    else:
        form = StaffCreateForm()

    return render(request, 'user_form.html', {'form': form})


@login_required
def user_edit(request, id):
    if not request.user.is_superuser:
        return HttpResponseForbidden("Access Denied")

    # NOTE: never pass a variable called "user" to a template. It would replace
    # the logged-in user that the navbar uses. We call it "staff_user" instead.
    staff_user = get_object_or_404(User, id=id, is_superuser=False)

    if request.method == 'POST':
        form = StaffEditForm(request.POST, instance=staff_user)
        if form.is_valid():
            form.save()
            messages.success(request, f'Staff account "{staff_user.username}" updated.')
            return redirect('user_list')
        messages.error(request, 'Please correct the errors below.')
    else:
        form = StaffEditForm(instance=staff_user)

    return render(request, 'user_form.html', {'form': form, 'staff_user': staff_user})


@login_required
@require_POST
def user_toggle_active(request, id):
    if not request.user.is_superuser:
        return HttpResponseForbidden("Access Denied")

    # Admin accounts are excluded, so an admin can never deactivate themselves here
    staff_user = get_object_or_404(User, id=id, is_superuser=False)

    staff_user.is_active = not staff_user.is_active
    staff_user.save(update_fields=['is_active'])

    if staff_user.is_active:
        messages.success(request, f'"{staff_user.username}" has been activated.')
    else:
        messages.success(request, f'"{staff_user.username}" has been deactivated and can no longer log in.')
    return redirect('user_list')

# For Admin 
@login_required
def user_reset_password(request, id):
    if not request.user.is_superuser:
        return HttpResponseForbidden("Access Denied")

    staff_user = get_object_or_404(User, id=id, is_superuser=False)

    if request.method == 'POST':
        form = StaffPasswordResetForm(staff_user, request.POST)
        if form.is_valid():
            form.save()
            messages.success(request, f'Password for "{staff_user.username}" has been reset.')
            return redirect('user_list')
        messages.error(request, 'Please correct the errors below.')
    else:
        form = StaffPasswordResetForm(staff_user)

    return render(request, 'user_reset_password.html', {'form': form, 'staff_user': staff_user})

#For Staff
@login_required
def change_password(request):
    if request.method == 'POST':
        form = ChangePasswordForm(request.user, request.POST)
        if form.is_valid():
            user = form.save()
            update_session_auth_hash(request, user)   # keep this session logged in
            messages.success(request, 'Your password has been changed.')
            return redirect('home')
        messages.error(request, 'Please correct the errors below.')
    else:
        form = ChangePasswordForm(request.user)

    return render(request, 'change_password.html', {'form': form})

# Ingredient management views 
@login_required
def ingredient_list(request):
    all_items = Ingrident.objects.all()
    total_count = all_items.count()
    low_count = all_items.filter(quantity__lte=F('low_stock_threshold')).count()

    ingredients = all_items.order_by('name')

    q = request.GET.get('q', '').strip()
    status = request.GET.get('status', '')

    if q:
        ingredients = ingredients.filter(name__icontains=q)
    if status == 'low':
        ingredients = ingredients.filter(quantity__lte=F('low_stock_threshold'))
    elif status == 'available':
        ingredients = ingredients.filter(quantity__gt=F('low_stock_threshold'))

    paginator = Paginator(ingredients, 10)
    page_obj = paginator.get_page(request.GET.get('page'))

    return render(request, 'ingredient_list.html', {
        'page_obj': page_obj,
        'q': q,
        'status': status,
        'total_count': total_count,
        'low_count': low_count,
        'available_count': total_count - low_count,
    })

@login_required
def ingredient_add(request):
    if not request.user.is_superuser:
        return HttpResponseForbidden("You do not have permission to add ingredients.")

    if request.method == 'POST':
        form = IngridentForm(request.POST)
        if form.is_valid():
            with transaction.atomic():
                ingredient = form.save()
                if ingredient.quantity:
                    record_movement(ingredient.id, ingredient.quantity, StockMovement.OPENING,
                                    request.user, note='Opening stock')
            messages.success(request, f'Ingredient "{ingredient.name}" added successfully.')
            return redirect('ingredient_list')
        messages.error(request, 'Please correct the errors below.')
    else:
        form = IngridentForm()

    return render(request, 'ingredient_form.html', {'form': form})


@login_required
def ingredient_edit(request, id):
    if not request.user.is_superuser:
        return HttpResponseForbidden("You do not have permission to edit ingredients.")

    ingredient = get_object_or_404(Ingrident, id=id)
    old_quantity = ingredient.quantity      # read before the form changes the instance

    if request.method == 'POST':
        form = IngridentForm(request.POST, instance=ingredient)
        if form.is_valid():
            with transaction.atomic():
                ingredient = form.save()
                delta = ingredient.quantity - old_quantity
                if delta:
                    record_movement(ingredient.id, delta, StockMovement.ADJUST,
                                    request.user, note='Edited by admin')
            messages.success(request, f'Ingredient "{ingredient.name}" updated successfully.')
            return redirect('ingredient_list')
        messages.error(request, 'Please correct the errors below.')
    else:
        form = IngridentForm(instance=ingredient)

    return render(request, 'ingredient_form.html', {'form': form, 'ingredient': ingredient})
@login_required
def ingredient_delete(request, id):
    if not request.user.is_superuser:
        return HttpResponseForbidden("You do not have permission to delete ingredients.")

    ingredient = get_object_or_404(Ingrident, id=id)

    if request.method == 'POST':
        name = ingredient.name
        try:
            ingredient.delete()
            messages.success(request, f'Ingredient "{name}" deleted.')
        except ProtectedError:
             messages.error(request, f'"{name}" is used in a recipe or an order and cannot be deleted.')
        return redirect('ingredient_list')

    return render(request, 'ingredient_delete.html', {'ingredient': ingredient})

# Menu Item management views
@login_required
def menu_list(request):
    items = (MenuItem.objects
             .annotate(recipe_count=Count('recipe_lines'))
             .prefetch_related('recipe_lines__ingredient')
             .order_by('name'))

    # Staff only ever see active items
    if not request.user.is_superuser:
        items = items.filter(is_active=True)

    q = request.GET.get('q', '').strip()
    category = request.GET.get('category', '')
    status = request.GET.get('status', '')

    if q:
        items = items.filter(name__icontains=q)
    if category in dict(MenuItem.CATEGORY_CHOICES):
        items = items.filter(category=category)
    if request.user.is_superuser:
        if status == 'active':
            items = items.filter(is_active=True)
        elif status == 'inactive':
            items = items.filter(is_active=False)

    paginator = Paginator(items, 10)
    page_obj = paginator.get_page(request.GET.get('page'))

    for item in page_obj:
        item.servings, limiting = item.availability()
        item.limited_by = ', '.join(limiting)

    return render(request, 'menu_list.html', {
        'page_obj': page_obj,
        'q': q,
        'category': category,
        'status': status,
        'categories': MenuItem.CATEGORY_CHOICES,
        'low_servings': LOW_SERVINGS,
    })

@login_required
def menu_add(request):
    if not request.user.is_superuser:
        return HttpResponseForbidden("You do not have permission to add menu items.")

    if request.method == 'POST':
        form = MenuItemForm(request.POST)
        if form.is_valid():
            item = form.save()
            messages.success(request, f'Menu item "{item.name}" added. Now add the ingredients for one serving.')
            return redirect('menu_recipe', id=item.id)
        messages.error(request, 'Please correct the errors below.')
    else:
        form = MenuItemForm()

    return render(request, 'menu_form.html', {'form': form})


@login_required
def menu_edit(request, id):
    if not request.user.is_superuser:
        return HttpResponseForbidden("You do not have permission to edit menu items.")

    item = get_object_or_404(MenuItem, id=id)

    if request.method == 'POST':
        form = MenuItemForm(request.POST, instance=item)
        if form.is_valid():
            form.save()
            messages.success(request, f'Menu item "{item.name}" updated successfully.')
            return redirect('menu_list')
        messages.error(request, 'Please correct the errors below.')
    else:
        form = MenuItemForm(instance=item)

    return render(request, 'menu_form.html', {'form': form, 'item': item})


@login_required
@require_POST
def menu_toggle_active(request, id):
    if not request.user.is_superuser:
        return HttpResponseForbidden("You do not have permission to change menu items.")

    item = get_object_or_404(MenuItem, id=id)
    item.is_active = not item.is_active
    item.save(update_fields=['is_active'])

    if item.is_active:
        messages.success(request, f'"{item.name}" is now active and visible to staff.')
    else:
        messages.success(request, f'"{item.name}" is now inactive. It is hidden from staff and cannot be ordered.')
    return redirect('menu_list')

@login_required
def menu_recipe(request, id):
    menu_items = MenuItem.objects.prefetch_related('recipe_lines__ingredient')

    # Staff may only open recipes of active items
    if request.user.is_superuser:
        item = get_object_or_404(menu_items, id=id)
    else:
        item = get_object_or_404(menu_items, id=id, is_active=True)

    if request.method == 'POST':
        if not request.user.is_superuser:
            return HttpResponseForbidden("You do not have permission to change recipes.")

        form = RecipeLineForm(item, request.POST)
        if form.is_valid():
            line = form.save(commit=False)
            line.menu_item = item
            try:
                with transaction.atomic():
                    line.save()
            except IntegrityError:
                # two admins added the same ingredient at the same moment
                messages.error(request, 'That ingredient is already in this recipe.')
            else:
                messages.success(request, f'{line.ingredient.name} added to the recipe.')
            return redirect('menu_recipe', id=item.id)
        messages.error(request, 'Please correct the errors below.')
    else:
        form = RecipeLineForm(item)

    lines = sorted(item.recipe_lines.all(), key=lambda line: line.ingredient.name.lower())
    servings, limiting = item.availability()

    return render(request, 'menu_recipe.html', {
        'item': item,
        'lines': lines,
        'form': form,
        'ingredients_left': form.fields['ingredient'].queryset.exists(),
        'servings': servings,
        'limiting': ', '.join(limiting),
    })

@login_required
@require_POST
def recipe_line_update(request, id):
    if not request.user.is_superuser:
        return HttpResponseForbidden("You do not have permission to change recipes.")

    line = get_object_or_404(Recipe, id=id)
    form = RecipeQuantityForm(request.POST, instance=line)
    if form.is_valid():
        form.save()
        messages.success(request, f'{line.ingredient.name} quantity updated.')
    else:
        for error in form.errors.get('quantity_required', []):
            messages.error(request, f'{line.ingredient.name}: {error}')
    return redirect('menu_recipe', id=line.menu_item_id)


@login_required
@require_POST
def recipe_line_delete(request, id):
    if not request.user.is_superuser:
        return HttpResponseForbidden("You do not have permission to change recipes.")

    line = get_object_or_404(Recipe, id=id)
    menu_item_id = line.menu_item_id
    name = line.ingredient.name
    line.delete()
    messages.success(request, f'{name} removed from the recipe.')
    return redirect('menu_recipe', id=menu_item_id)

# Order management views
def parse_date(text):
    """Turn '2026-12-15' into a date, or None if it is empty or invalid."""
    try:
        return date.fromisoformat(text)
    except ValueError:
        return None
    
def apply_order_filters(request):
    """Shared by the order list and the CSV export.
    Returns (scope, orders, filters)."""
    scope = Order.objects.all()
    if not request.user.is_superuser:
        scope = scope.filter(created_by=request.user)

    status = request.GET.get('status', '')
    order_type = request.GET.get('type', '')
    q = request.GET.get('q', '').strip()
    start = parse_date(request.GET.get('date_from', ''))
    end = parse_date(request.GET.get('date_to', ''))

    if status not in dict(Order.STATUS_CHOICES):
        status = ''
    if order_type not in dict(Order.TYPE_CHOICES):
        order_type = ''
    if start and end and start > end:
        start, end = end, start

    orders = scope.select_related('created_by').order_by('-created_at', '-id')
    if status:
        orders = orders.filter(status=status)
    if order_type:
        orders = orders.filter(order_type=order_type)
    if start:
        orders = orders.filter(created_at__date__gte=start)
    if end:
        orders = orders.filter(created_at__date__lte=end)
    if q:
        query = Q(customer_name__icontains=q)
        if q.isdigit() and len(q) <= 9:
            query |= Q(id=int(q))
        if request.user.is_superuser:
            query |= Q(created_by__username__icontains=q)
        orders = orders.filter(query)

    return scope, orders, {'status': status, 'order_type': order_type,
                           'q': q, 'start': start, 'end': end}


@login_required
def order_list(request):
    scope, orders, f = apply_order_filters(request)
    status, order_type, q = f['status'], f['order_type'], f['q']
    start, end = f['start'], f['end']

    # Status tabs: counts come from the whole scope, links keep the other filters
    counts = {row['status']: row['n']
              for row in scope.order_by().values('status').annotate(n=Count('id'))}
    keep = {}
    if q:
        keep['q'] = q
    if order_type:
        keep['type'] = order_type
    if start:
        keep['date_from'] = start.isoformat()
    if end:
        keep['date_to'] = end.isoformat()

    def tab_url(value):
        params = dict(keep)
        if value:
            params['status'] = value
        return '?' + urlencode(params)

    status_tabs = [{'value': '', 'label': 'All', 'count': sum(counts.values()), 'url': tab_url('')}]
    for value, label in Order.STATUS_CHOICES:
        status_tabs.append({'value': value, 'label': label,
                            'count': counts.get(value, 0), 'url': tab_url(value)})
    for tab in status_tabs:
        tab['active'] = tab['value'] == status

    paginator = Paginator(orders, 10)
    page_obj = paginator.get_page(request.GET.get('page'))

    return render(request, 'order_list.html', {
        'page_obj': page_obj,
        'q': q,
        'status': status,
        'order_type': order_type,
        'date_from': start.isoformat() if start else '',
        'date_to': end.isoformat() if end else '',
        'status_tabs': status_tabs,
        'types': Order.TYPE_CHOICES,
    })

def get_order_for_user(request, id):
    """Staff can only reach their own orders. Admins can reach all of them."""
    orders = Order.objects.select_related('created_by')
    if not request.user.is_superuser:
        orders = orders.filter(created_by=request.user)
    return get_object_or_404(orders, id=id)


def claim_pending_order(order_id):
    """Call this inside transaction.atomic(). It writes to the order row only if
    the order is still pending. Returns True if it is, False if it has already
    been confirmed, completed or cancelled."""
    return Order.objects.filter(pk=order_id, status=Order.PENDING).update(status=Order.PENDING) == 1


def render_order_detail(request, order, item_form=None):
    items = list(order.items.select_related('menu_item').order_by('menu_item__name'))
    consumptions = list(order.consumptions.select_related('ingredient').order_by('ingredient__name'))
    can_edit = order.is_pending
    if can_edit and item_form is None:
        item_form = OrderItemForm()
    return render(request, 'order_detail.html', {
        'order': order,
        'items': items,
        'consumptions': consumptions,
        'can_edit': can_edit,
        'item_form': item_form,
        'has_orderable_items': can_edit and item_form.fields['menu_item'].queryset.exists(),
        'max_quantity': MAX_ORDER_QUANTITY,
    })


@login_required
def order_create(request):
    if request.method == 'POST':
        form = OrderForm(request.POST)
        if form.is_valid():
            order = form.save(commit=False)
            order.created_by = request.user      # never taken from the form
            order.status = Order.PENDING
            order.save()
            messages.success(request, f'Order #{order.id} created. Now add items.')
            return redirect('order_detail', id=order.id)
        messages.error(request, 'Please correct the errors below.')
    else:
        form = OrderForm()

    return render(request, 'order_form.html', {'form': form})


@login_required
def order_edit(request, id):
    order = get_order_for_user(request, id)
    if not order.is_pending:
        messages.error(request, 'Only pending orders can be edited.')
        return redirect('order_detail', id=order.id)

    if request.method == 'POST':
        form = OrderForm(request.POST, instance=order)
        if form.is_valid():
            form.save()
            messages.success(request, f'Order #{order.id} updated.')
            return redirect('order_detail', id=order.id)
        messages.error(request, 'Please correct the errors below.')
    else:
        form = OrderForm(instance=order)

    return render(request, 'order_form.html', {'form': form, 'order': order})


@login_required
def order_detail(request, id):
    order = get_order_for_user(request, id)
    return render_order_detail(request, order)


@login_required
@require_POST
def order_add_item(request, id):
    order = get_order_for_user(request, id)

    form = OrderItemForm(request.POST)
    if not form.is_valid():
        messages.error(request, 'Please correct the errors below.')
        return render_order_detail(request, order, form)

    menu_item = form.cleaned_data['menu_item']
    quantity = form.cleaned_data['quantity']

    with transaction.atomic():
        if not claim_pending_order(order.id):
            messages.error(request, 'This order can no longer be changed.')
            return redirect('order_detail', id=order.id)

        line = OrderItem.objects.filter(order=order, menu_item=menu_item).first()
        if line:
            new_quantity = line.quantity + quantity
            if new_quantity > MAX_ORDER_QUANTITY:
                messages.error(
                    request,
                    f'An order can have at most {MAX_ORDER_QUANTITY} servings of {menu_item.name}.'
                )
                return redirect('order_detail', id=order.id)
            line.quantity = new_quantity            # keeps the price it was added at
            line.save(update_fields=['quantity'])
            messages.success(request, f'{menu_item.name} is now {new_quantity} servings.')
        else:
            OrderItem.objects.create(
                order=order, menu_item=menu_item,
                quantity=quantity, unit_price=menu_item.price,   # price copied from the menu
            )
            messages.success(request, f'{quantity} x {menu_item.name} added.')
        order.recalculate_total()

    return redirect('order_detail', id=order.id)


@login_required
@require_POST
def order_item_update(request, id):
    line = get_object_or_404(OrderItem.objects.select_related('menu_item'), id=id)
    order = get_order_for_user(request, line.order_id)

    form = OrderItemQuantityForm(request.POST)
    if not form.is_valid():
        for error in form.errors.get('quantity', []):
            messages.error(request, f'{line.menu_item.name}: {error}')
        return redirect('order_detail', id=order.id)

    with transaction.atomic():
        if not claim_pending_order(order.id):
            messages.error(request, 'This order can no longer be changed.')
            return redirect('order_detail', id=order.id)
        line.quantity = form.cleaned_data['quantity']
        line.save(update_fields=['quantity'])
        order.recalculate_total()

    messages.success(request, f'{line.menu_item.name} quantity updated.')
    return redirect('order_detail', id=order.id)


@login_required
@require_POST
def order_item_delete(request, id):
    line = get_object_or_404(OrderItem.objects.select_related('menu_item'), id=id)
    order = get_order_for_user(request, line.order_id)

    with transaction.atomic():
        if not claim_pending_order(order.id):
            messages.error(request, 'This order can no longer be changed.')
            return redirect('order_detail', id=order.id)
        name = line.menu_item.name
        line.delete()
        order.recalculate_total()

    messages.success(request, f'{name} removed from the order.')
    return redirect('order_detail', id=order.id)

@login_required
@require_POST
def order_confirm(request, id):
    order = get_order_for_user(request, id)          # staff: own orders only
    try:
        confirm_order(order.id, request.user)
    except OrderError as error:
        for line in error.lines:
            messages.error(request, line)
    else:
        messages.success(request, f'Order #{order.id} confirmed. The ingredients have been deducted from stock.')
    return redirect('order_detail', id=order.id)


@login_required
@require_POST
def order_complete(request, id):
    order = get_order_for_user(request, id)
    try:
        complete_order(order.id)
    except OrderError as error:
        for line in error.lines:
            messages.error(request, line)
    else:
        messages.success(request, f'Order #{order.id} marked as completed.')
    return redirect('order_detail', id=order.id)


@login_required
@require_POST
def order_cancel(request, id):
    order = get_order_for_user(request, id)
    try:
        restored = cancel_order(order.id, request.user)
    except OrderError as error:
        for line in error.lines:
            messages.error(request, line)
    else:
        if restored:
            messages.success(request, f'Order #{order.id} cancelled. The ingredients have been returned to stock.')
        else:
            messages.success(request, f'Order #{order.id} cancelled.')
    return redirect('order_detail', id=order.id)

@login_required
def order_receipt(request, id):
    order = get_order_for_user(request, id)           # staff: own orders only
    if order.status not in (Order.CONFIRMED, Order.COMPLETED):
        messages.error(request, 'A receipt is available once the order is confirmed.')
        return redirect('order_detail', id=order.id)

    items = list(order.items.select_related('menu_item').order_by('menu_item__name'))
    return render(request, 'order_receipt.html', {'order': order, 'items': items})

# Stock management views
@login_required
def ingredient_replenish(request, id):
    if not request.user.is_superuser:
        return HttpResponseForbidden("You do not have permission to replenish stock.")

    ingredient = get_object_or_404(Ingrident, id=id)

    if request.method == 'POST':
        form = ReplenishForm(request.POST)
        if form.is_valid():
            amount = form.cleaned_data['quantity']
            replenish_stock(ingredient.id, amount, request.user, form.cleaned_data['note'])
            ingredient.refresh_from_db()
            messages.success(
                request,
                f'Added {amount} {ingredient.unit} of {ingredient.name}. '
                f'New stock: {ingredient.quantity} {ingredient.unit}.'
            )
            return redirect('ingredient_list')
        messages.error(request, 'Please correct the errors below.')
    else:
        form = ReplenishForm()

    return render(request, 'ingredient_replenish.html', {'form': form, 'ingredient': ingredient})


@login_required
def stock_movement_list(request):
    if not request.user.is_superuser:
        return HttpResponseForbidden("Access Denied")

    movements = StockMovement.objects.select_related('ingredient', 'order', 'created_by')

    ingredient_id = request.GET.get('ingredient', '')
    reason = request.GET.get('reason', '')
    order_id = request.GET.get('order', '').strip()

    if ingredient_id.isdigit():
        movements = movements.filter(ingredient_id=int(ingredient_id))
    else:
        ingredient_id = ''
    if reason in dict(StockMovement.REASON_CHOICES):
        movements = movements.filter(reason=reason)
    else:
        reason = ''
    if order_id.isdigit() and len(order_id) <= 9:
        movements = movements.filter(order_id=int(order_id))
    else:
        order_id = ''

    keep = {k: v for k, v in
            {'ingredient': ingredient_id, 'reason': reason, 'order': order_id}.items() if v}

    page_obj = Paginator(movements, 20).get_page(request.GET.get('page'))

    return render(request, 'stock_movement_list.html', {
        'page_obj': page_obj,
        'ingredients': Ingrident.objects.order_by('name'),
        'reasons': StockMovement.REASON_CHOICES,
        'ingredient_id': ingredient_id,
        'reason': reason,
        'order_id': order_id,
        'query': urlencode(keep),
    })


def csv_response(filename):
    response = HttpResponse(content_type='text/csv; charset=utf-8')
    response['Content-Disposition'] = f'attachment; filename="{filename}"'
    response.write('\ufeff')          # lets Excel read UTF-8 (the rupee sign etc.)
    return response


def parse_report_range(request):
    """Works out (period, start, end, clamped) from the report form."""
    today = timezone.localdate()
    period = request.GET.get('period', '')
    if not period and not request.GET.get('date_from') and not request.GET.get('date_to'):
        period = 'last_7'                      # first visit

    preset = period_range(period, today)
    if preset:
        start, end = preset
    else:
        period = 'custom'
        default_start, default_end = default_range()
        start = parse_date(request.GET.get('date_from', '')) or default_start
        end = parse_date(request.GET.get('date_to', '')) or default_end

    if start > end:
        start, end = end, start
    clamped = (end - start).days >= MAX_RANGE_DAYS
    if clamped:
        start = end - timedelta(days=MAX_RANGE_DAYS - 1)
    return period, start, end, clamped


@login_required
def sales_report(request):
    if not request.user.is_superuser:
        return HttpResponseForbidden("Access Denied")

    period, start, end, clamped = parse_report_range(request)
    if clamped:
        messages.warning(request, 'Reports cover at most about 10 years. The range was shortened.')

    requested_group = request.GET.get('group', 'auto')
    if requested_group not in dict(GROUPS):
        requested_group = 'auto'
    group = resolve_group(requested_group, start, end)
    if requested_group == 'day' and group != 'day':
        messages.info(request, 'A daily view is limited to one year, so this report is shown by month.')

    series = add_bar_percentages(sales_series(start, end, group))
    revenue = sum((row['revenue'] for row in series), Decimal('0.00'))
    completed = sum(row['orders'] for row in series)
    average = (revenue / completed).quantize(Decimal('0.01')) if completed else Decimal('0.00')

    # orders placed in the period, by status
    statuses = status_breakdown(start, end)
    by_status = {s['key']: s['count'] for s in statuses}

    # items
    all_items = list(top_items(start, end))
    total_servings = sum(item['servings'] for item in all_items)
    pie_items = all_items[:8]
    pie_labels = [item['menu_item__name'] for item in pie_items]
    pie_values = [float(item['revenue']) for item in pie_items]
    others = sum((item['revenue'] for item in all_items[8:]), Decimal('0.00'))
    if others:
        pie_labels.append('Other items')
        pie_values.append(float(others))

    # comparison with the previous period of the same length
    change = change_abs = prev_revenue = None
    change_up = True
    previous = previous_period(start, end)
    if previous:
        prev_revenue = revenue_between(*previous)
        if prev_revenue:
            change = ((revenue - prev_revenue) * 100 / prev_revenue).quantize(Decimal('0.1'))
            change_abs = abs(change)
            change_up = change >= 0

    chart_data = {
        'bar': {
            'labels': [row['label'] for row in series],
            'revenue': [float(row['revenue']) for row in series],
            'orders': [row['orders'] for row in series],
        },
        'pie': {'labels': pie_labels, 'values': pie_values, 'servings': total_servings},
    }

    return render(request, 'sales_report.html', {
        'periods': PERIODS,
        'groups': GROUPS,
        'period': period,
        'group': requested_group,
        'group_name': group,
        'start': start.isoformat(),
        'end': end.isoformat(),
        'span_days': (end - start).days + 1,
        'series': series,
        'revenue': revenue,
        'completed': completed,
        'average': average,
        'placed': sum(s['count'] for s in statuses),
        'n_completed': by_status.get('completed', 0),
        'n_cancelled': by_status.get('cancelled', 0),
        'n_active': by_status.get('pending', 0) + by_status.get('confirmed', 0),
        'items': all_items[:6],
        'has_data': completed > 0,
        'change': change,
        'change_abs': change_abs,
        'change_up': change_up,
        'prev_revenue': prev_revenue,
        'chart_data': chart_data,
        'range_query': urlencode({'date_from': start.isoformat(),
                                  'date_to': end.isoformat(), 'group': group}),
    })

@login_required
def sales_report_csv(request):
    if not request.user.is_superuser:
        return HttpResponseForbidden("Access Denied")

    period, start, end, _ = parse_report_range(request)
    requested_group = request.GET.get('group', 'auto')
    if requested_group not in dict(GROUPS):
        requested_group = 'auto'
    group = resolve_group(requested_group, start, end)

    if request.GET.get('section') == 'items':
        response = csv_response(f'top-items_{start}_{end}.csv')
        writer = csv.writer(response)
        writer.writerow(['Item', 'Servings sold', 'Revenue (INR)'])
        for row in top_items(start, end):
            writer.writerow([csv_safe(row['menu_item__name']), row['servings'], row['revenue']])
    else:
        response = csv_response(f'sales-by-{group}_{start}_{end}.csv')
        writer = csv.writer(response)
        writer.writerow([group.capitalize(), 'Completed orders', 'Revenue (INR)'])
        for row in sales_series(start, end, group):
            writer.writerow([row['key'], row['orders'], row['revenue']])
    return response

@login_required
def order_export_csv(request):
    if not request.user.is_superuser:
        return HttpResponseForbidden("Access Denied")

    _, orders, _ = apply_order_filters(request)

    def stamp(value):
        return timezone.localtime(value).strftime('%Y-%m-%d %H:%M') if value else ''

    response = csv_response(f'orders_{timezone.localdate().isoformat()}.csv')
    writer = csv.writer(response)
    writer.writerow(['Order ID', 'Placed', 'Type', 'Table', 'Customer', 'Status',
                     'Total (INR)', 'Created by', 'Confirmed', 'Completed', 'Cancelled'])
    for o in orders.iterator():
        writer.writerow([
            o.id, stamp(o.created_at), o.get_order_type_display(), o.table_number or '',
            csv_safe(o.customer_name), o.get_status_display(), o.total_amount,
            csv_safe(o.created_by.username),
            stamp(o.confirmed_at), stamp(o.completed_at), stamp(o.cancelled_at),
        ])
    return response