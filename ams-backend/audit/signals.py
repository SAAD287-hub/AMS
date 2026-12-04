"""Row-level change capture for audited models.

Receivers turn every save/delete/m2m change of an audited model into a plain
dict (see ``_change``) with field-by-field before/after values, and hand it
to ``transaction.on_commit``. Only changes that actually commit are recorded:
Django discards the callbacks of a rolled-back transaction or savepoint, so
writes undone by ``ATOMIC_REQUESTS`` (a 400 that called set_rollback, a 500,
a failed nested atomic block) never reach the log.

Cost model:
  * creates and deletes cost nothing beyond building the snapshot from the
    instance in memory (FK labels come from the related-object cache only);
  * updates cost one ``SELECT`` by primary key in ``pre_save`` for the old
    row, plus one lookup per *changed* foreign key for a readable label;
  * nothing is done on ``post_init``, so list queries are never taxed.

Known blind spots (they bypass model signals): ``QuerySet.update()``,
``bulk_create()``, ``bulk_update()`` and raw SQL. For ``update()``, call
``audited_update(queryset, **values)`` instead (audit M-13).
"""
from __future__ import annotations

import datetime
import decimal
import json
import logging
import re
import uuid

from django.conf import settings
from django.core.serializers.json import DjangoJSONEncoder
from django.db import transaction
from django.db.models import FileField
from django.db.models.fields.files import FieldFile
from django.db.models.signals import m2m_changed, post_delete, post_save, pre_save
from django.dispatch import receiver
from django.utils.text import capfirst

from . import context
from .models import ChangeOperation

log = logging.getLogger(__name__)

REDACTED = '[redacted]'

# Every model in these apps is audited...
AUDITED_APPS = frozenset({'inventory', 'user_management'})
# ...plus these individual models from other apps...
EXTRA_AUDITED_MODELS = frozenset({'auth.user', 'auth.group'})
# ...minus noise: MovementHistory is already a movement trail written as a side
# effect of stock entries, and VoiceUsage is a per-minute rate-limit counter.
EXCLUDED_MODELS = frozenset({'inventory.movementhistory', 'user_management.voiceusage'})

# Fields that are derived or bookkeeping and never shown in a diff. Fields with
# auto_now=True (updated_at, last_updated) are skipped as well.
IGNORED_FIELD_NAMES = frozenset({
    'search_text',          # Item: full-text search cache
    'embedded_text_hash',   # Item: embedding cache key
    'qr_code_image',        # ItemInstance: regenerated PNG of qr_code
    'last_login',           # User: covered by the LOGIN event itself
})

# Field (and payload key) names whose values must never be stored.
SENSITIVE_NAME_RE = re.compile(
    r'password|passwd|secret|token|key|otp|csrf|authorization|signature',
    re.IGNORECASE,
)

# Friendlier labels than the raw verbose names for a few models.
MODEL_LABEL_OVERRIDES = {
    'auth.group': 'Role',
    'auth.user': 'User',
}

MAX_TEXT = 1000          # longest string stored for a single field value
MAX_JSON = 4000          # longest serialised JSON stored for a single field value
MAX_M2M_ITEMS = 200      # most related objects listed for one m2m change

_audited_cache: dict[type, bool] = {}


def audit_enabled() -> bool:
    return getattr(settings, 'AUDIT_LOG_ENABLED', True)


def is_audited(model) -> bool:
    try:
        return _audited_cache[model]
    except KeyError:
        pass
    meta = model._meta
    concrete = meta.concrete_model._meta if meta.concrete_model else meta
    label = concrete.label_lower
    result = (
        # Historical models used by data migrations live in the '__fake__'
        # module; the audit tables may not exist yet when those run.
        model.__module__ != '__fake__'
        and not meta.auto_created
        and (concrete.app_label in AUDITED_APPS or label in EXTRA_AUDITED_MODELS)
        and label not in EXCLUDED_MODELS
    )
    _audited_cache[model] = result
    return result


def model_label(model) -> str:
    meta = model._meta
    return MODEL_LABEL_OVERRIDES.get(meta.label_lower) or capfirst(str(meta.verbose_name))


