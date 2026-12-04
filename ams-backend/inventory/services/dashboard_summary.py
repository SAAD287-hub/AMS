"""SQL aggregates for the dashboard (audit H-12).

The dashboard used to download the first 200 rows of each list and count them
in the browser, so every count stopped growing at 200. These helpers count in
the database over the caller's full scoped queryset instead.
"""
from datetime import datetime
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from django.db.models import Count
from django.db.models.functions import TruncMonth
from django.utils import timezone

DEFAULT_MONTHS = 6


def request_timezone(request):
    """The browser's IANA zone (``?tz=Asia/Karachi``), else the server zone.

    Months are bucketed in the viewer's zone so a row created late on the
    last day of a month lands in the same month the browser would show.
    """
    name = (request.query_params.get('tz') or '').strip()
    if name:
        try:
            return ZoneInfo(name)
        except (ZoneInfoNotFoundError, ValueError):
            pass
    return timezone.get_current_timezone()


def local_today(tz):
    return timezone.now().astimezone(tz).date()


def recent_month_starts(tz, months=DEFAULT_MONTHS):
    """First instant of each of the last ``months`` months, oldest first."""
    today = local_today(tz)
    starts = []
    year, month = today.year, today.month
    for _ in range(months):
        starts.append(datetime(year, month, 1, tzinfo=tz))
        month -= 1
        if month == 0:
            year, month = year - 1, 12
    return list(reversed(starts))


def monthly_counts(queryset, date_expression, tz, months=DEFAULT_MONTHS):
    """``[{"month": "YYYY-MM", "count": n}, ...]`` for the last ``months`` months.

    Every month is present, including empty ones, oldest first.
    """
    starts = recent_month_starts(tz, months)
    rows = (
        queryset.annotate(activity_at=date_expression)
        .filter(activity_at__gte=starts[0])
        .annotate(activity_month=TruncMonth('activity_at', tzinfo=tz))
        .values('activity_month')
        .annotate(total=Count('pk'))
        .order_by()
    )
    by_month = {}
    for row in rows:
        month = row['activity_month'].astimezone(tz)
        key = f'{month.year:04d}-{month.month:02d}'
        by_month[key] = by_month.get(key, 0) + row['total']
    return [
        {'month': f'{start.year:04d}-{start.month:02d}', 'count': by_month.get(f'{start.year:04d}-{start.month:02d}', 0)}
        for start in starts
    ]


def scoped(model, queryset):
    """Re-select the scoped rows by primary key.

    Scoped querysets may carry ``distinct()``, joins and prefetches; counting
    through a pk subquery keeps the aggregate exact and cheap.
    """
    return model.objects.filter(pk__in=queryset.order_by().values('pk'))
