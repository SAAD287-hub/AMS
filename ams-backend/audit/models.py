"""Append-only audit records.

An ``AuditEvent`` is one thing a person (or the system) did: usually one HTTP
request, or an explicit sign-in / sign-out. Each event owns the row-level
``AuditChange`` records that were committed while it ran, with field-by-field
before/after values.

The actor is stored twice on purpose: as a nullable FK (for filtering) and as
plain-text snapshots of username, full name and role taken at the moment of
the event, so a record stays readable after the user is renamed, has their
roles changed, or is deleted.

Nothing in the application updates or deletes these rows; the API is
read-only and the Django admin registration grants no add/change/delete.
"""
from django.conf import settings
from django.db import models
from django.utils import timezone


class AuditAction(models.TextChoices):
    CREATE = 'CREATE', 'Create'
    UPDATE = 'UPDATE', 'Update'
    DELETE = 'DELETE', 'Delete'
    ACTION = 'ACTION', 'Action'
    LOGIN = 'LOGIN', 'Sign in'
    LOGIN_FAILED = 'LOGIN_FAILED', 'Failed sign-in'
    LOGOUT = 'LOGOUT', 'Sign out'


class ChangeOperation(models.TextChoices):
    CREATE = 'create', 'Create'
    UPDATE = 'update', 'Update'
    DELETE = 'delete', 'Delete'
    M2M_ADD = 'm2m_add', 'Added relation'
    M2M_REMOVE = 'm2m_remove', 'Removed relation'
    M2M_CLEAR = 'm2m_clear', 'Cleared relation'


class AuditEvent(models.Model):
    timestamp = models.DateTimeField(default=timezone.now, db_index=True)

    actor = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name='audit_events',
    )
    # Snapshots taken when the event was written (see module docstring). For a
    # failed sign-in ``actor`` is null and ``actor_username`` holds the
    # username that was attempted.
    actor_username = models.CharField(max_length=150, blank=True, default='')
    actor_full_name = models.CharField(max_length=300, blank=True, default='')
    actor_role = models.CharField(max_length=300, blank=True, default='')

    action = models.CharField(max_length=20, choices=AuditAction.choices, db_index=True)
    summary = models.CharField(max_length=500)

    target_model = models.CharField(max_length=100, blank=True, default='')
    target_model_label = models.CharField(max_length=100, blank=True, default='')
    target_id = models.CharField(max_length=64, blank=True, default='')
    target_repr = models.CharField(max_length=200, blank=True, default='')

    # Request context. All empty/null for events written outside a request
    # (management commands, shell, data migrations).
    method = models.CharField(max_length=10, blank=True, default='')
    path = models.CharField(max_length=500, blank=True, default='')
    endpoint = models.CharField(max_length=150, blank=True, default='')
    status_code = models.PositiveSmallIntegerField(null=True, blank=True)
    success = models.BooleanField(default=True, db_index=True)
    ip_address = models.GenericIPAddressField(null=True, blank=True)
    user_agent = models.CharField(max_length=300, blank=True, default='')
    duration_ms = models.PositiveIntegerField(null=True, blank=True)
    # Sanitised request body; see audit.recorder.sanitize_payload.
    request_payload = models.JSONField(null=True, blank=True)
    request_id = models.UUIDField(null=True, blank=True)

    class Meta:
        ordering = ['-timestamp', '-id']
        indexes = [
            models.Index(fields=['actor', 'timestamp'], name='audit_event_actor_ts_idx'),
            models.Index(fields=['target_model'], name='audit_event_target_idx'),
        ]
        # Reads go through the admin-only API; no model permissions are needed
        # and none should be grantable through role editing.
        default_permissions = ()

    def __str__(self):
        return f'{self.timestamp:%Y-%m-%d %H:%M:%S} {self.action} {self.summary}'


class AuditChange(models.Model):
    event = models.ForeignKey(AuditEvent, on_delete=models.CASCADE, related_name='changes')
    model = models.CharField(max_length=100)          # app_label.modelname
    model_label = models.CharField(max_length=100)    # verbose name, e.g. "Inspection certificate"
    object_id = models.CharField(max_length=64)
    object_repr = models.CharField(max_length=200, blank=True, default='')
    operation = models.CharField(max_length=12, choices=ChangeOperation.choices)
    # [{"field": str, "label": str, "before": any, "after": any}, ...]
    fields = models.JSONField(default=list, blank=True)

    class Meta:
        ordering = ['id']
        indexes = [
            models.Index(fields=['model', 'object_id'], name='audit_change_object_idx'),
        ]
        default_permissions = ()

    def __str__(self):
        return f'{self.operation} {self.model}#{self.object_id}'