def safe_str(obj, limit: int = 200) -> str:
    """str(obj) that never raises (a __str__ may touch missing relations)."""
    try:
        text = str(obj)
    except Exception:  # pragma: no cover - defensive
        text = f'{type(obj).__name__} #{getattr(obj, "pk", "?")}'
    return text[:limit]


# ---------------------------------------------------------------------------
# Value normalisation and JSON-safe display
# ---------------------------------------------------------------------------

def _is_ignored(field) -> bool:
    return field.name in IGNORED_FIELD_NAMES or getattr(field, 'auto_now', False)


def _normalize(field, value):
    """Coerce a value to the field's Python type so DB and in-memory values compare equal."""
    if value is None:
        return None
    if isinstance(value, FieldFile):
        return value.name or None
    if isinstance(field, FileField):
        return value or None  # the DB side of a file field is its stored name
    if hasattr(value, 'resolve_expression'):
        return value  # F()/expression: shown as computed, never equal to the old value
    try:
        return field.to_python(value)
    except Exception:
        return value


def jsonable(value):
    """Turn a model value into something JSONField can store and a person can read."""
    if value is None or isinstance(value, (bool, int, float)):
        return value
    if isinstance(value, str):
        return value if len(value) <= MAX_TEXT else value[:MAX_TEXT] + '…'
    if isinstance(value, decimal.Decimal):
        return str(value)
    if isinstance(value, (datetime.datetime, datetime.date, datetime.time)):
        return value.isoformat()
    if isinstance(value, uuid.UUID):
        return str(value)
    if isinstance(value, FieldFile):
        return value.name or None
    if isinstance(value, (bytes, bytearray, memoryview)):
        return '<binary>'
    if hasattr(value, 'resolve_expression'):
        # F()/expression assigned before save: the final value lives only in the DB.
        return '(computed in database)'
    if isinstance(value, (dict, list, tuple)):
        try:
            text = json.dumps(value, cls=DjangoJSONEncoder)
        except (TypeError, ValueError):
            return safe_str(value, MAX_TEXT)
        if len(text) > MAX_JSON:
            return text[:MAX_JSON] + '…'
        return json.loads(text)
    return safe_str(value, MAX_TEXT)


def _fk_label(field, value, instance=None, allow_query=False):
    """'<repr> (#id)' for a foreign-key value; '#id' when the object is not at hand."""
    if value is None:
        return None
    related = None
    if instance is not None and field.is_cached(instance):
        cached = field.get_cached_value(instance)
        if cached is not None and getattr(cached, field.target_field.attname, None) == value:
            related = cached
    if related is None and allow_query:
        try:
            related = (
                field.related_model._base_manager
                .filter(**{field.target_field.attname: value})
                .first()
            )
        except Exception:  # pragma: no cover - e.g. malformed value
            related = None
    if related is None:
        return f'#{value}'
    return f'{safe_str(related)} (#{value})'


def _display(field, value, instance=None, allow_query=False):
    if value not in (None, '') and SENSITIVE_NAME_RE.search(field.name):
        return REDACTED
    if field.is_relation and (field.many_to_one or field.one_to_one):
        return _fk_label(field, value, instance, allow_query)
    return jsonable(value)


def _is_empty(value) -> bool:
    return value is None or value == '' or value == [] or value == {}


def _field_entry(field, before, after):
    return {
        'field': field.name,
        'label': capfirst(str(field.verbose_name)),
        'before': before,
        'after': after,
    }


def _tracked_fields(instance, update_fields=None, *, snapshot=False):
    deferred = instance.get_deferred_fields()
    selected = set(update_fields) if update_fields is not None else None
    fields = []
    for field in instance._meta.concrete_fields:
        if field.primary_key or field.attname in deferred or _is_ignored(field):
            continue
        if snapshot and getattr(field, 'auto_now_add', False):
            continue  # creation time is the event's own timestamp
        if selected is not None and field.name not in selected and field.attname not in selected:
            continue
        fields.append(field)
    return fields


