"""Read-only Django admin for the audit log (records are append-only)."""
from django.contrib import admin

from .models import AuditChange, AuditEvent


class _ReadOnlyAdmin(admin.ModelAdmin):
    def has_add_permission(self, request, obj=None):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


class AuditChangeInline(admin.TabularInline):
    model = AuditChange
    extra = 0
    can_delete = False
    fields = ('operation', 'model', 'object_id', 'object_repr', 'fields')
    readonly_fields = fields

    def has_add_permission(self, request, obj=None):
        return False

    def has_change_permission(self, request, obj=None):
        return False


@admin.register(AuditEvent)
class AuditEventAdmin(_ReadOnlyAdmin):
    list_display = ('timestamp', 'actor_username', 'action', 'summary', 'status_code', 'success', 'ip_address')
    list_filter = ('action', 'success', 'target_model')
    search_fields = ('summary', 'target_repr', 'path', 'actor_username', 'actor_full_name')
    date_hierarchy = 'timestamp'
    list_select_related = ('actor',)
    inlines = [AuditChangeInline]

    def get_readonly_fields(self, request, obj=None):
        return [field.name for field in self.model._meta.fields]
