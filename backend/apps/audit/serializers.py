from rest_framework import serializers

from apps.audit.models import AuditEvent


class AuditEventSerializer(serializers.ModelSerializer):
    actor_id = serializers.ReadOnlyField()
    actor_username = serializers.SerializerMethodField()
    actor_display_name = serializers.SerializerMethodField()

    class Meta:
        model = AuditEvent
        fields = (
            "id",
            "actor_id",
            "actor_username",
            "actor_display_name",
            "action",
            "target_type",
            "target_id",
            "metadata",
            "created_at",
        )
        read_only_fields = fields

    def get_actor_username(self, obj: AuditEvent) -> str | None:
        return obj.actor.username if obj.actor is not None else None

    def get_actor_display_name(self, obj: AuditEvent) -> str | None:
        if obj.actor is None:
            return None
        full_name = obj.actor.get_full_name().strip()
        return full_name or obj.actor.username
