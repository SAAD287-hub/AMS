"""Assemble and persist AuditEvents.

Three entry points:
  * ``finish_request`` - called by AuditMiddleware after the view returned;
    writes the request's single event with its committed changes.
  * ``record_auth_event`` - called by the cookie auth views to turn their
    request's event into an explicit LOGIN / LOGIN_FAILED / LOGOUT.
  * ``write_standalone_change`` - one event per committed change made outside
    any request (management commands, shell, data migrations).

Nothing here may break the request being audited: every write is wrapped in
its own atomic block and failures are logged, never raised.
"""
from __future__ import annotations

import ipaddress
import json
import logging
import time

from django.db import DatabaseError, connection, transaction
from django.utils.functional import SimpleLazyObject
from rest_framework.settings import api_settings

from . import context
from .models import AuditAction, AuditChange, AuditEvent, ChangeOperation
from .signals import REDACTED, SENSITIVE_NAME_RE, audit_enabled, model_label, safe_str

log = logging.getLogger(__name__)

MUTATING_METHODS = frozenset({'POST', 'PUT', 'PATCH', 'DELETE'})
AUDITED_PREFIXES = ('/api/', '/auth/')
# Reading the audit log is not itself an auditable action.
EXCLUDED_PREFIXES = ('/api/audit/',)
# Chatty endpoints logged only when they actually changed data: silent token
# refresh, CSRF bootstrap, the AI assistant chat and the voice permit.
QUIET_ENDPOINTS = frozenset({
    'cookie-refresh',
    'cookie-csrf',
    'assistant-chat',
    'assistant-chat-stream',
    'voice-permit',
    # Personal inbox housekeeping: marking one's own notifications read or
    # unread is not an administrative action worth an audit row per click.
    'notification-read',
    'notification-unread',
    'notification-read-all',
})
LOGIN_ENDPOINT = 'cookie-login'
MAX_PAYLOAD_BYTES = 32 * 1024

_PAST_TENSE = {
    AuditAction.CREATE: 'Created',
    AuditAction.UPDATE: 'Updated',
    AuditAction.DELETE: 'Deleted',
}
_CHANGE_ACTION = {
    ChangeOperation.CREATE: AuditAction.CREATE,
    ChangeOperation.DELETE: AuditAction.DELETE,
}


# ---------------------------------------------------------------------------
# Request helpers
# ---------------------------------------------------------------------------

def should_watch(request) -> bool:
    """Whether the middleware should open an audit context for ``request``."""
    return audit_enabled() and not request.path.startswith(EXCLUDED_PREFIXES)


def is_audited_mutation(request) -> bool:
    return request.method in MUTATING_METHODS and request.path.startswith(AUDITED_PREFIXES)


def clean_text(value):
    """Strip NUL characters: Postgres text and jsonb columns reject them.

    Left in, a single "\\u0000" in a request body made the whole event INSERT
    fail — letting any user hide their own change by adding a junk key.
    """
    return value.replace('\x00', '\ufffd') if isinstance(value, str) else value


def redact(value, _depth: int = 0):
    """Recursively replace the value of every sensitive key with '[redacted]'.

    Also strips NUL characters from keys and string values so the result is
    always storable in jsonb.
    """
    if _depth > 20:
        return '[truncated]'
    if isinstance(value, dict):
        return {
            clean_text(key): REDACTED if isinstance(key, str) and SENSITIVE_NAME_RE.search(key)
            else redact(item, _depth + 1)
            for key, item in value.items()
        }
    if isinstance(value, list):
        return [redact(item, _depth + 1) for item in value]
    return clean_text(value)


def _reject_constant(name):
    # NaN / Infinity are valid for json.loads but not for Postgres jsonb.
    raise ValueError(name)


