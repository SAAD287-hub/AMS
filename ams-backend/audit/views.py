"""Admin-only, read-only audit log API, mounted at /api/audit/.

GET /api/audit/events/        paginated list, newest first. Optional filters:
    search     summary / target / path / actor username or name (icontains)
    actor      user id
    action     CREATE | UPDATE | DELETE | ACTION | LOGIN | LOGIN_FAILED | LOGOUT
    model      app_label.modelname: the event's target or any of its changes
    status     success | failed
    date_from  YYYY-MM-DD, inclusive
    date_to    YYYY-MM-DD, inclusive
    tz         IANA zone the dates are meant in (the viewer's browser zone);
               defaults to the server zone. The table shows times in the
               viewer's zone, so the day bounds must use it too.
GET /api/audit/events/<id>/   one event plus request_payload and changes
GET /api/audit/facets/        filter options that occur in the log

Only superusers and "System Admin" members may call these; everyone else
gets 403. Reading the log is not itself logged (see audit.recorder).
"""
import datetime
import zoneinfo

from django.contrib.auth import get_user_model
from django.db.models import Count, Exists, IntegerField, OuterRef, Q, Subquery, Value
from django.db.models.functions import Coalesce
from django.utils import timezone
from rest_framework import viewsets
from rest_framework.exceptions import ValidationError
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from .models import AuditAction, AuditChange, AuditEvent
from .permissions import IsSystemAdmin
from .serializers import AuditEventDetailSerializer, AuditEventSerializer

_STATUS_FILTERS = {'success': True, 'failed': False}


def _parse_date(params, name):
    raw = params.get(name)
    if not raw:
        return None
    try:
        return datetime.date.fromisoformat(raw)
    except ValueError:
        raise ValidationError({name: 'Use the YYYY-MM-DD format.'})


def filter_events(queryset, params):
    """Apply the list filters in ``params`` (a QueryDict) to ``queryset``."""
    search = (params.get('search') or '').strip()
    if search:
        queryset = queryset.filter(
            Q(summary__icontains=search)
            | Q(target_repr__icontains=search)
            | Q(path__icontains=search)
            | Q(actor_username__icontains=search)
            | Q(actor_full_name__icontains=search)
        )

    actor = params.get('actor')
    if actor:
        try:
            queryset = queryset.filter(actor_id=int(actor))
        except ValueError:
            raise ValidationError({'actor': 'Must be a user id.'})

    action = params.get('action')
    if action:
        if action not in AuditAction.values:
            raise ValidationError({'action': f'Must be one of {", ".join(AuditAction.values)}.'})
        queryset = queryset.filter(action=action)

    model = (params.get('model') or '').strip().lower()
    if model:
        touched = AuditChange.objects.filter(event=OuterRef('pk'), model=model)
        queryset = queryset.filter(Q(target_model=model) | Exists(touched))

    status = params.get('status')
    if status:
        if status not in _STATUS_FILTERS:
            raise ValidationError({'status': 'Must be "success" or "failed".'})
        queryset = queryset.filter(success=_STATUS_FILTERS[status])

    date_from = _parse_date(params, 'date_from')
    date_to = _parse_date(params, 'date_to')
    if date_from and date_to and date_from > date_to:
        raise ValidationError({'date_to': 'Must be on or after date_from.'})
    # Compare against the bounds of the local day rather than timestamp__date:
    # casting the column to a date would keep Postgres off the timestamp index.
    tz = _parse_zone(params)
    if date_from:
        queryset = queryset.filter(timestamp__gte=_start_of_day(date_from, tz))
    if date_to and date_to < datetime.date.max:
        queryset = queryset.filter(timestamp__lt=_start_of_day(date_to + datetime.timedelta(days=1), tz))
    return queryset


def _parse_zone(params):
    name = (params.get('tz') or '').strip()
    if not name:
        return None
    try:
        return zoneinfo.ZoneInfo(name)
    except (zoneinfo.ZoneInfoNotFoundError, ValueError):
        raise ValidationError({'tz': 'Unknown time zone.'})


def _start_of_day(day: datetime.date, tz=None) -> datetime.datetime:
    """Midnight at the start of ``day`` in ``tz`` (default: server zone), as an aware datetime."""
    return timezone.make_aware(datetime.datetime.combine(day, datetime.time.min), tz)


def _change_count():
    # A correlated subquery rather than Count('changes'): no GROUP BY over the
    # whole log, and Postgres evaluates it only for the rows on the page.
    counts = (
        AuditChange.objects.filter(event=OuterRef('pk'))
        .order_by()
        .values('event')
        .annotate(total=Count('pk'))
        .values('total')
    )
    return Coalesce(Subquery(counts, output_field=IntegerField()), Value(0))


class AuditEventViewSet(viewsets.ReadOnlyModelViewSet):
    permission_classes = [IsAuthenticated, IsSystemAdmin]

    def get_queryset(self):
        # The serializer reads the actor snapshots, so no join on auth_user is needed.
        queryset = AuditEvent.objects.annotate(change_count=_change_count())
        if self.action == 'retrieve':
            return queryset.prefetch_related('changes')
        queryset = queryset.defer('request_payload')
        return filter_events(queryset, self.request.query_params)

    def get_serializer_class(self):
        return AuditEventDetailSerializer if self.action == 'retrieve' else AuditEventSerializer


class AuditFacetsView(APIView):
    """Distinct actors, models and actions present in the log, for filter dropdowns."""

    permission_classes = [IsAuthenticated, IsSystemAdmin]

    def get(self, request):
        User = get_user_model()
        actor_ids = AuditEvent.objects.filter(actor__isnull=False).values('actor_id')
        actors = [
            {'id': user.pk, 'label': user.get_full_name() or user.get_username()}
            for user in User.objects.filter(pk__in=actor_ids).only('id', 'username', 'first_name', 'last_name')
        ]
        actors.sort(key=lambda row: row['label'].lower())

        models = {}
        for value, label in (
            AuditEvent.objects.exclude(target_model='')
            .order_by().values_list('target_model', 'target_model_label').distinct()
        ):
            models.setdefault(value, label or value)
        for value, label in (
            AuditChange.objects.order_by().values_list('model', 'model_label').distinct()
        ):
            models.setdefault(value, label or value)
        model_rows = sorted(
            ({'value': value, 'label': label} for value, label in models.items()),
            key=lambda row: row['label'].lower(),
        )

        present = set(AuditEvent.objects.order_by().values_list('action', flat=True).distinct())
        action_rows = [
            {'value': value, 'label': label}
            for value, label in AuditAction.choices
            if value in present
        ]
        return Response({'actors': actors, 'models': model_rows, 'actions': action_rows})
