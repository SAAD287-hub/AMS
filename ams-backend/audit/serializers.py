"""Read-only representations of audit records (see the API contract in audit.views)."""
from rest_framework import serializers

from .models import AuditChange, AuditEvent


def _blank_to_none(value):
    return value if value not in ('', None) else None


class AuditEventSerializer(serializers.ModelSerializer):
    """List shape. Actor details come from the snapshots taken at event time."""

    actor = serializers.SerializerMethodField()
    actor_label = serializers.SerializerMethodField()
    change_count = serializers.IntegerField(read_only=True, default=0)

    # Empty-string columns are exposed as null so the client has one "absent" value.
    target_model = serializers.SerializerMethodField()
    target_model_label = serializers.SerializerMethodField()
    target_id = serializers.SerializerMethodField()
    target_repr = serializers.SerializerMethodField()
    method = serializers.SerializerMethodField()
    path = serializers.SerializerMethodField()
    endpoint = serializers.SerializerMethodField()
    user_agent = serializers.SerializerMethodField()

    class Meta:
        model = AuditEvent
        fields = [
            'id', 'timestamp', 'actor', 'actor_label', 'action', 'summary',
            'target_model', 'target_model_label', 'target_id', 'target_repr',
            'method', 'path', 'endpoint', 'status_code', 'success',
            'ip_address', 'user_agent', 'duration_ms', 'change_count',
        ]
        read_only_fields = fields

    def get_actor(self, obj):
        if obj.actor_id is None:
            return None
        return {
            'id': obj.actor_id,
            'username': obj.actor_username,
            'full_name': obj.actor_full_name,
            'role': obj.actor_role or None,
        }

    def get_actor_label(self, obj):
        if obj.actor_full_name or obj.actor_username:
            return obj.actor_full_name or obj.actor_username
        # No person behind it: a background change, or an anonymous request.
        return 'Anonymous' if obj.method else 'System'

    def get_target_model(self, obj):
        return _blank_to_none(obj.target_model)

    def get_target_model_label(self, obj):
        return _blank_to_none(obj.target_model_label)

    def get_target_id(self, obj):
        return _blank_to_none(obj.target_id)

    def get_target_repr(self, obj):
        return _blank_to_none(obj.target_repr)

    def get_method(self, obj):
        return _blank_to_none(obj.method)

    def get_path(self, obj):
        return _blank_to_none(obj.path)

    def get_endpoint(self, obj):
        return _blank_to_none(obj.endpoint)

    def get_user_agent(self, obj):
        return _blank_to_none(obj.user_agent)


class AuditChangeSerializer(serializers.ModelSerializer):
    class Meta:
        model = AuditChange
        fields = ['id', 'model', 'model_label', 'object_id', 'object_repr', 'operation', 'fields']
        read_only_fields = fields


class AuditEventDetailSerializer(AuditEventSerializer):
    changes = AuditChangeSerializer(many=True, read_only=True)

    class Meta(AuditEventSerializer.Meta):
        fields = AuditEventSerializer.Meta.fields + ['request_payload', 'changes']
        read_only_fields = fields