def read_json_payload(request):
    """Sanitised JSON body of a mutation, read before the view runs.

    Reading ``request.body`` here caches it; DRF then parses from that cache.
    Bodies that are not JSON, larger than 32 KB, or unparsable are not kept.
    """
    if not is_audited_mutation(request):
        return None
    if 'json' not in (request.content_type or ''):
        return None
    try:
        length = int(request.META.get('CONTENT_LENGTH') or 0)
    except ValueError:
        return None
    if length <= 0 or length > MAX_PAYLOAD_BYTES:
        return None
    try:
        return redact(json.loads(request.body, parse_constant=_reject_constant))
    except Exception:
        return None


def multipart_payload(request):
    """File metadata (never contents) of a multipart request, if it was parsed.

    DRF writes the files it parsed back onto the Django request, so this is
    read after the view ran and never triggers parsing itself.
    """
    if 'multipart/form-data' not in (request.content_type or ''):
        return None
    files = request.__dict__.get('_files')
    if files is None:
        return None
    described = []
    for field_name in files:
        for upload in files.getlist(field_name):
            described.append({
                'field': field_name,
                'name': clean_text(safe_str(getattr(upload, 'name', ''), 200)),
                'size': getattr(upload, 'size', None),
            })
    payload = {'_multipart': True, 'files': described}
    form = request.__dict__.get('_post')
    if form:
        payload['fields'] = redact({
            key: (values[0] if len(values) == 1 else values)
            for key, values in form.lists()
        })
    return payload


def client_ip(request):
    """Client address, resolved exactly as DRF throttling does (honours NUM_PROXIES)."""
    xff = request.headers.get('x-forwarded-for')
    remote_addr = request.META.get('REMOTE_ADDR')
    num_proxies = api_settings.NUM_PROXIES
    if num_proxies is not None:
        if num_proxies == 0 or xff is None:
            candidate = remote_addr
        else:
            addrs = xff.split(',')
            candidate = addrs[-min(num_proxies, len(addrs))].strip()
    else:
        candidate = ''.join(xff.split()) if xff else remote_addr
    try:
        return str(ipaddress.ip_address(candidate)) if candidate else None
    except ValueError:
        return None


def _resolved_user(request):
    """request.user if authentication already resolved it, without triggering a lookup.

    DRF writes the authenticated user straight onto the Django request; until
    then it is Django's lazy session user, which we leave unevaluated.
    """
    user = request.__dict__.get('user')
    if user is None or isinstance(user, SimpleLazyObject):
        return None
    return user if getattr(user, 'is_authenticated', False) else None


def actor_fields(user) -> dict:
    """FK plus username / name / role snapshots for an authenticated user."""
    if user is None or not getattr(user, 'is_authenticated', False):
        return {'actor': None, 'actor_username': '', 'actor_full_name': '', 'actor_role': ''}
    if user.is_superuser:
        role = 'Superuser'
    else:
        role = ', '.join(sorted(user.groups.values_list('name', flat=True)))
    return {
        'actor': user,
        'actor_username': user.get_username()[:150],
        'actor_full_name': (user.get_full_name() or '')[:300],
        'actor_role': role[:300],
    }


# ---------------------------------------------------------------------------
# Summary text
# ---------------------------------------------------------------------------

def summarize(action, label='', repr_='', *, success=True, verb='', fallback=''):
    """One readable sentence, e.g. 'Updated Item "LED"' or 'Inspection certificate: complete — "NED/2026/002"'."""
    quoted = f' "{repr_}"' if repr_ else ''
    if action in _PAST_TENSE:
        noun = label or fallback or 'record'
        if success:
            return f'{_PAST_TENSE[action]} {noun}{quoted}'
        return f'Failed to {action.lower()} {noun}{quoted}'
    words = verb.replace('_', ' ').replace('-', ' ').strip()
    if label and words:
        text = f'{label}: {words}'
    else:
        text = label or words or fallback or 'Request'
    if not success:
        text += ' (failed)'
    if repr_:
        text += f' — "{repr_}"'
    return text


def _humanize_endpoint(endpoint: str, path: str) -> str:
    return endpoint.replace('-', ' ').replace('_', ' ').capitalize() if endpoint else path


