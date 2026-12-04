from django.conf import settings
from django.db import transaction
from django.http import StreamingHttpResponse
from django.utils import timezone
from rest_framework import serializers, status
from rest_framework.permissions import IsAuthenticated
from rest_framework.permissions import BasePermission
from rest_framework.throttling import BaseThrottle, UserRateThrottle
from rest_framework.response import Response
from rest_framework.views import APIView

from ai_assistant.service import AssistantConfigurationError, InventoryAssistantService


class ConversationTurnSerializer(serializers.Serializer):
    role = serializers.ChoiceField(choices=["user", "assistant"])
    content = serializers.CharField(allow_blank=False, trim_whitespace=True, max_length=4000)


class AssistantChatRequestSerializer(serializers.Serializer):
    message = serializers.CharField(allow_blank=False, trim_whitespace=True, max_length=4000)
    history = ConversationTurnSerializer(many=True, required=False, default=list, max_length=20)


class AssistantEnabled(BasePermission):
    def has_permission(self, request, view):
        return bool(request.user.is_authenticated and request.user.profile.ai_enabled)


class AssistantThrottle(UserRateThrottle):
    scope = 'assistant'
    rate = '10/minute'


class AssistantDailyQuota(BaseThrottle):
    """At most AI_CHAT_DAILY_LIMIT chat requests per user per day (audit M-23).

    The per-minute throttle alone allowed about 14,000 requests a day. The
    count lives in PostgreSQL so every web worker sees the same total.
    """

    def allow_request(self, request, view):
        from user_management.models import AssistantUsage

        today = timezone.localdate()
        with transaction.atomic():
            usage, _ = AssistantUsage.objects.get_or_create(user=request.user, defaults={'day': today})
            usage = AssistantUsage.objects.select_for_update().get(pk=usage.pk)
            if usage.day != today:
                usage.day, usage.daily_count = today, 0
            if usage.daily_count >= settings.AI_CHAT_DAILY_LIMIT:
                return False
            usage.daily_count += 1
            usage.save(update_fields=['day', 'daily_count'])
        return True

    def wait(self):
        return None


class AssistantChatView(APIView):
    permission_classes = [IsAuthenticated, AssistantEnabled]
    throttle_classes = [AssistantThrottle, AssistantDailyQuota]

    def post(self, request):
        serializer = AssistantChatRequestSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        try:
            service = InventoryAssistantService(user=request.user)
            response = service.chat(
                message=serializer.validated_data["message"],
                history=serializer.validated_data.get("history", []),
            )
        except AssistantConfigurationError as exc:
            return Response({"detail": str(exc)}, status=status.HTTP_503_SERVICE_UNAVAILABLE)

        return Response(
            {
                "mode": response.mode,
                "text": response.text,
                "openui_code": response.openui_code,
                "sql_answer": response.sql_answer,
            }
        )


class AssistantChatStreamView(APIView):
    permission_classes = [IsAuthenticated, AssistantEnabled]
    throttle_classes = [AssistantThrottle, AssistantDailyQuota]

    def post(self, request):
        serializer = AssistantChatRequestSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        def event_stream():
            try:
                service = InventoryAssistantService(user=request.user)
                for event in service.stream_chat_events(
                    message=serializer.validated_data["message"],
                    history=serializer.validated_data.get("history", []),
                ):
                    yield service.encode_stream_event(event)
            except AssistantConfigurationError as exc:
                yield InventoryAssistantService.encode_stream_event({"type": "error", "message": str(exc)})

        response = StreamingHttpResponse(event_stream(), content_type="text/event-stream")
        response["Cache-Control"] = "no-cache"
        response["X-Accel-Buffering"] = "no"
        return response
