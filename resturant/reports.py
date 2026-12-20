from datetime import date, timedelta
from decimal import Decimal

from django.db.models import Count, DecimalField, ExpressionWrapper, F, Sum
from django.db.models.functions import TruncDate
from django.utils import timezone

from .models import Order, OrderItem

MAX_RANGE_DAYS = 3660          # about 10 years

PERIODS = [
    ('today', 'Today'),
    ('yesterday', 'Yesterday'),
    ('last_7', 'Last 7 days'),
    ('last_30', 'Last 30 days'),
    ('this_month', 'This month'),
    ('last_month', 'Last month'),
    ('this_year', 'This year'),
    ('last_year', 'Last year'),
    ('custom', 'Custom range'),
]

GROUPS = [
    ('auto', 'Auto'),
    ('day', 'By day'),
    ('month', 'By month'),
    ('year', 'By year'),
]


def default_range():
    """Last 7 days, including today."""
    today = timezone.localdate()
    return today - timedelta(days=6), today


def period_range(period, today):
    """(start, end) for a named period, or None for 'custom' / unknown."""
    if period == 'today':
        return today, today
    if period == 'yesterday':
        day = today - timedelta(days=1)
        return day, day
    if period == 'last_7':
        return today - timedelta(days=6), today
    if period == 'last_30':
        return today - timedelta(days=29), today
    if period == 'this_month':
        return today.replace(day=1), today
    if period == 'last_month':
        end = today.replace(day=1) - timedelta(days=1)
        return end.replace(day=1), end
    if period == 'this_year':
        return date(today.year, 1, 1), today
    if period == 'last_year':
        return date(today.year - 1, 1, 1), date(today.year - 1, 12, 31)
    return None


def resolve_group(group, start, end):
    """Pick day / month / year. A daily view is limited to a year."""
    span = (end - start).days + 1
    if group == 'day' and span <= 366:
        return 'day'
    if group == 'month':
        return 'month'
    if group == 'year':
        return 'year'
    if span <= 62:
        return 'day'
    if span <= 1100:
        return 'month'
    return 'year'


def csv_safe(value):
    """Stop spreadsheet programs treating user text as a formula."""
    if isinstance(value, str) and value and value[0] in ('=', '+', '-', '@', '\t', '\r'):
        return "'" + value
    return value


def _daily_rows(start, end):
    """One row per day that has completed orders."""
    return (Order.objects
            .filter(status=Order.COMPLETED,
                    completed_at__date__gte=start, completed_at__date__lte=end)
            .annotate(day=TruncDate('completed_at'))
            .values('day')
            .annotate(orders=Count('id'), revenue=Sum('total_amount'))
            .order_by('day'))


def daily_sales(start, end):
    """One row per day in the range (days with no sales show 0). Used by the
    dashboard card."""
    by_day = {row['day']: row for row in _daily_rows(start, end)}
    result = []
    for i in range((end - start).days + 1):
        day = start + timedelta(days=i)
        row = by_day.get(day)
        result.append({
            'day': day,
            'orders': row['orders'] if row else 0,
            'revenue': row['revenue'] if row else Decimal('0.00'),
        })
    return result


def sales_series(start, end, group):
    """Sales grouped by 'day', 'month' or 'year'. Empty periods show 0.
    Each row: key (for CSV), label (for screens), orders, revenue."""
    zero = Decimal('0.00')
    rows = list(_daily_rows(start, end))
    series = []

    if group == 'day':
        by_day = {row['day']: row for row in rows}
        for i in range((end - start).days + 1):
            day = start + timedelta(days=i)
            row = by_day.get(day)
            series.append({
                'key': day.isoformat(),
                'label': day.strftime('%a, %d %b %Y'),
                'orders': row['orders'] if row else 0,
                'revenue': row['revenue'] if row else zero,
            })
        return series

    totals = {}
    for row in rows:
        key = (row['day'].year, row['day'].month if group == 'month' else 1)
        orders, revenue = totals.get(key, (0, zero))
        totals[key] = (orders + row['orders'], revenue + row['revenue'])

    if group == 'month':
        buckets = []
        year, month = start.year, start.month
        while (year, month) <= (end.year, end.month):
            buckets.append((year, month))
            year, month = (year + 1, 1) if month == 12 else (year, month + 1)
    else:
        buckets = [(year, 1) for year in range(start.year, end.year + 1)]

    for year, month in buckets:
        orders, revenue = totals.get((year, month), (0, zero))
        if group == 'month':
            key, label = f'{year}-{month:02d}', date(year, month, 1).strftime('%b %Y')
        else:
            key = label = str(year)
        series.append({'key': key, 'label': label, 'orders': orders, 'revenue': revenue})
    return series


def add_bar_percentages(rows):
    """Adds 'pct' (0-100) to each row, relative to the best row."""
    best = max((row['revenue'] for row in rows), default=Decimal('0'))
    for row in rows:
        row['pct'] = int(row['revenue'] * 100 / best) if best else 0
    return rows


def top_items(start, end):
    """Best-selling menu items among completed orders, using the prices
    saved on the order lines."""
    line_total = ExpressionWrapper(
        F('quantity') * F('unit_price'),
        output_field=DecimalField(max_digits=12, decimal_places=2),
    )
    return (OrderItem.objects
            .filter(order__status=Order.COMPLETED,
                    order__completed_at__date__gte=start,
                    order__completed_at__date__lte=end)
            .values('menu_item__name')
            .annotate(servings=Sum('quantity'), revenue=Sum(line_total))
            .order_by('-servings', 'menu_item__name'))


def status_breakdown(start, end):
    """Orders placed in the range, by status."""
    counts = {row['status']: row['n'] for row in
              Order.objects
              .filter(created_at__date__gte=start, created_at__date__lte=end)
              .order_by().values('status').annotate(n=Count('id'))}
    total = sum(counts.values())
    return [{
        'key': key, 'label': label, 'count': counts.get(key, 0),
        'pct': round(counts.get(key, 0) * 100 / total, 1) if total else 0,
    } for key, label in Order.STATUS_CHOICES]

def previous_period(start, end):
    """The window of the same length that ends the day before `start`."""
    span = (end - start).days + 1
    try:
        prev_end = start - timedelta(days=1)
        prev_start = prev_end - timedelta(days=span - 1)
    except OverflowError:
        return None
    return prev_start, prev_end


def revenue_between(start, end):
    total = (Order.objects
             .filter(status=Order.COMPLETED,
                     completed_at__date__gte=start, completed_at__date__lte=end)
             .aggregate(total=Sum('total_amount'))['total'])
    return total or Decimal('0.00')