# ---------------------------------------------------------------------------
# Persistence
# ---------------------------------------------------------------------------

def _persist_once(event: AuditEvent, changes: list[dict]) -> None:
    with transaction.atomic():
        event.save()
        if changes:
            AuditChange.objects.bulk_create([
                AuditChange(
                    event=event,
                    model=change['model'][:100],
                    model_label=change['model_label'][:100],
                    object_id=change['object_id'][:64],
                    object_repr=clean_text(change['object_repr'][:200]),
                    operation=change['operation'],
                    fields=redact(change['fields']),
                )
                for change in changes
            ])


def _persist(event: AuditEvent, changes: list[dict]) -> None:
    """Write the event and its changes; never silently drop the event.

    Text that came from the client is cleaned first. If the database still
    refuses the row (some value we did not anticipate), retry once without the
    request payload, which is the only free-form client input, so the record
    of WHO did WHAT survives.
    """
    for attr in ('summary', 'path', 'user_agent', 'actor_username', 'target_repr'):
        setattr(event, attr, clean_text(getattr(event, attr, '') or ''))
    try:
        _persist_once(event, changes)
    except DatabaseError:
        log.exception('audit: event rejected by the database; retrying without the payload')
        event.pk = None
        event.request_payload = {'_dropped': 'request payload could not be stored'}
        _persist_once(event, changes)


def _actor_deleted_in(changes, actor) -> bool:
    """True if the actor's own user row was deleted by this request (FK would dangle)."""
    if actor is None:
        return False
    target = str(actor.pk)
    return any(
        change['model'] == 'auth.user' and change['operation'] == ChangeOperation.DELETE
        and change['object_id'] == target
        for change in changes
    )


def write_standalone_change(change: dict, ctx=None) -> None:
    """Write one committed change that has no request event to join."""
    try:
        action = _CHANGE_ACTION.get(change['operation'], AuditAction.UPDATE)
        actor = actor_fields(getattr(ctx, 'actor', None))
        if _actor_deleted_in([change], actor['actor']):
            actor['actor'] = None
        event = AuditEvent(
            action=action,
            summary=summarize(action, change['model_label'], change['object_repr'])[:500],
            target_model=change['model'],
            target_model_label=change['model_label'],
            target_id=change['object_id'],
            target_repr=change['object_repr'],
            request_id=getattr(ctx, 'request_id', None),
            **actor,
        )
        _persist(event, [change])
    except Exception:
        log.exception('audit: could not write change of %s', change.get('model'))


def record_auth_event(request, action, *, user=None, username='', summary='') -> None:
    """Mark the current request's event as an explicit sign-in / sign-out.

    ``request`` may be a DRF Request or a Django HttpRequest. Inside
    AuditMiddleware the event is written once the response is ready (so it
    carries status, IP and timing); without the middleware it is written now.
    """
    override = {'action': action, 'user': user, 'username': username, 'summary': summary}
    ctx = context.current()
    if ctx is not None and not ctx.closed:
        ctx.override = override
        return
    django_request = getattr(request, '_request', request)
    try:
        event = AuditEvent(
            action=action,
            summary=summary[:500],
            method=django_request.method,
            path=django_request.path[:500],
            ip_address=client_ip(django_request),
            user_agent=django_request.META.get('HTTP_USER_AGENT', '')[:300],
            success=action != AuditAction.LOGIN_FAILED,
            **_override_actor(override),
        )
        _persist(event, [])
    except Exception:
        log.exception('audit: could not write %s event', action)


def _override_actor(override: dict) -> dict:
    fields = actor_fields(override.get('user'))
    if fields['actor'] is None and override.get('username'):
        fields['actor_username'] = str(override['username'])[:150]
    return fields


# ---------------------------------------------------------------------------
# Request event
# ---------------------------------------------------------------------------