def _snapshot(instance, *, side: str):
    """Non-empty field values of ``instance``; ``side`` is 'after' (create) or 'before' (delete)."""
    entries = []
    for field in _tracked_fields(instance, snapshot=True):
        value = _normalize(field, getattr(instance, field.attname))
        if _is_empty(value):
            continue
        shown = _display(field, value, instance)
        entries.append(_field_entry(
            field,
            shown if side == 'before' else None,
            shown if side == 'after' else None,
        ))
    return entries


def _diff(instance, old, update_fields):
    entries = []
    for field in _tracked_fields(instance, update_fields):
        if field.attname not in old:
            continue
        before = _normalize(field, old[field.attname])
        after = _normalize(field, getattr(instance, field.attname))
        if before == after:
            continue
        entries.append(_field_entry(
            field,
            _display(field, before, allow_query=True),
            _display(field, after, instance, allow_query=True),
        ))
    return entries


def _change(instance, operation: str, fields: list) -> dict:
    concrete = type(instance)._meta.concrete_model or type(instance)
    return {
        'model': concrete._meta.label_lower,
        'model_label': model_label(concrete)[:100],
        'object_id': str(instance.pk)[:64],
        'object_repr': safe_str(instance),
        'operation': operation,
        'fields': fields,
    }


def _register(change: dict, using: str) -> None:
    """Record ``change`` once (and only if) the surrounding transaction commits."""
    ctx = context.current()

    def _on_commit():
        if ctx is not None and not ctx.closed:
            ctx.changes.append(change)
        else:
            from .recorder import write_standalone_change
            write_standalone_change(change, ctx)

    transaction.on_commit(_on_commit, using=using, robust=True)


def audited_update(queryset, **values):
    """``queryset.update(**values)`` that still writes the audit trail (audit M-13).

    ``QuerySet.update()`` skips model signals, so status and location changes
    made in bulk left no AuditChange. This runs the same single UPDATE, then
    records one UPDATE change per row whose values actually changed. It does
    not call ``save()``, so no other save side effects run, exactly as with
    ``update()``. Returns the number of rows updated.
    """
    model = queryset.model
    using = queryset.db
    if not audit_enabled() or not is_audited(model):
        return queryset.update(**values)

    fields = [model._meta.get_field(name) for name in values]
    tracked = [field for field in fields if not _is_ignored(field)]
    manager = model._base_manager.using(using)
    before_rows = {
        row['pk']: row
        for row in manager.filter(pk__in=queryset.values('pk')).values('pk', *[f.attname for f in tracked])
    }
    if not before_rows:
        return 0
    count = manager.filter(pk__in=list(before_rows)).update(**values)
    if not tracked:
        return count

    labels = {}

    def shown(field, value, instance=None):
        # A bulk move gives many rows the same new location: label it once.
        key = (field.name, value)
        if key not in labels:
            labels[key] = _display(field, value, instance, allow_query=True)
        return labels[key]

    for instance in manager.filter(pk__in=list(before_rows)):
        row = before_rows[instance.pk]
        entries = []
        for field in tracked:
            before = _normalize(field, row[field.attname])
            after = _normalize(field, getattr(instance, field.attname))
            if before == after:
                continue
            entries.append(_field_entry(field, shown(field, before), shown(field, after, instance)))
        if entries:
            _register(_change(instance, ChangeOperation.UPDATE, entries), using)
    return count


# ---------------------------------------------------------------------------
# Receivers
# ---------------------------------------------------------------------------

_NO_SNAPSHOT = object()


@receiver(pre_save, dispatch_uid='audit_pre_save')
def capture_previous_state(sender, instance, raw=False, using=None, update_fields=None, **kwargs):
    """Fetch the stored row before an UPDATE so post_save can diff it."""
    if raw or not audit_enabled() or not is_audited(sender):
        return
    if instance._state.adding or instance.pk is None:
        return  # INSERT: nothing to diff against
    fields = _tracked_fields(instance, update_fields)
    if not fields:
        instance.__dict__['_audit_old'] = {}
        return
    try:
        old = (
            sender._base_manager.using(using)
            .filter(pk=instance.pk)
            .values(*[field.attname for field in fields])
            .first()
        )
    except Exception:
        log.exception('audit: could not load previous state of %s #%s', sender, instance.pk)
        old = None
    instance.__dict__['_audit_old'] = old


