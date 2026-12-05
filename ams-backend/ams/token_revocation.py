"""Revoke a user's refresh tokens (login and password change).

Audit L-10: both callers looped over every OutstandingToken the user had
ever been issued, expired and already-blacklisted ones included, decoding
each JWT and blacklisting it with two or three queries. Login got slower as
the table grew. Only tokens that are still live and not yet blacklisted can
be used, so only those are revoked, in one insert.
"""
from django.utils import timezone


def blacklist_live_refresh_tokens(user) -> int:
    from rest_framework_simplejwt.token_blacklist.models import BlacklistedToken, OutstandingToken

    live = OutstandingToken.objects.filter(
        user=user, expires_at__gt=timezone.now(), blacklistedtoken__isnull=True,
    ).only('pk')
    rows = [BlacklistedToken(token=token) for token in live]
    # ignore_conflicts: a concurrent login or refresh may blacklist the same token.
    BlacklistedToken.objects.bulk_create(rows, ignore_conflicts=True)
    return len(rows)