def _view_details(request):
    """(endpoint name, DRF view action, view model, URL object id) for the resolved view."""
    match = getattr(request, 'resolver_match', None)
    if match is None:
        return '', '', None, ''
    func = match.func
    view_cls = getattr(func, 'cls', None)
    view_action = (getattr(func, 'actions', None) or {}).get(request.method.lower(), '')

    model = None
    queryset = getattr(view_cls, 'queryset', None)
    if queryset is not None:
        model = getattr(queryset, 'model', None)
    if model is None:
        meta = getattr(getattr(view_cls, 'serializer_class', None), 'Meta', None)
        model = getattr(meta, 'model', None)

    lookup = getattr(view_cls, 'lookup_url_kwarg', None) or getattr(view_cls, 'lookup_field', None) or 'pk'
    object_id = match.kwargs.get(lookup) or match.kwargs.get('pk') or match.kwargs.get('id') or ''
    return match.url_name or '', view_action, model, str(object_id)[:64]


def _classify(request, endpoint, view_action, changes):
    method = request.method
    if view_action == 'create':
        return AuditAction.CREATE
    if view_action in ('update', 'partial_update'):
        return AuditAction.UPDATE
    if view_action == 'destroy':
        return AuditAction.DELETE
    if method == 'DELETE':
        return AuditAction.DELETE
    if method in ('PUT', 'PATCH'):
        return AuditAction.UPDATE
    if method == 'POST':
        if endpoint.endswith('-list'):
            return AuditAction.CREATE
        if not request.path.startswith(AUDITED_PREFIXES) and changes:
            # e.g. a Django admin form post: name it after what it did.
            return _CHANGE_ACTION.get(changes[0]['operation'], AuditAction.UPDATE)
    return AuditAction.ACTION


def _response_object_id(response):
    data = getattr(response, 'data', None)
    if isinstance(data, dict) and data.get('id') is not None:
        return str(data['id'])[:64]
    return ''


def _lookup_repr(model, object_id):
    """repr of the target row when no captured change names it (e.g. a refused request)."""
    if model is None or not object_id:
        return ''
    try:
        pk = model._meta.pk.to_python(object_id)
        # Savepoint: a failing lookup must not poison an enclosing transaction.
        with transaction.atomic():
            obj = model._base_manager.filter(pk=pk).first()
    except Exception:
        return ''
    return safe_str(obj) if obj is not None else ''


def _pick_target(action, model, object_id, changes):
    """The change that best represents the event's target, if any."""
    label = model._meta.label_lower if model is not None else None
    candidates = [c for c in changes if label is None or c['model'] == label]
    if object_id:
        for change in candidates:
            if change['object_id'] == object_id:
                return change
    if action == AuditAction.CREATE:
        for change in candidates:
            if change['operation'] == ChangeOperation.CREATE:
                return change
    if candidates and not object_id:
        return candidates[0]
    if model is None and changes:
        return changes[0]
    return None


def finish_request(request, response, ctx) -> None:
    """Write the event for a finished request (deferred to commit if inside a transaction)."""
    duration_ms = int((time.perf_counter() - ctx.started) * 1000)
    status_code = getattr(response, 'status_code', None)
    if ctx.payload is None:
        ctx.payload = multipart_payload(request)

    def _write():
        try:
            _write_request_event(request, response, ctx, status_code, duration_ms)
        except Exception:
            log.exception('audit: could not write event for %s %s', request.method, request.path)
        finally:
            ctx.closed = True

    if connection.in_atomic_block:
        # The view's writes have not committed yet: this only happens when the
        # whole request runs inside an outer transaction (TestCase). Write after
        # the change callbacks registered before us have filled the buffer.
        transaction.on_commit(_write, robust=True)
    else:
        _write()


