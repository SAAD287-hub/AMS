from rest_framework import serializers


def reject_case_duplicate(serializer, model, field, value, message, **scope):
    """400 when another row already has ``value`` in any letter case (audit L-9).

    The database enforces the same rule with a ``Lower(field)`` unique
    constraint; checking here turns the would-be IntegrityError into a field
    error the form can show.
    """
    if not value:
        return value
    queryset = model._default_manager.filter(**{f'{field}__iexact': value}, **scope)
    if serializer.instance is not None:
        queryset = queryset.exclude(pk=serializer.instance.pk)
    if queryset.exists():
        raise serializers.ValidationError(message)
    return value