@receiver(post_save, dispatch_uid='audit_post_save')
def capture_save(sender, instance, created, raw=False, using=None, update_fields=None, **kwargs):
    if raw or not audit_enabled() or not is_audited(sender):
        return
    try:
        old = instance.__dict__.pop('_audit_old', _NO_SNAPSHOT)
        if created:
            change = _change(instance, ChangeOperation.CREATE, _snapshot(instance, side='after'))
        elif old is _NO_SNAPSHOT or old is None:
            # Saved as an UPDATE without a stored row to compare to (primary key
            # assigned by hand): record the values that were written.
            fields = _snapshot(instance, side='after')
            if not fields:
                return
            change = _change(instance, ChangeOperation.UPDATE, fields)
        else:
            fields = _diff(instance, old, update_fields)
            if not fields:
                return  # only ignored/bookkeeping fields changed
            change = _change(instance, ChangeOperation.UPDATE, fields)
        _register(change, using)
    except Exception:
        log.exception('audit: could not capture save of %s #%s', sender, getattr(instance, 'pk', None))


# Connected per audited model in AuditConfig.ready(), NOT globally: any
# post_delete listener disables Django's fast-delete for that model, which
# would make bulk deletes of sessions, tokens, notifications etc. load and
# signal every row one by one.
def capture_delete(sender, instance, using=None, origin=None, **kwargs):
    if not audit_enabled() or not is_audited(sender):
        return
    try:
        _register(_change(instance, ChangeOperation.DELETE, _snapshot(instance, side='before')), using)
    except Exception:
        log.exception('audit: could not capture delete of %s #%s', sender, getattr(instance, 'pk', None))


def _m2m_descriptor(sender, instance, reverse, model):
    """(accessor name, label) of the m2m relation ``sender`` from ``instance``'s side."""
    if not reverse:
        for field in type(instance)._meta.many_to_many:
            if field.remote_field.through is sender:
                return field.name, capfirst(str(field.verbose_name))
    else:
        for field in model._meta.many_to_many:
            if field.remote_field.through is sender:
                return field.remote_field.get_accessor_name(), capfirst(str(model._meta.verbose_name_plural))
    return None, None


def _related_labels(model, pks, using):
    from django.contrib.auth.models import Permission

    pks = list(pks)[:MAX_M2M_ITEMS]
    queryset = model._base_manager.using(using).filter(pk__in=pks)
    if model is Permission:
        queryset = queryset.select_related('content_type')
        labels = [f'{perm.content_type.app_label}.{perm.codename}' for perm in queryset]
    else:
        labels = [f'{safe_str(obj)} (#{obj.pk})' for obj in queryset]
    return sorted(labels)


@receiver(m2m_changed, dispatch_uid='audit_m2m_changed')
def capture_m2m(sender, instance, action, reverse, model, pk_set, using=None, **kwargs):
    if action not in ('post_add', 'post_remove', 'pre_clear', 'post_clear'):
        return
    if not audit_enabled() or not is_audited(type(instance)):
        return
    try:
        accessor, label = _m2m_descriptor(sender, instance, reverse, model)
        if accessor is None:
            return
        if action == 'pre_clear':
            # clear() reports no pk_set; remember what is about to go.
            pending = instance.__dict__.setdefault('_audit_m2m_clear', {})
            pending[sender] = list(getattr(instance, accessor).values_list('pk', flat=True))
            return
        if action == 'post_clear':
            pks = instance.__dict__.get('_audit_m2m_clear', {}).pop(sender, [])
            operation = ChangeOperation.M2M_CLEAR
        else:
            pks = pk_set or []
            operation = ChangeOperation.M2M_ADD if action == 'post_add' else ChangeOperation.M2M_REMOVE
        if not pks:
            return
        items = _related_labels(model, pks, using)
        added = operation == ChangeOperation.M2M_ADD
        fields = [{
            'field': accessor,
            'label': label,
            'before': None if added else items,
            'after': items if added else None,
        }]
        _register(_change(instance, operation, fields), using)
    except Exception:
        log.exception('audit: could not capture m2m change on %s', type(instance))