def _write_request_event(request, response, ctx, status_code, duration_ms):
    changes = list(ctx.changes)
    override = ctx.override
    endpoint, view_action, model, object_id = _view_details(request)

    if override is None:
        if not changes:
            if not is_audited_mutation(request) or endpoint in QUIET_ENDPOINTS:
                # Nothing to log. Remember who it was in case a streaming body
                # commits something after this point (written standalone).
                ctx.actor = _resolved_user(request)
                return
            if endpoint != LOGIN_ENDPOINT and (
                getattr(request, 'resolver_match', None) is None or _resolved_user(request) is None
            ):
                # An unauthenticated client must not be able to write audit rows
                # for free: requests to unknown routes and refused anonymous
                # requests changed nothing and are dropped (DRF refuses them
                # before its throttles run). Failed sign-ins are still logged,
                # and so is every refused request from a signed-in user.
                return
        if endpoint == LOGIN_ENDPOINT:
            # Rejected before the view could explain (throttled, CSRF failure).
            attempted = (ctx.payload or {}).get('username') if isinstance(ctx.payload, dict) else None
            override = {
                'action': AuditAction.LOGIN_FAILED,
                'user': None,
                'username': attempted if isinstance(attempted, str) else '',
                'summary': '',
            }

    success = status_code is not None and status_code < 400
    if override is not None:
        action = override['action']
        actor = _override_actor(override)
        if action == AuditAction.LOGIN_FAILED:
            success = False
        summary = override.get('summary') or ''
        if not summary and action == AuditAction.LOGIN_FAILED:
            who = actor['actor_username']
            summary = f'Failed sign-in for "{who}"' if who else 'Failed sign-in'
            if status_code == 429:
                summary += ' (too many attempts)'
        target = None
    else:
        action = _classify(request, endpoint, view_action, changes)
        actor = actor_fields(getattr(request, 'user', None))
        target = None
        if success and request.method == 'POST' and model is not None:
            # A custom create action (e.g. locations/standalone/ or
            # locations/<parent>/children/) returns the row it created. Use
            # that id, matched against a CREATE of the view's own model, so the
            # target is the new location rather than its auto-created store or
            # the parent from the URL. Actions that return an existing record
            # (an UPDATE change) are unaffected.
            created_id = _response_object_id(response)
            label = model._meta.label_lower
            target = next(
                (c for c in changes
                 if c['operation'] == ChangeOperation.CREATE and c['model'] == label
                 and c['object_id'] == created_id),
                None,
            ) if created_id else None
            if target is not None:
                action = AuditAction.CREATE
        if target is None:
            if not object_id and action == AuditAction.CREATE and success:
                object_id = _response_object_id(response)
            target = _pick_target(action, model, object_id, changes)
        summary = ''

    ctx.actor = actor['actor']
    if _actor_deleted_in(changes, actor['actor']):
        actor['actor'] = None

    if target is not None:
        # Lead with the target's own change: receivers that save related rows
        # (auto-created stores, registers) commit theirs before it.
        changes.remove(target)
        changes.insert(0, target)
        target_model = target['model']
        target_label = target['model_label']
        target_id = target['object_id']
        target_repr = target['object_repr']
    elif override is None and model is not None:
        target_model = model._meta.label_lower
        target_label = model_label(model)
        target_id = object_id
        target_repr = _lookup_repr(model, object_id)
    else:
        target_model = target_label = target_id = target_repr = ''

    if not summary:
        summary = summarize(
            action, target_label, target_repr,
            success=success, verb=view_action,
            fallback=_humanize_endpoint(endpoint, request.path),
        )

    event = AuditEvent(
        action=action,
        summary=summary[:500],
        target_model=target_model[:100],
        target_model_label=target_label[:100],
        target_id=target_id[:64],
        target_repr=target_repr[:200],
        method=request.method[:10],
        path=request.path[:500],
        endpoint=endpoint[:150],
        status_code=status_code,
        success=success,
        ip_address=client_ip(request),
        user_agent=request.META.get('HTTP_USER_AGENT', '')[:300],
        duration_ms=max(duration_ms, 0),
        request_payload=ctx.payload,
        request_id=ctx.request_id,
        **actor,
    )
    _persist(event, changes)
